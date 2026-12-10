"""Money-event and verdict pipeline for the banking ledger."""

from datetime import datetime, timedelta, timezone
from typing import Callable

from app.ledger import LedgerState, available_balance, credit, debit
from app.holds import reserve, release, capture


MONEY_IN_TYPES = {"SALARY_CREDIT", "REMITTANCE_IN"}


def _rule_value(result, name: str, default):
    """Read a RuleResult field from an object or dictionary."""
    if isinstance(result, dict):
        return result.get(name, default)
    return getattr(result, name, default)


def _dhaka_bucket(timestamp: str) -> tuple:
    """Extract the event's own Dhaka date and hour from ISO timestamp."""
    if not isinstance(timestamp, str):
        return ("", -1)
    try:
        parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone(timedelta(hours=6)))
        dhaka = parsed.astimezone(timezone(timedelta(hours=6)))
        return (dhaka.strftime("%Y-%m-%d"), dhaka.hour)
    except (TypeError, ValueError, OverflowError):
        hour = -1
    return ("", hour)


def _ack() -> dict:
    """Return the exact standard acknowledgement body."""
    return {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }


def _money_explanation(decision: str, reason_codes: list, matched_rules: list, event: dict) -> str:
    """Build a short, faithful human-readable money response."""
    if decision == "APPROVE":
        if reason_codes == ["HOLD_CAPACITY_EXCEEDED"]:
            return "APPROVE after HOLD was converted because this Dhaka hour's hold capacity is exceeded."
        return "APPROVE after the account passed funds and rule checks."
    if decision == "HOLD":
        if matched_rules:
            return "HOLD for analyst review; matched rules: " + ", ".join(matched_rules) + "."
        return "HOLD for analyst review."
    if decision == "DECLINE":
        return "DECLINE: " + ", ".join(reason_codes) + "."
    return "Money event processed."


def _record_money(ledger: LedgerState, event: dict, final_decision: str, hold_open: bool) -> None:
    """Store the immutable money outcome needed by later analyst verdicts."""
    seq = event.get("seq")
    if not isinstance(seq, int):
        return
    record = {
        "type": event.get("type"),
        "account_id": event.get("account_id"),
        "amount": event.get("amount"),
        "rail": event.get("rail"),
        "final_decision": final_decision,
        "hold_open": hold_open,
    }
    if event.get("type") == "TRANSFER":
        counterparty = event.get("counterparty") or {}
        record["counterparty_account_id"] = counterparty.get("account_id")
    ledger.records[seq] = record


def _process_verdict(event: dict, ledger: LedgerState) -> dict:
    """Apply an analyst verdict and independently mark fraudulent transfer payees."""
    ref_seq = event.get("ref_seq")
    verdict = event.get("verdict")
    record = ledger.records.get(ref_seq)

    if record is not None and record.get("type") == "TRANSFER" and verdict == "FRAUD":
        payee = record.get("counterparty_account_id")
        if payee is not None:
            ledger.confirmed_fraudsters.add(payee)

    if record is None:
        return _ack()
    if record.get("final_decision") != "HOLD" or not record.get("hold_open"):
        return _ack()

    hold = ledger.reservations.get(ref_seq)
    if hold is None or not hold.get("open"):
        record["hold_open"] = False
        return _ack()

    if verdict == "FRAUD":
        release(ledger, ref_seq)
    elif verdict == "LEGIT":
        capture(ledger, ref_seq)
    record["hold_open"] = False
    return _ack()


def process_event(event: dict, state, decide_rules: Callable[[dict], object]) -> dict:
    """Process one valid event synchronously and mutate only its ledger state."""
    ledger = state.ledger
    event_type = event.get("type")

    if event_type == "ANALYST_VERDICT":
        return _process_verdict(event, ledger)
    if event_type not in MONEY_IN_TYPES and "amount" not in event:
        return _ack()

    amount = event.get("amount")
    account_id = event.get("account_id")
    if not isinstance(amount, int) or isinstance(amount, bool):
        return _ack()

    if event_type in MONEY_IN_TYPES:
        if account_id in ledger.balances:
            credit(ledger, account_id, amount)
        _record_money(ledger, event, "APPROVE", False)
        balance_after = available_balance(ledger, account_id)
        return {
            "decision": "APPROVE",
            "reason_codes": ["NONE"],
            "matched_rules": [],
            "actions": [],
            "balance_after": int(balance_after),
            "facts": {},
            "explanation": "APPROVE and credit incoming funds.",
        }

    if account_id not in ledger.balances:
        _record_money(ledger, event, "DECLINE", False)
        return {
            "decision": "DECLINE",
            "reason_codes": ["INSUFFICIENT_FUNDS"],
            "matched_rules": [],
            "actions": [],
            "balance_after": 0,
            "facts": {},
            "explanation": "DECLINE: unknown source account is treated as having no funds.",
        }

    if account_id in ledger.frozen_accounts:
        _record_money(ledger, event, "DECLINE", False)
        return {
            "decision": "DECLINE",
            "reason_codes": ["ACCOUNT_FROZEN"],
            "matched_rules": [],
            "actions": [],
            "balance_after": int(available_balance(ledger, account_id)),
            "facts": {},
            "explanation": "DECLINE because the source account is frozen.",
        }

    if available_balance(ledger, account_id) < amount:
        _record_money(ledger, event, "DECLINE", False)
        return {
            "decision": "DECLINE",
            "reason_codes": ["INSUFFICIENT_FUNDS"],
            "matched_rules": [],
            "actions": [],
            "balance_after": int(available_balance(ledger, account_id)),
            "facts": {},
            "explanation": "DECLINE because available funds are lower than the amount.",
        }

    rule_result = decide_rules(event)
    decision = str(_rule_value(rule_result, "decision", "APPROVE"))
    reason_codes = list(_rule_value(rule_result, "reason_codes", ["NONE"]) or [])
    matched_rules = list(_rule_value(rule_result, "matched_rules", []) or [])
    freeze = bool(_rule_value(rule_result, "freeze", False))
    facts = _rule_value(rule_result, "facts", {})
    if not isinstance(facts, dict):
        facts = {}

    if decision == "HOLD":
        timestamp = event.get("ts", "")
        bucket = _dhaka_bucket(timestamp)
        used = ledger.hold_usage.get(bucket, 0)
        if ledger.hold_capacity_per_hour <= 0 or used >= ledger.hold_capacity_per_hour:
            decision = "APPROVE"
            reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
        else:
            ledger.hold_usage[bucket] = used + 1

    actions = []
    if decision == "DECLINE" and freeze:
        actions = [{"type": "FREEZE", "account_id": account_id}]
        ledger.frozen_accounts.add(account_id)

    hold_open = False
    if decision == "APPROVE":
        if not debit(ledger, account_id, amount):
            _record_money(ledger, event, "DECLINE", False)
            return {
                "decision": "DECLINE",
                "reason_codes": ["INSUFFICIENT_FUNDS"],
                "matched_rules": [],
                "actions": [],
                "balance_after": int(available_balance(ledger, account_id)),
                "facts": {},
                "explanation": "DECLINE because available funds changed before debit.",
            }
        if event_type == "TRANSFER":
            counterparty = event.get("counterparty") or {}
            receiver = counterparty.get("account_id")
            rail = event.get("rail")
            if rail == "INTERNAL" and receiver in ledger.balances:
                credit(ledger, receiver, amount)
    elif decision == "HOLD":
        hold_open = reserve(ledger, event.get("seq"), event)
        if not hold_open:
            decision = "APPROVE"
            reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
            if not debit(ledger, account_id, amount):
                decision = "DECLINE"
                reason_codes = ["INSUFFICIENT_FUNDS"]
    elif decision not in {"APPROVE", "HOLD", "DECLINE"}:
        decision = "DECLINE"
        reason_codes = ["INSUFFICIENT_FUNDS"]

    _record_money(ledger, event, decision, hold_open)
    return {
        "decision": decision,
        "reason_codes": reason_codes,
        "matched_rules": matched_rules,
        "actions": actions,
        "balance_after": int(available_balance(ledger, account_id)),
        "facts": facts,
        "explanation": _money_explanation(decision, reason_codes, matched_rules, event),
    }
