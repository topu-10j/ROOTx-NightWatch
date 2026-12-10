from app.builtin_facts import resolve_facts
from app.contracts import CompiledRuleset, RuleResult, SessionState
from app.history import HistoryStore
from app.ledger import available_balance, init_ledger, is_confirmed_fraud
from app.pipeline import process_event


CUSTOMER = {
    "id": "C1",
    "segment": "SALARIED",
    "age_band": "26-35",
    "avg_monthly_out": 1000,
    "home_geo": "Dhaka",
    "account_age_days": 365,
    "last_active_days": 1,
}


def new_state(accounts=None, capacity=5):
    config = {
        "night_start": "2026-12-10T00:00:00+06:00",
        "night_end": "2026-12-11T00:00:00+06:00",
        "hold_capacity_per_hour": capacity,
        "gap_timeout_ms": 1500,
        "accounts": accounts or [
            {"account_id": "A1", "customer_id": "C1", "balance": 1000},
            {"account_id": "X1", "customer_id": "C2", "balance": 500},
        ],
        "rules": {
            "version": "v1",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [],
        },
    }
    return SessionState(
        "S-integration",
        config,
        1,
        HistoryStore(),
        CompiledRuleset("v1", config["rules"]["default"], []),
        init_ledger(config),
    )


def event(seq, kind="TRANSFER", amount=100, ts="2026-12-10T10:00:00+06:00", rail="INTERNAL", payee="X1"):
    value = {
        "session_id": "S-integration",
        "seq": seq,
        "ts": ts,
        "received_at": ts,
        "type": kind,
        "account_id": "A1",
        "amount": amount,
        "customer": CUSTOMER,
    }
    if kind == "TRANSFER":
        value.update({
            "rail": rail,
            "device_id": "D1",
            "geo": "Dhaka",
            "counterparty": {
                "account_id": payee,
                "bank": "Byte City",
                "name": "Payee",
                "first_seen": None,
            },
        })
    return value


def verdict(seq, ref_seq, value):
    ts = "2026-12-10T10:01:00+06:00"
    return {
        "session_id": "S-integration",
        "seq": seq,
        "ts": ts,
        "received_at": ts,
        "type": "ANALYST_VERDICT",
        "ref_seq": ref_seq,
        "verdict": value,
    }


def rules(decision="APPROVE", *, freeze=False):
    result = RuleResult(
        decision=decision,
        reason_codes=["ACCOUNT_TAKEOVER"] if decision in {"HOLD", "DECLINE"} else ["NONE"],
        matched_rules=["R-TEST"] if decision in {"HOLD", "DECLINE"} else [],
        freeze=freeze,
        facts={},
    )
    return lambda _event: result


def run_event(value, state, decide_rules=rules()):
    response = process_event(value, state, decide_rules)
    state.history.append(value)
    state.next_seq = value["seq"] + 1
    return response


def total_with_open_holds(state):
    return sum(state.ledger.balances.values()) + sum(
        hold.amount for hold in state.ledger.open_holds.values()
    )


def test_real_history_internal_legit_capture_credits_once_and_conserves_money():
    state = new_state()
    opening = total_with_open_holds(state)
    held = run_event(event(1, amount=300), state, rules("HOLD"))
    assert held["decision"] == "HOLD"
    assert available_balance(state.ledger, "A1") == 700
    assert available_balance(state.ledger, "X1") == 500
    assert total_with_open_holds(state) == opening  # 1500 opening Taka remains 1500 including the 300 hold.

    run_event(verdict(2, 1, "LEGIT"), state)
    assert available_balance(state.ledger, "A1") == 700
    assert available_balance(state.ledger, "X1") == 800
    assert total_with_open_holds(state) == opening  # 700 + (500 + 300) = 1500.
    run_event(verdict(3, 1, "LEGIT"), state)
    assert available_balance(state.ledger, "X1") == 800  # Repeated capture adds no second 300.
    assert total_with_open_holds(state) == opening


def test_real_history_balance_conservation_across_credit_and_transfer():
    state = new_state()
    opening = total_with_open_holds(state)
    run_event(event(1, kind="SALARY_CREDIT", amount=125), state)
    assert total_with_open_holds(state) == opening + 125

    run_event(event(2, amount=200), state, rules("APPROVE"))
    assert available_balance(state.ledger, "A1") == 925  # 1000 + 125 - 200 = 925.
    assert available_balance(state.ledger, "X1") == 700
    assert total_with_open_holds(state) == opening + 125


def test_real_history_hold_capacity_uses_dhaka_date_and_hour():
    state = new_state(capacity=1)
    first = run_event(event(1, ts="2026-12-10T23:59:59+06:00"), state, rules("HOLD"))
    midnight = run_event(event(2, ts="2026-12-10T18:00:00Z"), state, rules("HOLD"))
    same_hour = run_event(event(3, ts="2026-12-11T00:30:00+06:00"), state, rules("HOLD"))
    assert [first["decision"], midnight["decision"], same_hour["decision"]] == [
        "HOLD", "HOLD", "APPROVE",
    ]
    assert same_hour["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert same_hour["matched_rules"] == ["R-TEST"]
    assert len(state.ledger.open_holds) == 2


def test_real_history_freeze_causes_later_account_frozen_decline():
    state = new_state()
    frozen = run_event(event(1, kind="CARD_TXN"), state, rules("DECLINE", freeze=True))
    assert frozen["decision"] == "DECLINE"
    assert frozen["actions"] == [{"type": "FREEZE", "account_id": "A1"}]

    later = run_event(event(2, kind="CARD_TXN"), state, rules("APPROVE"))
    assert later["decision"] == "DECLINE"
    assert later["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert later["matched_rules"] == []
    assert later["actions"] == []
    assert later["balance_after"] == 1000


def test_real_history_repeated_and_conflicting_verdicts_have_expected_effects():
    state = new_state()
    run_event(event(1, amount=100), state, rules("HOLD"))
    run_event(verdict(2, 1, "FRAUD"), state)
    run_event(verdict(3, 1, "FRAUD"), state)
    assert available_balance(state.ledger, "A1") == 1000
    assert available_balance(state.ledger, "X1") == 500

    run_event(event(4, amount=100), state, rules("HOLD"))
    run_event(verdict(5, 4, "LEGIT"), state)
    run_event(verdict(6, 4, "LEGIT"), state)
    run_event(verdict(7, 4, "FRAUD"), state)
    assert available_balance(state.ledger, "A1") == 900
    assert available_balance(state.ledger, "X1") == 600
    assert total_with_open_holds(state) == 1500


def test_real_history_fraud_verdict_drives_confirmed_fraud_fact():
    state = new_state()
    first_transfer = event(1, kind="TRANSFER", amount=100, rail="NPSB", payee="X1")
    run_event(first_transfer, state, rules("APPROVE"))
    run_event(verdict(2, 1, "FRAUD"), state)
    assert is_confirmed_fraud(state.ledger, "X1")
    assert state.history.by_seq(1)["counterparty"]["account_id"] == "X1"

    later_transfer = event(3, kind="TRANSFER", rail="NPSB", payee="X1")
    facts = resolve_facts(later_transfer, state, {"counterparty.confirmed_fraud"})
    assert facts == {"counterparty.confirmed_fraud": True}
