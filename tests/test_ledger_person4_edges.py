from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.contracts import RuleResult, SessionState
from app.ledger import LedgerError, available_balance, init_ledger, is_confirmed_fraud
from app.pipeline import process_event as _process_event


class MemoryHistory:
    def __init__(self):
        self.events = {}

    def by_seq(self, seq):
        return self.events.get(seq)


def state(balance=1000, capacity=5, accounts=None):
    account_list = accounts or [{"account_id": "A1", "customer_id": "C1", "balance": balance}]
    config = {
        "accounts": account_list,
        "hold_capacity_per_hour": capacity,
    }
    return SessionState(
        session_id="S-test",
        config=config,
        next_seq=1,
        history=MemoryHistory(),
        rules=None,
        ledger=init_ledger(config),
    )


def process_event(event, state_obj, decide_rules):
    response = _process_event(event, state_obj, decide_rules)
    if isinstance(event.get("seq"), int) and not isinstance(event.get("seq"), bool):
        state_obj.history.events[event["seq"]] = event
    return response


def approve(_event):
    return RuleResult(decision="APPROVE", reason_codes=["NONE"], matched_rules=[], freeze=False, facts={})


def hold(_event):
    return RuleResult(decision="HOLD", reason_codes=["ACCOUNT_TAKEOVER"], matched_rules=["R-HOLD"], freeze=False, facts={"score": 10})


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


def test_receiver_frozen_gets_credit_and_unknown_internal_receiver_is_rejected_without_state_change():
    state_obj = state(500, accounts=[
        {"account_id": "A1", "customer_id": "C1", "balance": 500},
        {"account_id": "X1", "customer_id": "C2", "balance": 100},
    ])
    state_obj.ledger.frozen_accounts.add("X1")
    process_event(money(kind="TRANSFER", amount=200, rail="INTERNAL", payee="X1"), state_obj, approve)
    assert available_balance(state_obj.ledger, "X1") == 300

    before = deepcopy(state_obj)
    calls = []
    with pytest.raises(LedgerError):
        process_event(
            money(seq=2, kind="TRANSFER", amount=50, rail="INTERNAL", payee="NO-SUCH-A"),
            state_obj,
            lambda event: calls.append(event) or approve(event),
        )
    assert calls == []
    assert state_obj.ledger == before.ledger
    assert state_obj.config == before.config
    assert state_obj.next_seq == before.next_seq
    assert state_obj.history.events == before.history.events


def test_unknown_internal_receiver_on_hold_path_is_rejected_without_state_change():
    state_obj = state(500)
    before = deepcopy(state_obj)
    calls = []
    with pytest.raises(LedgerError):
        process_event(
            money(seq=1, kind="TRANSFER", amount=100, rail="INTERNAL", payee="NO-SUCH-A"),
            state_obj,
            lambda event: calls.append(event) or hold(event),
        )
    assert calls == []
    assert state_obj.ledger == before.ledger
    assert state_obj.config == before.config
    assert state_obj.next_seq == before.next_seq
    assert state_obj.history.events == before.history.events


def test_internal_approval_credit_failure_does_not_debit_sender(monkeypatch):
    state_obj = state(500, accounts=[
        {"account_id": "A1", "customer_id": "C1", "balance": 500},
        {"account_id": "X1", "customer_id": "C2", "balance": 100},
    ])
    before = deepcopy(state_obj)
    monkeypatch.setattr("app.pipeline.credit", lambda *_args: False)

    with pytest.raises(LedgerError):
        process_event(money(seq=1, kind="TRANSFER", amount=200, rail="INTERNAL", payee="X1"), state_obj, approve)

    assert state_obj.ledger == before.ledger
    assert state_obj.history.events == before.history.events


def test_internal_legit_capture_credit_failure_leaves_hold_open(monkeypatch):
    state_obj = state(500, accounts=[
        {"account_id": "A1", "customer_id": "C1", "balance": 500},
        {"account_id": "X1", "customer_id": "C2", "balance": 100},
    ])
    process_event(money(seq=1, kind="TRANSFER", amount=200, rail="INTERNAL", payee="X1"), state_obj, hold)
    before = deepcopy(state_obj)
    monkeypatch.setattr("app.holds.credit", lambda *_args: False)

    with pytest.raises(LedgerError):
        process_event(verdict(1, "LEGIT"), state_obj, approve)

    assert state_obj.ledger == before.ledger
    assert state_obj.history.events == before.history.events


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

    state_obj.config["hold_capacity_per_hour"] = 1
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
    if base_decision == "APPROVE" and rail == "INTERNAL":
        state_obj.ledger.balances["PX"] = 100
    if base_decision == "ACCOUNT_FROZEN":
        state_obj.ledger.frozen_accounts.add("A1")
    elif base_decision == "INSUFFICIENT_FUNDS":
        state_obj.ledger.balances["A1"] = 50

    def result(_event):
        if base_decision == "DECLINE":
            return RuleResult(decision="DECLINE", reason_codes=["MULE_ACTIVITY"], matched_rules=["R"], freeze=False, facts={})
        return approve(_event)

    response = process_event(money(seq=1, kind="TRANSFER", amount=100, rail=rail, payee="PX"), state_obj, result)
    expected_decision = {
        "APPROVE": "APPROVE",
        "DECLINE": "DECLINE",
        "ACCOUNT_FROZEN": "DECLINE",
        "INSUFFICIENT_FUNDS": "DECLINE",
    }[base_decision]
    expected_reason = {
        "APPROVE": ["NONE"],
        "DECLINE": ["MULE_ACTIVITY"],
        "ACCOUNT_FROZEN": ["ACCOUNT_FROZEN"],
        "INSUFFICIENT_FUNDS": ["INSUFFICIENT_FUNDS"],
    }[base_decision]
    expected_matches = ["R"] if base_decision == "DECLINE" else []
    expected_balance = {"APPROVE": 400, "DECLINE": 500, "ACCOUNT_FROZEN": 500, "INSUFFICIENT_FUNDS": 50}[base_decision]
    assert response["decision"] == expected_decision
    assert response["reason_codes"] == expected_reason
    assert response["matched_rules"] == expected_matches
    assert response["actions"] == []
    assert response["balance_after"] == expected_balance

    process_event(verdict(1, "FRAUD"), state_obj, approve)
    assert is_confirmed_fraud(state_obj.ledger, "PX")
    assert state_obj.history.by_seq(1)["type"] == "TRANSFER"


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
        return RuleResult(decision="DECLINE", reason_codes=["ACCOUNT_TAKEOVER"], matched_rules=["R"], freeze=True, facts={})
    freeze_result = process_event(money(seq=4, kind="CARD_TXN", amount=10), state_obj, freezing)
    assert freeze_result["decision"] == "DECLINE"
    assert "A1" in state_obj.ledger.frozen_accounts

    def hold_freeze(_event):
        return RuleResult(decision="HOLD", reason_codes=["ACCOUNT_TAKEOVER"], matched_rules=["R"], freeze=True, facts={})
    state_obj2 = state(500)
    hold_result = process_event(money(seq=5), state_obj2, hold_freeze)
    assert hold_result["decision"] == "HOLD"
    assert "A1" not in state_obj2.ledger.frozen_accounts

    frozen_hold_state = state(500)
    process_event(money(seq=6, kind="CARD_TXN", amount=20), frozen_hold_state, hold)
    frozen_hold_state.ledger.frozen_accounts.add("A1")
    process_event(verdict(6, "FRAUD"), frozen_hold_state, approve)
    assert available_balance(frozen_hold_state.ledger, "A1") == 500

    frozen_capture_state = state(500)
    process_event(money(seq=7, kind="CARD_TXN", amount=20), frozen_capture_state, hold)
    frozen_capture_state.ledger.frozen_accounts.add("A1")
    process_event(verdict(7, "LEGIT"), frozen_capture_state, approve)
    assert available_balance(frozen_capture_state.ledger, "A1") == 480
    assert frozen_capture_state.ledger.open_holds == {}


def test_money_safety_large_equal_overfunded_and_no_negative_reservations():
    large = 2 ** 32 + 123
    state_obj = state(large)
    exact = process_event(money(seq=1, amount=large), state_obj, approve)
    assert exact["decision"] == "APPROVE"
    assert available_balance(state_obj.ledger, "A1") == 0

    over = process_event(money(seq=2, amount=1), state_obj, approve)
    assert over["decision"] == "DECLINE"
    assert over["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert over["matched_rules"] == []
    assert over["actions"] == []
    assert over["balance_after"] == 0
    assert available_balance(state_obj.ledger, "A1") == 0

    state_obj2 = state(500)
    held = process_event(money(seq=1, amount=300), state_obj2, hold)
    assert held["decision"] == "HOLD"
    blocked = process_event(money(seq=2, amount=201), state_obj2, approve)
    assert blocked["decision"] == "DECLINE"
    assert blocked["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert blocked["matched_rules"] == []
    assert blocked["actions"] == []
    assert blocked["balance_after"] == 200
    assert available_balance(state_obj2.ledger, "A1") == 200  # 500 - 300 reserved = 200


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
        hold.amount for hold in state_obj.ledger.open_holds.values()
    )
    assert total_with_hold == opening + 123

    process_event(verdict(3, "LEGIT"), state_obj, approve)
    assert sum(state_obj.ledger.balances.values()) == opening + 123

    process_event(money(seq=4, kind="TRANSFER", amount=100, rail="INTERNAL", payee="X1"), state_obj, hold)
    process_event(verdict(4, "FRAUD"), state_obj, approve)
    assert sum(state_obj.ledger.balances.values()) == opening + 123


def test_unknown_type_with_amount_is_ack_and_missing_money_amount_is_error():
    state_obj = state(500)
    before = dict(state_obj.ledger.balances)

    response = process_event(
        {"seq": 1, "type": "UNRECOGNIZED_EVENT", "account_id": "A1", "amount": 100},
        state_obj,
        approve,
    )
    assert response == {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }
    assert dict(state_obj.ledger.balances) == before

    with pytest.raises(LedgerError):
        process_event({"seq": 2, "type": "CARD_TXN", "account_id": "A1"}, state_obj, approve)
    assert dict(state_obj.ledger.balances) == before


def _rule_result_missing_facts():
    result = RuleResult(decision="APPROVE", reason_codes=["NONE"], matched_rules=[], freeze=False, facts={})
    del result.facts
    return result


@pytest.mark.parametrize("bad_result", [
    RuleResult(decision="ACK", reason_codes=["NONE"], matched_rules=[], freeze=False, facts={}),
    RuleResult(decision="BLOCK", reason_codes=["NONE"], matched_rules=[], freeze=False, facts={}),
    _rule_result_missing_facts(),
    SimpleNamespace(decision="APPROVE", reason_codes=["NONE"], matched_rules=[], freeze=False),
    RuleResult(decision="APPROVE", reason_codes="NONE", matched_rules=[], freeze=False, facts={}),
])
def test_invalid_rule_result_raises_without_any_state_change(bad_result):
    state_obj = state(500)
    before_balances = dict(state_obj.ledger.balances)
    before_frozen = set(state_obj.ledger.frozen_accounts)
    before_holds = dict(state_obj.ledger.open_holds)
    before_capacity = dict(state_obj.ledger.hold_usage)

    with pytest.raises(LedgerError):
        process_event(money(seq=1), state_obj, lambda _event: bad_result)

    assert state_obj.ledger.balances == before_balances
    assert state_obj.ledger.frozen_accounts == before_frozen
    assert state_obj.ledger.open_holds == before_holds
    assert state_obj.ledger.hold_usage == before_capacity
    assert state_obj.history.by_seq(1) is None


def test_invalid_hold_timestamp_raises_before_state_change():
    state_obj = state(500, capacity=1)
    event = money(seq=1, ts="not-an-iso-timestamp")
    before = dict(state_obj.ledger.balances)

    with pytest.raises(LedgerError):
        process_event(event, state_obj, hold)

    assert state_obj.ledger.balances == before
    assert state_obj.ledger.open_holds == {}
    assert state_obj.ledger.hold_usage == {}
    assert state_obj.history.by_seq(1) is None
