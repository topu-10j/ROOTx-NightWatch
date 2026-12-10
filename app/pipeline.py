"""Ordered banking decision boundary owned by Yasin."""

from datetime import date, datetime, timedelta, timezone

from .contracts import (
    MONEY_IN,
    MONEY_OUT,
    DecideRules,
    DecisionBody,
    Event,
    Hold,
    LedgerState,
    RuleResult,
    SessionState,
    Verdict,
)
from .holds import reserve_hold, resolve_hold
from .ledger import LedgerError, available_balance, credit, debit


_RULE_REASONS = {
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
    "NONE",
}


def _adapt_rule_result(result: RuleResult) -> RuleResult:
    """Validate the shared rule result before applying any ledger effects."""
    if not isinstance(result, RuleResult):
        raise LedgerError("rule engine must return RuleResult")
    missing = object()
    decision = getattr(result, "decision", missing)
    reason_codes = getattr(result, "reason_codes", missing)
    matched_rules = getattr(result, "matched_rules", missing)
    freeze = getattr(result, "freeze", missing)
    facts = getattr(result, "facts", missing)
    if any(value is missing for value in (decision, reason_codes, matched_rules, freeze, facts)):
        raise LedgerError("rule result is missing a required field")
    if not isinstance(decision, str) or decision not in {
        "APPROVE",
        "HOLD",
        "DECLINE",
    }:
        raise LedgerError("rule result has an unknown decision")
    if (
        not isinstance(reason_codes, list)
        or any(not isinstance(code, str) or code not in _RULE_REASONS for code in reason_codes)
    ):
        raise LedgerError("rule result reason_codes must be a list of rule reason codes")
    if not isinstance(matched_rules, list) or any(
        not isinstance(rule_id, str) for rule_id in matched_rules
    ):
        raise LedgerError("rule result matched_rules must be a list of strings")
    if not isinstance(freeze, bool):
        raise LedgerError("rule result freeze must be a boolean")
    if not isinstance(facts, dict) or any(
        not isinstance(name, str) for name in facts
    ):
        raise LedgerError("rule result facts must be a string-keyed object")
    return result


def _dhaka_bucket(timestamp: str) -> tuple[date, int]:
    """Extract the event's Dhaka calendar date and hour from its ISO timestamp."""
    if not isinstance(timestamp, str):
        raise LedgerError("money-out event timestamp must be a string")
    try:
        parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        dhaka_timezone = timezone(timedelta(hours=6))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dhaka_timezone)
        dhaka = parsed.astimezone(dhaka_timezone)
    except (TypeError, ValueError, OverflowError) as error:
        raise LedgerError("money-out event timestamp must be valid ISO format") from error
    return (dhaka.date(), dhaka.hour)


def _ack() -> DecisionBody:
    """Return the exact standard acknowledgement body."""
    return {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }


def _money_explanation(decision: str, reason_codes: list[str], matched_rules: list[str]) -> str:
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
    raise LedgerError("cannot explain an unknown money decision")


def _process_verdict(event: Event, state: SessionState) -> DecisionBody:
    """Resolve an open hold and record FRAUD for historical transfer payees."""
    ref_seq = event.get("ref_seq")
    verdict = event.get("verdict")
    current_seq = event.get("seq")
    if not isinstance(ref_seq, int) or isinstance(ref_seq, bool) or ref_seq < 1:
        raise LedgerError("analyst verdict ref_seq must be a positive integer")
    if not isinstance(verdict, str) or verdict not in {"FRAUD", "LEGIT"}:
        raise LedgerError("analyst verdict must be FRAUD or LEGIT")
    if not isinstance(current_seq, int) or isinstance(current_seq, bool) or current_seq < 1:
        raise LedgerError("analyst verdict seq must be a positive integer")
    if ref_seq >= current_seq:
        return _ack()

    original_event = state.history.by_seq(ref_seq)
    if original_event is None:
        return _ack()

    if verdict == "FRAUD" and original_event.get("type") == "TRANSFER":
        counterparty = original_event.get("counterparty")
        if isinstance(counterparty, dict):
            payee_id = counterparty.get("account_id")
            if isinstance(payee_id, str):
                state.ledger.confirmed_fraud_payees.add(payee_id)

    resolve_hold(state.ledger, ref_seq, verdict)
    return _ack()


def _validate_money_event(event: Event) -> tuple[int, str, int]:
    """Read required money-event fields without mutating state."""
    amount = event.get("amount")
    account_id = event.get("account_id")
    seq = event.get("seq")
    if not isinstance(amount, int) or isinstance(amount, bool) or amount < 1:
        raise LedgerError("money event amount must be a positive integer")
    if not isinstance(account_id, str):
        raise LedgerError("money event account_id must be a string")
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
        raise LedgerError("money event seq must be a positive integer")
    return amount, account_id, seq


def _internal_receiver(event: Event, ledger: LedgerState) -> str:
    """Validate an INTERNAL transfer target before any event-side mutation."""
    counterparty = event.get("counterparty")
    if not isinstance(counterparty, dict):
        raise LedgerError("INTERNAL transfer requires a counterparty object")
    receiver = counterparty.get("account_id")
    if not isinstance(receiver, str) or receiver not in ledger.balances:
        raise LedgerError("INTERNAL transfer receiver must exist in the ledger")
    return receiver


def _money_response(
    decision: str,
    reason_codes: list[str],
    matched_rules: list[str],
    actions: list[dict],
    balance_after: int,
    facts: dict,
) -> DecisionBody:
    return {
        "decision": decision,
        "reason_codes": reason_codes,
        "matched_rules": matched_rules,
        "actions": actions,
        "balance_after": balance_after,
        "facts": facts,
        "explanation": _money_explanation(decision, reason_codes, matched_rules),
    }


def process_event(event: Event, state: SessionState, decide_rules: DecideRules) -> DecisionBody:
    """Process one valid ordered event synchronously against pre-event state."""
    event_type = event.get("type")
    if event_type == "ANALYST_VERDICT":
        return _process_verdict(event, state)
    if event_type not in MONEY_IN and event_type not in MONEY_OUT:
        return _ack()

    amount, account_id, seq = _validate_money_event(event)
    ledger: LedgerState = state.ledger
    internal_receiver = None
    if event_type == "TRANSFER" and event.get("rail") == "INTERNAL":
        internal_receiver = _internal_receiver(event, ledger)

    if event_type in MONEY_IN:
        credit(ledger, account_id, amount)
        return _money_response(
            "APPROVE", ["NONE"], [], [], available_balance(ledger, account_id), {}
        )

    if account_id not in ledger.balances:
        return _money_response(
            "DECLINE", ["INSUFFICIENT_FUNDS"], [], [], 0, {}
        )
    if account_id in ledger.frozen_accounts:
        return _money_response(
            "DECLINE",
            ["ACCOUNT_FROZEN"],
            [],
            [],
            available_balance(ledger, account_id),
            {},
        )
    if available_balance(ledger, account_id) < amount:
        return _money_response(
            "DECLINE",
            ["INSUFFICIENT_FUNDS"],
            [],
            [],
            available_balance(ledger, account_id),
            {},
        )

    rule_result = _adapt_rule_result(decide_rules(event))
    decision = rule_result.decision
    reason_codes = list(rule_result.reason_codes)
    matched_rules = list(rule_result.matched_rules)
    facts = dict(rule_result.facts)
    hold_bucket = None

    if decision == "HOLD":
        capacity = state.config.get("hold_capacity_per_hour")
        if not isinstance(capacity, int) or isinstance(capacity, bool):
            raise LedgerError("hold_capacity_per_hour must be an integer")
        hold_bucket = _dhaka_bucket(event.get("ts"))
        used = ledger.hold_usage.get(hold_bucket, 0)
        if capacity <= 0 or used >= capacity:
            decision = "APPROVE"
            reason_codes = ["HOLD_CAPACITY_EXCEEDED"]

    actions = []
    if decision == "DECLINE" and rule_result.freeze:
        actions = [{"type": "FREEZE", "account_id": account_id}]
        ledger.frozen_accounts.add(account_id)

    if decision == "APPROVE":
        if internal_receiver is not None:
            if available_balance(ledger, account_id) < amount:
                raise LedgerError("approved INTERNAL transfer sender balance changed")
            if not credit(ledger, internal_receiver, amount):
                raise LedgerError("INTERNAL transfer receiver could not be credited")
            ledger.balances[account_id] -= amount
        elif not debit(ledger, account_id, amount):
            raise LedgerError("approved debit could not be applied")
    elif decision == "HOLD":
        if hold_bucket is None:
            raise LedgerError("HOLD decision has no capacity bucket")
        reserve_hold(
            ledger,
            seq,
            Hold(account_id=account_id, amount=amount, internal_target=internal_receiver),
        )
        ledger.hold_usage[hold_bucket] = ledger.hold_usage.get(hold_bucket, 0) + 1

    return _money_response(
        decision,
        reason_codes,
        matched_rules,
        actions,
        available_balance(ledger, account_id),
        facts,
    )
