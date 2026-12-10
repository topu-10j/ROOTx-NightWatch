import json
import random
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.ledger import (
    available_balance,
    init_ledger,
    is_confirmed_fraud,
)
from app.pipeline import process_event


def state_with(balance=1000, capacity=5, account_id="A1"):
    state = SimpleNamespace()
    state.ledger = init_ledger({
        "accounts": [{"account_id": account_id, "customer_id": "C1", "balance": balance}],
        "hold_capacity_per_hour": capacity,
    })
    return state


def approve(_event):
    return SimpleNamespace(
        decision="APPROVE",
        reason_codes=["NONE"],
        matched_rules=[],
        freeze=False,
        facts={},
    )


def hold(_event):
    return SimpleNamespace(
        decision="HOLD",
        reason_codes=["ACCOUNT_TAKEOVER"],
        matched_rules=["R-HOLD"],
        freeze=False,
        facts={"score": 10},
    )


def money_event(seq=1, kind="CARD_TXN", account="A1", amount=100, ts="2026-12-10T10:00:00+06:00", rail=None, payee="X1"):
    event = {"seq": seq, "ts": ts, "received_at": ts, "type": kind, "account_id": account, "amount": amount}
    if kind == "TRANSFER":
        event["rail"] = rail
        event["counterparty"] = {"account_id": payee}
    return event


def test_opening_balance_and_confirmed_fraud_defaults():
    state = state_with(12345678901234567890)
    assert available_balance(state.ledger, "A1") == 12345678901234567890
    assert is_confirmed_fraud(state.ledger, "X1") is False
    assert isinstance(available_balance(state.ledger, "A1"), int)


@pytest.mark.parametrize("kind", ["SALARY_CREDIT", "REMITTANCE_IN"])
def test_money_in_credits_frozen_account_without_rules(kind):
    state = state_with(100)
    state.ledger.frozen_accounts.add("A1")
    calls = []
    response = process_event(
        {"seq": 1, "ts": "2026-12-10T10:00:00+06:00", "type": kind, "account_id": "A1", "amount": 50},
        state,
        lambda event: calls.append(event),
    )
    assert calls == []
    assert response["decision"] == "APPROVE"
    assert available_balance(state.ledger, "A1") == 150
    assert "A1" in state.ledger.frozen_accounts


def test_frozen_and_insufficient_funds_skip_rules():
    state = state_with(100)
    state.ledger.frozen_accounts.add("A1")
    calls = []
    frozen = process_event(money_event(amount=10), state, lambda event: calls.append(event))
    assert frozen["decision"] == "DECLINE"
    assert frozen["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert frozen["matched_rules"] == []
    assert frozen["actions"] == []
    assert calls == []

    state.ledger.frozen_accounts.clear()
    short = process_event(money_event(seq=2, amount=101), state, lambda event: calls.append(event))
    assert short["decision"] == "DECLINE"
    assert short["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert short["matched_rules"] == []
    assert short["actions"] == []
    assert calls == []


@pytest.mark.parametrize("kind", ["TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"])
def test_approve_debits_every_money_out_type(kind):
    state = state_with(500)
    event = money_event(kind=kind, amount=200)
    if kind == "TRANSFER":
        event["rail"] = "NPSB"
    response = process_event(event, state, approve)
    assert response["decision"] == "APPROVE"
    assert response["balance_after"] == 300
    assert available_balance(state.ledger, "A1") == 300


def test_exact_funds_equal_amount_is_allowed():
    state = state_with(100)
    response = process_event(money_event(amount=100), state, approve)
    assert response["decision"] == "APPROVE"
    assert response["balance_after"] == 0


def test_one_short_is_declined():
    state = state_with(99)
    response = process_event(money_event(amount=100), state, approve)
    assert response["decision"] == "DECLINE"
    assert response["reason_codes"] == ["INSUFFICIENT_FUNDS"]


def test_decline_changes_no_balance_or_reservations():
    state = state_with(500)

    def decline(_event):
        return SimpleNamespace(decision="DECLINE", reason_codes=["CARD_TESTING"], matched_rules=["R-D"], freeze=False, facts={"x": 1})

    response = process_event(money_event(amount=100), state, decline)
    assert response["decision"] == "DECLINE"
    assert available_balance(state.ledger, "A1") == 500
    assert state.ledger.reservations == {}


def test_hold_reserves_and_reservation_blocks_later_debit():
    state = state_with(500)
    held = process_event(money_event(seq=1, amount=300), state, hold)
    assert held["decision"] == "HOLD"
    assert held["balance_after"] == 200
    assert available_balance(state.ledger, "A1") == 200

    calls = []
    blocked = process_event(money_event(seq=2, amount=201), state, lambda event: calls.append(event))
    assert blocked["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert calls == []


def test_hold_capacity_limit_and_converted_hold_debits():
    state = state_with(1000, capacity=2)
    for seq in (1, 2, 3):
        response = process_event(money_event(seq=seq, amount=100), state, hold)
        if seq <= 2:
            assert response["decision"] == "HOLD"
        else:
            assert response["decision"] == "APPROVE"
            assert response["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
            assert response["matched_rules"] == ["R-HOLD"]
            assert response["facts"] == {"score": 10}
    assert available_balance(state.ledger, "A1") == 700


def test_capacity_is_per_exact_dhaka_hour_and_resets_at_midnight():
    state = state_with(1000, capacity=1)
    first = process_event(money_event(seq=1, amount=100, ts="2026-12-10T23:59:00+06:00"), state, hold)
    second = process_event(money_event(seq=2, amount=100, ts="2026-12-10T23:59:30+06:00"), state, hold)
    third = process_event(money_event(seq=3, amount=100, ts="2026-12-11T00:00:00+06:00"), state, hold)
    fourth = process_event(money_event(seq=4, amount=100, ts="2026-12-11T00:30:00+06:00"), state, hold)
    assert first["decision"] == "HOLD"
    assert second["decision"] == "APPROVE"
    assert third["decision"] == "HOLD"
    assert fourth["decision"] == "APPROVE"


def test_same_hour_on_different_dates_is_different_bucket():
    state = state_with(1000, capacity=1)
    day1 = process_event(money_event(seq=1, ts="2026-12-10T10:00:00+06:00"), state, hold)
    day1_again = process_event(money_event(seq=2, ts="2026-12-10T10:30:00+06:00"), state, hold)
    day2 = process_event(money_event(seq=3, ts="2026-12-11T10:00:00+06:00"), state, hold)
    assert day1["decision"] == "HOLD"
    assert day1_again["decision"] == "APPROVE"
    assert day2["decision"] == "HOLD"


def test_converted_hold_does_not_consume_capacity():
    state = state_with(1000, capacity=0)
    first = process_event(money_event(seq=1, ts="2026-12-10T10:00:00+06:00"), state, hold)
    second = process_event(money_event(seq=2, ts="2026-12-10T10:00:00+06:00"), state, hold)
    assert first["decision"] == "APPROVE"
    assert second["decision"] == "APPROVE"
    assert state.ledger.hold_usage == {}


def test_capacity_is_not_returned_after_verdict():
    state = state_with(1000, capacity=1)
    response = process_event(money_event(seq=1, ts="2026-12-10T10:00:00+06:00"), state, hold)
    assert response["decision"] == "HOLD"
    process_event({"seq": 2, "ts": "2026-12-10T10:05:00+06:00", "type": "ANALYST_VERDICT", "ref_seq": 1, "verdict": "FRAUD"}, state, approve)
    next_hold = process_event(money_event(seq=3, ts="2026-12-10T10:10:00+06:00"), state, hold)
    assert next_hold["decision"] == "APPROVE"
    assert next_hold["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]


def test_freeze_only_on_final_decline_freeze_and_later_money_out_is_frozen():
    state = state_with(500)

    def freezing(_event):
        return SimpleNamespace(decision="DECLINE", reason_codes=["ACCOUNT_TAKEOVER"], matched_rules=["R-FREEZE"], freeze=True, facts={})

    response = process_event(money_event(seq=1, amount=100), state, freezing)
    assert response["actions"] == [{"type": "FREEZE", "account_id": "A1"}]
    assert "A1" in state.ledger.frozen_accounts

    later = process_event(money_event(seq=2, amount=1), state, approve)
    assert later["decision"] == "DECLINE"
    assert later["reason_codes"] == ["ACCOUNT_FROZEN"]


def test_freeze_flag_with_hold_does_not_freeze():
    state = state_with(500)
    result = SimpleNamespace(decision="HOLD", reason_codes=["ACCOUNT_TAKEOVER"], matched_rules=["R"], freeze=True, facts={})
    response = process_event(money_event(), state, lambda _event: result)
    assert response["decision"] == "HOLD"
    assert response["actions"] == []
    assert "A1" not in state.ledger.frozen_accounts


def test_internal_approved_credit_receiver_immediately():
    state = state_with(500)
    state.ledger.balances["X1"] = 100
    event = money_event(kind="TRANSFER", amount=200, rail="INTERNAL", payee="X1")
    response = process_event(event, state, approve)
    assert response["balance_after"] == 300
    assert available_balance(state.ledger, "X1") == 300


def test_internal_hold_fraud_release():
    state = state_with(500)
    state.ledger.balances["X1"] = 100
    response = process_event(money_event(seq=10, kind="TRANSFER", amount=200, rail="INTERNAL", payee="X1"), state, hold)
    assert response["decision"] == "HOLD"
    assert available_balance(state.ledger, "A1") == 300
    assert available_balance(state.ledger, "X1") == 100

    process_event({"seq": 11, "ts": "2026-12-10T10:01:00+06:00", "type": "ANALYST_VERDICT", "ref_seq": 10, "verdict": "FRAUD"}, state, approve)
    assert available_balance(state.ledger, "A1") == 500
    assert available_balance(state.ledger, "X1") == 100


def test_internal_hold_legit_credits_receiver_without_double_debit():
    state = state_with(500)
    state.ledger.balances["X1"] = 100
    held = process_event(money_event(seq=20, kind="TRANSFER", amount=200, rail="INTERNAL", payee="X1"), state, hold)
    assert held["decision"] == "HOLD"
    verdict = {"seq": 21, "ts": "2026-12-10T10:01:00+06:00", "type": "ANALYST_VERDICT", "ref_seq": 20, "verdict": "LEGIT"}
    process_event(verdict, state, approve)
    assert available_balance(state.ledger, "A1") == 300
    assert available_balance(state.ledger, "X1") == 300
    process_event(verdict, state, approve)
    assert available_balance(state.ledger, "A1") == 300
    assert available_balance(state.ledger, "X1") == 300


@pytest.mark.parametrize("verdict", ["FRAUD", "LEGIT"])
def test_repeated_verdicts_have_no_extra_money_effect(verdict):
    state = state_with(500)
    process_event(money_event(seq=1, kind="TRANSFER", amount=200, rail="INTERNAL", payee="X1"), state, hold)
    for _ in range(2):
        process_event({"seq": 2, "ts": "2026-12-10T10:01:00+06:00", "type": "ANALYST_VERDICT", "ref_seq": 1, "verdict": verdict}, state, approve)
    assert available_balance(state.ledger, "A1") in (300, 500)


@pytest.mark.parametrize("kind,rail,decision", [
    ("TRANSFER", "INTERNAL", "APPROVE"),
    ("TRANSFER", "NPSB", "DECLINE"),
    ("CARD_TXN", None, "APPROVE"),
])
def test_verdict_on_non_hold_or_non_money_or_unknown_has_no_money_effect(kind, rail, decision):
    state = state_with(500)
    event = money_event(seq=1, kind=kind, rail=rail, amount=100)
    response = process_event(event, state, approve if decision == "APPROVE" else lambda _e: SimpleNamespace(
        decision="DECLINE", reason_codes=["CARD_TESTING"], matched_rules=[], freeze=False, facts={}
    ))
    before = dict(state.ledger.balances)
    process_event({"seq": 2, "ts": "2026-12-10T10:01:00+06:00", "type": "ANALYST_VERDICT", "ref_seq": 1, "verdict": "FRAUD"}, state, approve)
    assert dict(state.ledger.balances) == before or kind == "TRANSFER" and rail == "INTERNAL"
    assert state.ledger.records[1]["final_decision"] == response["decision"]


@pytest.mark.parametrize("kind", ["TRANSFER", "NPSB"])
def test_fraud_verdict_marks_transfer_payee_even_if_declined_or_approved(kind):
    state = state_with(500)
    if kind == "TRANSFER":
        event = money_event(seq=1, kind="TRANSFER", rail="NPSB", payee="X9", amount=100)
        process_event(event, state, approve)
    else:
        event = money_event(seq=1, kind="TRANSFER", rail="NPSB", payee="X9", amount=100)
        process_event(event, state, lambda _e: SimpleNamespace(decision="DECLINE", reason_codes=["MULE_ACTIVITY"], matched_rules=["R"], freeze=False, facts={}))
    process_event({"seq": 2, "type": "ANALYST_VERDICT", "ref_seq": 1, "verdict": "FRAUD"}, state, approve)
    assert is_confirmed_fraud(state.ledger, "X9")


def test_unknown_and_future_verdict_have_no_effect():
    state = state_with(500)
    before = dict(state.ledger.balances)
    for ref in (999, 1):
        process_event({"seq": 100, "type": "ANALYST_VERDICT", "ref_seq": ref, "verdict": "FRAUD"}, state, approve)
    assert dict(state.ledger.balances) == before


def test_non_money_events_return_exact_ack():
    state = state_with(500)
    for event_type in ["LOGIN", "SIM_SWAP", "DEVICE_CHANGE", "PASSWORD_RESET", "BENEFICIARY_ADD", "SESSION_START", "SESSION_END", "RULES_UPDATE"]:
        assert process_event({"seq": 1, "type": event_type}, state, approve) == {
            "decision": "ACK",
            "reason_codes": ["NONE"],
            "matched_rules": [],
            "actions": [],
        }


def test_every_money_response_has_required_typed_keys():
    state = state_with(500)
    for kind in ["SALARY_CREDIT", "REMITTANCE_IN", "TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"]:
        event = money_event(seq=1, kind=kind, amount=10)
        if kind == "TRANSFER":
            event["rail"] = "NPSB"
        response = process_event(event, state, approve)
        assert set(response) >= {"decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts", "explanation"}
        assert isinstance(response["balance_after"], int)
        assert not isinstance(response["balance_after"], bool)
        assert isinstance(response["reason_codes"], list)
        assert isinstance(response["matched_rules"], list)
        assert isinstance(response["actions"], list)
        assert isinstance(response["facts"], dict)
        assert isinstance(response["explanation"], str) and response["explanation"]


def test_thirty_debit_burst_never_overdraws():
    state = state_with(100)
    debits = 0
    for seq in range(1, 31):
        response = process_event(money_event(seq=seq, kind="CARD_TXN", amount=10), state, approve)
        if response["decision"] == "APPROVE":
            debits += 10
        assert available_balance(state.ledger, "A1") >= 0
    assert debits <= 100


def test_seeded_random_conservation_against_independent_oracle():
    rng = random.Random(1234)
    state = state_with(10000)
    state.ledger.balances["X1"] = 5000

    opening_total = 15000
    money_in = 0
    final_external_debits = 0

    for seq in range(1, 101):
        kind = rng.choice(["CARD_TXN", "BILL_PAY", "TRANSFER", "SALARY_CREDIT"])
        amount = rng.randint(1, 500)
        ts = "2026-12-10T10:{:02d}:00+06:00".format(seq % 60)
        event = money_event(seq=seq, kind=kind, amount=amount, ts=ts)
        if kind == "TRANSFER":
            event["rail"] = rng.choice(["NPSB", "INTERNAL"])
            event["counterparty"] = {"account_id": "X1"}
        decision = rng.choice(["APPROVE", "HOLD", "DECLINE"])

        def fake(_event, chosen=decision):
            return SimpleNamespace(decision=chosen, reason_codes=["NONE"], matched_rules=[], freeze=False, facts={})

        response = process_event(event, state, fake)

        if kind in ("SALARY_CREDIT", "REMITTANCE_IN"):
            money_in += amount
        elif response["decision"] == "APPROVE":
            if kind != "TRANSFER" or event["rail"] != "INTERNAL":
                final_external_debits += amount

        ledger_total = sum(state.ledger.balances.values()) + sum(
            hold["amount"] for hold in state.ledger.reservations.values() if hold["open"]
        )
        assert ledger_total == opening_total + money_in - final_external_debits
        assert available_balance(state.ledger, "A1") >= 0


def test_night_zero_replay():
    fixture = Path(__file__).with_name("fixtures") / "night_0.json"
    night = json.loads(fixture.read_text(encoding="utf-8"))
    start = next(delivery["event"] for delivery in night["deliveries"] if delivery["event"]["type"] == "SESSION_START")
    state = SimpleNamespace()
    state.ledger = init_ledger(start["config"])
    expected_by_seq = {delivery["event"]["seq"]: delivery["body"] for delivery in night["deliveries"]}
    expected_events = {delivery["event"]["seq"]: delivery["event"] for delivery in night["deliveries"]}

    def replay_rules(event):
        body = expected_by_seq[event["seq"]]
        return SimpleNamespace(
            decision=body["decision"],
            reason_codes=body["reason_codes"],
            matched_rules=body["matched_rules"],
            freeze=False,
            facts=body.get("facts", {}),
        )

    for delivery in sorted(night["deliveries"], key=lambda item: item["event"]["seq"]):
        event = delivery["event"]
        response = process_event(event, state, replay_rules)
        expected = delivery["body"]
        assert response["decision"] == expected["decision"]
        assert response["reason_codes"] == expected["reason_codes"]
        assert response["matched_rules"] == expected["matched_rules"]
        assert response["actions"] == expected["actions"]
        if "balance_after" in expected:
            assert response["balance_after"] == expected["balance_after"]
