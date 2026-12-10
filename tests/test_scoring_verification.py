"""Independent scoring checks against the real history, facts, and HTTP pipeline."""

from copy import deepcopy

import pytest

from app.builtin_facts import resolve_facts
from app.contracts import CompiledRuleset, SessionState
from app.features import compute_feature
from app.history import HistoryStore
from app.ledger import init_ledger
from test_features import OFFICIAL_FEATURE_CONTRACTS, event, stamp
from test_integration import ACK, anyio_backend, customer, envelope, judge, money, ruleset, start, transfer


def _set_path(row, path, value):
    head, dot, tail = path.partition(".")
    if dot:
        row[head][tail] = value
    else:
        row[head] = value


@pytest.mark.parametrize("name", sorted(OFFICIAL_FEATURE_CONTRACTS))
def test_scoring_historical(name):
    kinds, key, window, aggregate, value_path, includes_current = OFFICIAL_FEATURE_CONTRACTS[name]
    kind = "TRANSFER" if "TRANSFER" in kinds else min(kinds)
    amount = 10000 if name == "f.dev_big_60m" else 73
    recent = event(kind, seq=2, ts=stamp(-window) if window is not None else stamp(-3, 1),
                   amount=amount, success=name == "f.mins_since_login",
                   memo="accepted", method="CALL_CENTER", new_device_id="D-AFTER",
                   agent_id="AG-BEFORE")
    # Keep received_at out of the decision window even for the exact ts boundary.
    recent["received_at"] = stamp(180)
    current = deepcopy(recent)
    current.update(seq=9, ts=stamp(), received_at=stamp(1), amount=83,
                   memo="current", method="SMS_OTP", new_device_id="D-CURRENT")
    if name == "f.dev_big_60m":
        current["amount"] = 10001
    if includes_current and aggregate == "distinct":
        _set_path(current, value_path, "NEW")

    history = HistoryStore()
    empty = 0 if aggregate in {"count", "sum", "distinct"} else None
    current_only = (1 if aggregate == "distinct" else 83) if includes_current else empty
    assert compute_feature(name, current, history) == current_only

    outside = deepcopy(recent)
    outside.update(seq=1, ts=stamp(-window, -1) if window is not None else stamp(-10),
                   memo="older", method="EARLIER", new_device_id="D-BEFORE")
    if aggregate in {"max", "sum"}:
        outside["amount"] = 211
    if aggregate == "distinct":
        _set_path(outside, value_path, "OLD")
    history.append(outside)
    if window is not None:
        assert compute_feature(name, current, history) == current_only
    history.append(recent)

    wrong_group = deepcopy(recent)
    wrong_group.update(seq=3, ts=stamp(-1), memo="wrong group", method="WRONG",
                       new_device_id="D-WRONG", agent_id="AG-WRONG")
    if aggregate in {"max", "sum"}:
        wrong_group["amount"] = 211
    if aggregate == "distinct":
        _set_path(wrong_group, value_path, "WRONG")
    _set_path(wrong_group, key, "WRONG-GROUP")
    history.append(wrong_group)
    if window is not None:
        future = deepcopy(recent)
        future.update(seq=4, ts=stamp(seconds=1))
        if aggregate in {"max", "sum"}:
            future["amount"] = 211
        if aggregate == "distinct":
            _set_path(future, value_path, "FUTURE")
        history.append(future)

    expected = {
        "count": 1,
        "sum": amount + 83 if includes_current else amount,
        "max": 83 if includes_current else amount,
        "distinct": 2 if includes_current else 1,
        "minutes_since": 2,
        "latest": {"memo": "accepted", "method": "CALL_CENTER", "new_device_id": "D-AFTER"}
                  .get(value_path),
    }[aggregate]
    result = compute_feature(name, current, history)
    assert type(result) is type(expected)
    assert result == expected
    assert history.by_seq(current["seq"]) is None
    if window is not None:
        at_right_edge = HistoryStore()
        at_right_edge.append({**recent, "ts": current["ts"]})
        assert compute_feature(name, current, at_right_edge) == expected

    missing_group = deepcopy(current)
    parent, dot, child = key.partition(".")
    if dot:
        del missing_group[parent][child]
    else:
        del missing_group[key]
    assert compute_feature(name, missing_group, history) is None
    _set_path(current, key, None)
    assert compute_feature(name, current, history) is None


@pytest.fixture
def builtin_inputs():
    sid = "scoring-builtin"
    config = start(sid, balance=9007199254743999)["config"]
    history = HistoryStore()
    payee = {"account_id": "X-1", "bank": "Example", "name": "Payee"}
    for seq, second, who, target in [
        (2, 5250, 1, payee),
        (3, 5341, 1, payee),
        (4, 5398, 1, {**payee, "account_id": "X-2"}),
        (5, 5399, 2, payee),
    ]:
        history.append(envelope(sid, seq, "BENEFICIARY_ADD", second=second,
                                customer=customer(who), beneficiary=target))
    ledger = init_ledger(config)
    ledger.confirmed_fraud_payees.add("X-1")
    state = SessionState(sid, config, 6, history,
                         CompiledRuleset("score", {"decision": "APPROVE", "reason": "NONE"}, []), ledger)
    current = transfer(sid, 6, 9007199254740995, second=5400)
    current["customer"]["avg_monthly_out"] = 3
    current["counterparty"]["first_seen"] = "2026-12-08"
    current["received_at"] = "2026-12-12T09:00:00+06:00"
    return current, state


@pytest.mark.parametrize(("name", "expected"), [
    ("account.balance", 9007199254743999),
    ("txn.hour", 0),
    ("txn.geo_is_home", True),
    ("txn.amount_pct_of_monthly_avg", 300239975158033166),
    ("counterparty.is_new", False),
    ("counterparty.first_seen_days", 3),
    ("counterparty.confirmed_fraud", True),
    ("counterparty.mins_since_beneficiary_add", 0),
], ids=[
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
])
def test_scoring_builtin(builtin_inputs, name, expected):
    current, state = builtin_inputs
    actual = resolve_facts(current, state, {name})[name]
    assert type(actual) is type(expected)
    assert actual == expected
    login = envelope(state.session_id, 6, "LOGIN", customer=customer(),
                     device_id="D-1", geo="Dhaka", success=True)
    assert resolve_facts(login, state, {name})[name] is None


def test_builtin_missing_zero_and_nonmatching_payee(builtin_inputs):
    current, state = builtin_inputs
    current["customer"]["avg_monthly_out"] = 0
    current["geo"] = "dhaka"
    current["counterparty"].update(account_id="X-unknown", first_seen=None)
    expected = {
        "txn.amount_pct_of_monthly_avg": 900719925474099500,
        "txn.geo_is_home": False,
        "counterparty.is_new": True,
        "counterparty.first_seen_days": None,
        "counterparty.confirmed_fraud": False,
        "counterparty.mins_since_beneficiary_add": None,
    }
    assert resolve_facts(current, state, set(expected)) == expected
    bill = envelope(state.session_id, 6, "BILL_PAY", customer=customer(),
                    account_id="A-1", amount=1, biller_category="UTILITY")
    assert resolve_facts(bill, state, {"txn.geo_is_home", "counterparty.is_new"}) == {
        "txn.geo_is_home": None, "counterparty.is_new": None,
    }


@pytest.mark.integration
@pytest.mark.anyio
@pytest.mark.parametrize("error", [
    "MALFORMED_JSON", "MISSING_FIELD", "INVALID_FIELD", "UNKNOWN_TYPE", "UNKNOWN_SESSION", "UNKNOWN_ACCOUNT",
])
async def test_400_mappings_leave_sequence_and_balance_untouched(judge, error):
    sid = "scoring-error"
    valid = transfer(sid, 2, 100)
    absent = dict(valid)
    del absent["amount"]
    invalid = {
        "MALFORMED_JSON": b'{"session_id":"scoring-error","seq":2,',
        "MISSING_FIELD": absent,
        "INVALID_FIELD": {**valid, "amount": True},
        "UNKNOWN_TYPE": {**valid, "type": "UNPUBLISHED"},
        "UNKNOWN_SESSION": valid,
        "UNKNOWN_ACCOUNT": {**valid, "account_id": "A-unknown"},
    }
    if error != "UNKNOWN_SESSION":
        await judge.expect(start(sid), ACK)
    assert await judge.expect(invalid[error], {"error": error}, status=400) == {"error": error}
    if error == "UNKNOWN_SESSION":
        await judge.expect(start(sid), ACK)
    await judge.expect(valid, money("APPROVE", 9900, facts={}))


@pytest.mark.integration
@pytest.mark.anyio
async def test_history_excludes_replays_mismatches_invalid_and_skipped_events(judge):
    sid = "scoring-history"
    other = "scoring-isolated"
    await judge.expect(start(sid), ACK)
    text = (
        "If the account has already sent 2 or more outgoing payments (transfers, MFS cash-outs, "
        "card payments or bill payments) in the 10 minutes before this one, then hold it as mule activity."
    )
    rule = ruleset("history", rule_id="HISTORY", text=text)
    await judge.expect(start(other, rules=rule), ACK)

    at_boundary = transfer(sid, 2, 100, second=10)
    at_boundary["received_at"] = "2026-12-10T23:30:00+06:00"
    expected = money("APPROVE", 9900, facts={})
    original = await judge.expect(at_boundary, expected)
    assert await judge.expect(at_boundary, expected) == original
    assert await judge.expect({**at_boundary, "amount": 101},
                              {"error": "PAYLOAD_MISMATCH"}, status=409) == {"error": "PAYLOAD_MISMATCH"}

    skipped = transfer(sid, 3, 100, second=12)
    await judge.expect({**skipped, "amount": True}, {"error": "INVALID_FIELD"}, status=400)
    await judge.expect(transfer(sid, 4, 100, second=15), money("APPROVE", 9800, facts={}))
    assert await judge.expect(skipped, {"error": "STALE_SEQ"}, status=409) == {"error": "STALE_SEQ"}
    await judge.expect(envelope(sid, 5, "RULES_UPDATE", second=20, rules=rule), ACK)

    await judge.expect(transfer(sid, 6, 200, second=610), money(
        "HOLD", 9600, reason="MULE_ACTIVITY", rule="HISTORY", facts={"f.out_count_10m": 2},
    ))
    # One second later seq 2 expires, and the earlier HOLD at seq 6 is in history.
    await judge.expect(transfer(sid, 7, 300, second=611), money(
        "HOLD", 9300, reason="MULE_ACTIVITY", rule="HISTORY", facts={"f.out_count_10m": 2},
    ))
    await judge.expect(transfer(other, 2, 200, second=610), money(
        "APPROVE", 9800, facts={"f.out_count_10m": 0},
    ))


@pytest.mark.integration
@pytest.mark.anyio
async def test_failed_start_and_update_consume_their_slots_and_replay_422(judge):
    sid = "scoring-compile"
    error = {"error": "COMPILATION_FAILED"}
    broken_start = start(sid, rules=ruleset("bad-start", text="A rule without an outcome."))
    assert await judge.expect(broken_start, error, status=422) == error
    assert await judge.expect(broken_start, error, status=422) == error
    await judge.expect(transfer(sid, 2, 100), money("APPROVE", 9900, facts={}))
    replacement = ruleset("bad-update", text="Another rule without an outcome.")
    replacement["default"]["decision"] = "DECLINE"
    broken_update = envelope(sid, 3, "RULES_UPDATE", rules=replacement)
    assert await judge.expect(broken_update, error, status=422) == error
    assert await judge.expect(broken_update, error, status=422) == error
    await judge.expect(transfer(sid, 4, 100), money("APPROVE", 9800, facts={}))
