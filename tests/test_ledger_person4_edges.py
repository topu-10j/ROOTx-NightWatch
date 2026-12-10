from types import SimpleNamespace

import pytest

from app.ledger import available_balance, init_ledger, is_confirmed_fraud
from app.pipeline import process_event


def state(balance=1000, capacity=5, accounts=None):
    state = SimpleNamespace()
    account_list = accounts or [{"account_id": "A1", "customer_id": "C1", "balance": balance}]
    state.ledger = init_ledger({
        "accounts": account_list,
        "hold_capacity_per_hour": capacity,
    })
    return state


def approve(_event):
    return SimpleNamespace(decision="APPROVE", reason_codes=["NONE"], matched_rules=[], freeze=False, facts={})


def hold(_event):
    return SimpleNamespace(decision="HOLD", reason_codes=["ACCOUNT_TAKEOVER"], matched_rules=["R-HOLD"], freeze=False, facts={"score": 10})


def money(seq=1, kind="CARD_TXN", amount=100, ts="2026-12-10T10:00:00+06:00", account="A1", rail=None, payee="X1"):
    event = {"seq": seq, "ts": ts, "received_at": ts, "type": kind, "account_id": account, "amount": amount}
    if kind == "TRANSFER":
        event["rail"] = rail
        event["counterparty"] = {"account_id": payee}
    return event


def verdict(ref_seq, verdict):
    return {"seq": 10000 + ref_seq, "type": "ANALYST_VERDICT", "ref_seq": ref_seq, "verdict": verdict}


def test_internal_transfer_verdict_credits_and_releases_by_decision():
    state_obj = state(500, accounts=[
        {"account_id": "A1", "customer_id": "C1", "balance": 500},
        {"account_id": "X1", "customer_id": "C2", "balance": 100},
    ])

    held = process_event(money(seq=1, kind="TRANSFER", amount=200, rail="INTERNAL", payee="X1"), state_obj, hold)
    assert held["decision"] == "HOLD"
    process_event(verdict(1, "LEGIT"), state_obj, approve)
    assert available_balance(state_obj.ledger, "A1") == 300
    assert available_balance(state_obj.ledger, "X1") == 300

    held2 = process_event(money(seq=2, kind="TRANSFER", amount=100, rail="INTERNAL", payee="X1"), state_obj, hold)
    assert held2["decision"] == "HOLD"
    process_event(verdict(2, "FRAUD"), state_obj, approve)
    assert available_balance(state_obj.ledger, "A1") == 300
    assert available_balance(state_obj.ledger, "X1") == 300


def test_receiver_frozen_still_gets_approved_internal_credit_and_unknown_receiver_does_not_crash():
    state_obj = state(500, accounts=[
        {"account_id": "A1", "customer_id": "C1", "balance": 500},
        {"account_id": "X1", "customer_id": "C2", "balance": 100},
    ])
    state_obj.ledger.frozen_accounts.add("X1")
    process_event(money(kind="TRANSFER", amount=200, rail="INTERNAL", payee="X1"), state_obj, approve)
    assert available_balance(state_obj.ledger, "X1") == 300

    response = process_event(money(seq=2, kind="TRANSFER", amount=50, rail="INTERNAL", payee="NO-SUCH-A"), state_obj, approve)
    assert response["decision"] == "APPROVE"
    assert available_balance(state_obj.ledger, "A1") == 250


def test_repeated_verdicts_are_idempotent_and_cross_verdict_has_no_money_effect():
    state_obj = state(500)
    state_obj.ledger.balances["X1"] = 100
    process_event(money(seq=1, kind="TRANSFER", amount=200, rail="INTERNAL", payee="X1"), state_obj, hold)
    process_event(verdict(1, "FRAUD"), state_obj, approve)
    process_event(verdict(1, "FRAUD"), state_obj, approve)
    process_event(verdict(1, "LEGIT"), state_obj, approve)
    assert available_balance(state_obj.ledger, "A1") == 500
    assert available_balance(state_obj.ledger, "X1") == 100

    process_event(money(seq=2, kind="TRANSFER", amount=100, rail="INTERNAL", payee="X1"), state_obj, hold)
    process_event(verdict(2, "LEGIT"), state_obj, approve)
    process_event(verdict(2, "LEGIT"), state_obj, approve)
    process_event(verdict(2, "FRAUD"), state_obj, approve)
    assert available_balance(state_obj.ledger, "A1") == 400
    assert available_balance(state_obj.ledger, "X1") == 200


def test_fraud_after_resolved_hold_still_marks_payee():
    state_obj = state(500)
    state_obj.ledger.balances["X1"] = 100
    process_event(money(seq=1, kind="TRANSFER", amount=100, rail="INTERNAL", payee="X1"), state_obj, hold)
    process_event(verdict(1, "LEGIT"), state_obj, approve)
    process_event(verdict(1, "FRAUD"), state_obj, approve)
    assert is_confirmed_fraud(state_obj.ledger, "X1")


@pytest.mark.parametrize("capacity", [0, -1])
def test_hold_capacity_zero_or_negative_converts_to_approve(capacity):
    state_obj = state(1000, capacity=capacity)
    for seq in (1, 2):
        response = process_event(money(seq=seq), state_obj, hold)
        assert response["decision"] == "APPROVE"
        assert response["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert state_obj.ledger.hold_usage == {}


def test_capacity_one_two_holds_same_hour_and_different_dates():
    state_obj = state(1000, capacity=1)
    first = process_event(money(seq=1, ts="2026-12-10T10:00:00+06:00"), state_obj, hold)
    second = process_event(money(seq=2, ts="2026-12-10T10:59:59+06:00"), state_obj, hold)
    next_day = process_event(money(seq=3, ts="2026-12-11T10:00:00+06:00"), state_obj, hold)
    assert [first["decision"], second["decision"], next_day["decision"]] == ["HOLD", "APPROVE", "HOLD"]


def test_capacity_uses_dhaka_clock_across_midnight_and_offset():
    state_obj = state(1000, capacity=1)
    late = process_event(money(seq=1, ts="2026-12-10T23:59:59+06:00"), state_obj, hold)
    midnight = process_event(money(seq=2, ts="2026-12-10T18:00:00Z"), state_obj, hold)
    assert late["decision"] == "HOLD"
    assert midnight["decision"] == "HOLD"


def test_converted_hold_does_not_consume_capacity_and_keeps_metadata():
    state_obj = state(1000, capacity=0)
    converted = process_event(money(seq=1, ts="2026-12-10T10:00:00+06:00"), state_obj, hold)
    assert converted["decision"] == "APPROVE"
    assert converted["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert converted["matched_rules"] == ["R-HOLD"]
    assert converted["facts"] == {"score": 10}
    assert available_balance(state_obj.ledger, "A1") == 900
    assert state_obj.ledger.hold_usage == {}

    state_obj.ledger.hold_capacity_per_hour = 1
    next_hold = process_event(money(seq=2, ts="2026-12-10T10:30:00+06:00"), state_obj, hold)
    assert next_hold["decision"] == "HOLD"


def test_capacity_is_not_returned_after_fraud_or_legit_verdict():
    state_obj = state(1000, capacity=1)
    process_event(money(seq=1), state_obj, hold)
    process_event(verdict(1, "FRAUD"), state_obj, approve)
    blocked = process_event(money(seq=2), state_obj, hold)
    assert blocked["decision"] == "APPROVE"


@pytest.mark.parametrize("base_decision,rail", [
    ("APPROVE", "INTERNAL"),
    ("DECLINE", "NPSB"),
    ("ACCOUNT_FROZEN", "NPSB"),
    ("INSUFFICIENT_FUNDS", "NPSB"),
])
def test_fraud_marks_transfer_payee_for_stored_decisions(base_decision, rail):
    state_obj = state(500)

    def result(_event):
        if base_decision == "APPROVE":
            return approve(_event)
        if base_decision == "ACCOUNT_FROZEN":
            state_obj.ledger.frozen_accounts.add("A1")
            return SimpleNamespace(decision="DECLINE", reason_codes=["ACCOUNT_FROZEN"], matched_rules=[], freeze=False, facts={})
        if base_decision == "INSUFFICIENT_FUNDS":
            state_obj.ledger.balances["A1"] = 50
            return approve(_event)
        return SimpleNamespace(decision="DECLINE", reason_codes=["RISK"], matched_rules=["R"], freeze=False, facts={})

    process_event(money(seq=1, kind="TRANSFER", amount=100, rail=rail, payee="PX"), state_obj, result)
    process_event(verdict(1, "FRAUD"), state_obj, approve)
    assert is_confirmed_fraud(state_obj.ledger, "PX")
    assert state_obj.ledger.records[1]["final_decision"] in {"APPROVE", "DECLINE"}


def test_fraud_does_not_mark_payee_on_non_transfer_never_or_future_seq():
    state_obj = state(500)
    process_event(money(seq=1, kind="CARD_TXN", amount=100, payee="PX"), state_obj, approve)
    process_event(verdict(1, "FRAUD"), state_obj, approve)
    assert not is_confirmed_fraud(state_obj.ledger, "PX")

    before = dict(state_obj.ledger.balances)
    process_event(verdict(999, "FRAUD"), state_obj, approve)
    process_event(verdict(10000, "FRAUD"), state_obj, approve)
    assert dict(state_obj.ledger.balances) == before


def test_frozen_account_rules_freeze_and_open_hold_behavior():
    state_obj = state(500)
    calls = []
    state_obj.ledger.frozen_accounts.add("A1")
    later = process_event(money(seq=2, amount=100), state_obj, lambda event: calls.append(event))
    assert later["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert len(calls) == 0

    held = process_event(money(seq=3, kind="SALARY_CREDIT", amount=50), state_obj, approve)
    assert held["decision"] == "APPROVE"
    assert available_balance(state_obj.ledger, "A1") == 550

    def freezing(_event):
        return SimpleNamespace(decision="DECLINE", reason_codes=["ATO"], matched_rules=["R"], freeze=True, facts={})
    freeze_result = process_event(money(seq=4, kind="CARD_TXN", amount=10), state_obj, freezing)
    assert freeze_result["decision"] == "DECLINE"
    assert "A1" in state_obj.ledger.frozen_accounts

    def hold_freeze(_event):
        return SimpleNamespace(decision="HOLD", reason_codes=["ATO"], matched_rules=["R"], freeze=True, facts={})
    state_obj2 = state(500)
    hold_result = process_event(money(seq=5), state_obj2, hold_freeze)
    assert hold_result["decision"] == "HOLD"
    assert "A1" not in state_obj2.ledger.frozen_accounts

    frozen_hold_state = state(500)
    process_event(money(seq=6, kind="CARD_TXN", amount=20), frozen_hold_state, hold)
    frozen_hold_state.ledger.frozen_accounts.add("A1")
    process_event(verdict(6, "FRAUD"), frozen_hold_state, approve)
    assert available_balance(frozen_hold_state.ledger, "A1") == 500


def test_money_safety_large_equal_overfunded_and_no_negative_reservations():
    large = 2 ** 32 + 123
    state_obj = state(large)
    exact = process_event(money(seq=1, amount=large), state_obj, approve)
    assert exact["decision"] == "APPROVE"
    assert available_balance(state_obj.ledger, "A1") == 0

    over = process_event(money(seq=2, amount=1), state_obj, approve)
    assert over["decision"] == "DECLINE"
    assert available_balance(state_obj.ledger, "A1") == 0

    state_obj2 = state(500)
    held = process_event(money(seq=1, amount=300), state_obj2, hold)
    assert held["decision"] == "HOLD"
    blocked = process_event(money(seq=2, amount=201), state_obj2, approve)
    assert blocked["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert available_balance(state_obj2.ledger, "A1") >= 0


def test_total_money_conserved_across_credit_approve_hold_capture_and_release():
    state_obj = state(1000, accounts=[
        {"account_id": "A1", "customer_id": "C1", "balance": 1000},
        {"account_id": "X1", "customer_id": "C2", "balance": 500},
    ])
    opening = sum(state_obj.ledger.balances.values())

    process_event(money(seq=1, kind="SALARY_CREDIT", amount=123, account="A1"), state_obj, approve)
    assert sum(state_obj.ledger.balances.values()) == opening + 123

    process_event(money(seq=2, kind="TRANSFER", amount=200, rail="INTERNAL", payee="X1"), state_obj, approve)
    assert sum(state_obj.ledger.balances.values()) == opening + 123

    process_event(money(seq=3, kind="TRANSFER", amount=300, rail="INTERNAL", payee="X1"), state_obj, hold)
    total_with_hold = sum(state_obj.ledger.balances.values()) + sum(
        hold["amount"] for hold in state_obj.ledger.reservations.values() if hold["open"]
    )
    assert total_with_hold == opening + 123

    process_event(verdict(3, "LEGIT"), state_obj, approve)
    assert sum(state_obj.ledger.balances.values()) == opening + 123

    process_event(money(seq=4, kind="TRANSFER", amount=100, rail="INTERNAL", payee="X1"), state_obj, hold)
    process_event(verdict(4, "FRAUD"), state_obj, approve)
    assert sum(state_obj.ledger.balances.values()) == opening + 123
