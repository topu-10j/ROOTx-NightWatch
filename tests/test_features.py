from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from app.aggregations import (
    MISSING, aggregate_events, distinct_values, dotted_get, parse_timestamp,
    strict_json_equal,
)
from app.feature_registry import CURRENT_INCLUSIVE_FEATURES, FEATURES, validate_registry
from app.features import compute_feature, compute_features
from app.history import HistoryStore

BASE = datetime(2026, 12, 10, 12, 0, tzinfo=timezone(timedelta(hours=6)))


def stamp(minutes: int = 0, seconds: int = 0) -> str:
    return (BASE + timedelta(minutes=minutes, seconds=seconds)).isoformat()


class FakeHistory:
    """Frozen HistoryReader test double: earlier accepted events only, seq ordered."""
    def __init__(self, events=()):
        self.events = list(events)
        self.calls = []

    def query(self, *, key, value, types, since=None, until=None):
        self.calls.append((key, value, set(types), since, until))
        rows = []
        for row in sorted(self.events, key=lambda item: item.get("seq", 0)):
            if row.get("type") not in types:
                continue
            actual = dotted_get(row, key)
            if actual is MISSING or not strict_json_equal(actual, value):
                continue
            ts = parse_timestamp(row["ts"])
            if since is not None and ts < since:
                continue
            if until is not None and ts > until:
                continue
            rows.append(row)
        return rows

    def by_seq(self, seq):
        return next((row for row in self.events if row.get("seq") == seq), None)


def event(kind="TRANSFER", **kwargs):
    row = {
        "type": kind, "ts": stamp(), "seq": 99, "account_id": "A1",
        "customer": {"id": "C1"}, "device_id": "D1", "card_id": "CARD-1",
        "amount": 250, "counterparty": {"account_id": "P1", "first_seen": None},
    }
    row.update(kwargs)
    return row


EXPECTED_KEYS = {
    "f.card_30m", "f.card_cnt_5m", "f.card_count_10m", "f.card_max_120m",
    "f.card_max_30m", "f.card_txn_15m", "f.agents_90m", "f.bills_20m",
    "f.cash_count_60m", "f.cash_max_45m", "f.cashouts_10m", "f.cp_senders_30m",
    "f.payers_60m", "f.senders_15m", "f.senders_to_cp_60m", "f.cust_amt_60m",
    "f.dev_big_60m", "f.dev_fail_30m", "f.dev_people_60m", "f.devices_60m",
    "f.failed_25m", "f.failed_logins_20m", "f.failed_logins_30m",
    "f.failed_logins_45m", "f.failed_logins_60m", "f.last_memo",
    "f.last_out_memo", "f.last_reset_method", "f.new_device",
    "f.mins_since_device_change", "f.mins_since_fail", "f.mins_since_login",
    "f.mins_since_out", "f.mins_since_reset", "f.mins_since_sim_swap",
    "f.out_cnt_60m", "f.out_count_10m", "f.out_count_15m", "f.out_count_20m",
    "f.out_count_25m", "f.out_count_30m", "f.out_new_sum_90m",
    "f.out_sum_30m_inc", "f.out_sum_15m", "f.out_sum_30m", "f.out_sum_60m",
    "f.out_sum_90m", "f.small_card_10m", "f.tr_max_60m",
}


def test_registry_matches_all_49_published_concrete_keys():
    validate_registry()
    assert len(FEATURES) == 49
    assert set(FEATURES) == EXPECTED_KEYS
    assert {k for k, v in FEATURES.items() if v.include_current} == CURRENT_INCLUSIVE_FEATURES


def test_exact_six_current_inclusive_features():
    assert CURRENT_INCLUSIVE_FEATURES == {
        "f.agents_90m", "f.card_max_120m", "f.cp_senders_30m",
        "f.out_sum_30m_inc", "f.senders_15m", "f.senders_to_cp_60m",
    }


@pytest.mark.parametrize("name", sorted(EXPECTED_KEYS))
def test_every_registered_feature_has_declared_empty_result(name):
    current = event("LOGIN", success=True, method="OTP", memo="current",
                    new_device_id="D2", agent_id="AG-1")
    assert compute_feature(name, current, FakeHistory()) == FEATURES[name].empty_result


def test_unknown_feature_and_missing_or_null_current_group_are_missing():
    history = FakeHistory()
    assert compute_feature("f.not_a_feature", event(), history) is None
    missing = event()
    missing.pop("account_id")
    assert compute_feature("f.out_count_10m", missing, history) is None
    assert compute_feature("f.out_count_10m", event(account_id=None), history) is None
    assert compute_feature("f.cash_count_60m", event(customer={"id": None}), history) is None


@pytest.mark.parametrize("feature,window", [
    ("f.card_30m", 30), ("f.card_cnt_5m", 5), ("f.card_count_10m", 10),
    ("f.card_txn_15m", 15), ("f.out_count_10m", 10), ("f.out_count_15m", 15),
    ("f.out_count_20m", 20), ("f.out_count_25m", 25), ("f.out_count_30m", 30),
    ("f.out_cnt_60m", 60), ("f.failed_25m", 25),
    ("f.failed_logins_20m", 20), ("f.failed_logins_30m", 30),
    ("f.failed_logins_45m", 45), ("f.failed_logins_60m", 60),
])
def test_time_window_left_boundary_inclusive_one_second_before_excluded(feature, window):
    spec = FEATURES[feature]
    key_value = "CARD-1" if spec.key == "card_id" else "C1" if spec.key == "customer.id" else "A1"
    rows = [
        event(next(iter(spec.event_types)), seq=1, ts=stamp(-window), card_id=key_value,
              customer={"id": key_value}, account_id=key_value, success=False),
        event(next(iter(spec.event_types)), seq=2, ts=stamp(-window, -1), card_id=key_value,
              customer={"id": key_value}, account_id=key_value, success=False),
    ]
    current = event("LOGIN", card_id=key_value, customer={"id": key_value}, account_id=key_value)
    assert compute_feature(feature, current, FakeHistory(rows)) == 1


def test_current_event_is_included_only_for_out_sum_inc():
    history = FakeHistory([event("TRANSFER", seq=1, amount=100)])
    current = event("TRANSFER", amount=250)
    assert compute_feature("f.out_sum_30m_inc", current, history) == 350
    assert compute_feature("f.out_sum_30m", current, history) == 100


def test_current_event_added_once_to_distinct_sender_counts():
    history = FakeHistory([
        event("TRANSFER", seq=1, account_id="S1", counterparty={"account_id": "P1"}),
        event("TRANSFER", seq=2, account_id="S1", counterparty={"account_id": "P1"}),
    ])
    current = event("TRANSFER", account_id="S2", counterparty={"account_id": "P1"})
    assert compute_feature("f.cp_senders_30m", current, history) == 2
    assert compute_feature("f.senders_15m", current, history) == 2
    assert compute_feature("f.senders_to_cp_60m", current, history) == 2
    assert compute_feature("f.payers_60m", current, history) == 1


def test_current_inclusive_event_does_not_count_when_type_does_not_qualify():
    assert compute_feature("f.out_sum_30m_inc", event("LOGIN"), FakeHistory()) == 0


def test_agents_and_card_max_include_current_only_as_defined():
    history = FakeHistory([event("MFS_CASHOUT", seq=1, agent_id="AG-1"),
                           event("CARD_TXN", seq=2, amount=700)])
    assert compute_feature("f.agents_90m", event("MFS_CASHOUT", agent_id="AG-2"), history) == 2
    assert compute_feature("f.card_max_120m", event("CARD_TXN", amount=900), history) == 900
    assert compute_feature("f.card_max_30m", event("CARD_TXN", amount=900), history) == 700


def test_distinct_json_values_keep_different_types_separate():
    assert strict_json_equal(True, 1) is False
    assert strict_json_equal(1, 1.0) is True
    assert distinct_values([1, 1.0, "1", True, 1, "1"]) == [1, "1", True]


def test_failed_login_requires_exact_boolean_false_and_login_success_true():
    history = FakeHistory([
        event("LOGIN", seq=1, success=False),
        event("LOGIN", seq=2, success=0),
        event("LOGIN", seq=3, success=None),
        event("LOGIN", seq=4, success=True),
    ])
    current = event("TRANSFER")
    assert compute_feature("f.failed_logins_60m", current, history) == 1
    assert compute_feature("f.mins_since_login", current, history) == 0


def test_latest_value_does_not_fall_back_when_latest_event_field_missing():
    history = FakeHistory([
        event("TRANSFER", seq=1, memo="older"),
        event("TRANSFER", seq=2),
    ])
    assert compute_feature("f.last_memo", event("LOGIN"), history) is None


def test_unbounded_latest_query_uses_sequence_order_without_timestamp_window():
    rows = [
        event("TRANSFER", seq=1, ts=stamp(5), memo="first"),
        event("TRANSFER", seq=2, ts=stamp(-5), memo="second"),
    ]
    history = FakeHistory(rows)
    assert compute_feature("f.last_memo", event("LOGIN"), history) == "second"
    assert history.calls[-1][3:] == (None, None)


def test_minutes_since_is_whole_minutes_rounded_down():
    rows = [event("LOGIN", seq=1, ts=stamp(-3, 25), success=True)]
    assert compute_feature("f.mins_since_login", event("TRANSFER"), FakeHistory(rows)) == 2


def test_minutes_since_uses_integer_microseconds_for_exact_floor():
    now = parse_timestamp(stamp())
    rows = [{"ts": stamp(-1, seconds=1)}]
    assert aggregate_events("minutes_since", rows, now=now) == 0
    rows = [{"ts": stamp(-1, seconds=-1)}]
    assert aggregate_events("minutes_since", rows, now=now) == 1


def test_sum_skips_missing_null_and_boolean_amounts():
    rows = [event("TRANSFER", seq=1, amount=100),
            event("TRANSFER", seq=2, amount=None),
            event("TRANSFER", seq=3, amount=True)]
    missing = event("TRANSFER", seq=4)
    missing.pop("amount")
    rows.append(missing)
    assert compute_feature("f.out_sum_30m", event("LOGIN"), FakeHistory(rows)) == 100


def test_grouping_separates_account_customer_device_card_and_payee():
    rows = [
        event("TRANSFER", seq=1, account_id="A2", counterparty={"account_id": "P1"}),
        event("TRANSFER", seq=2, account_id="A1", counterparty={"account_id": "P2"}),
        event("TRANSFER", seq=3, account_id="A1", counterparty={"account_id": "P1"}),
        event("LOGIN", seq=4, customer={"id": "C1"}, device_id="D1", success=False),
        event("LOGIN", seq=5, customer={"id": "C2"}, device_id="D2", success=False),
        event("CARD_TXN", seq=6, card_id="K1", account_id="A2", amount=50),
        event("CARD_TXN", seq=7, card_id="K2", account_id="A2", amount=50),
    ]
    h = FakeHistory(rows)
    assert compute_feature("f.out_count_30m", event("LOGIN", account_id="A1"), h) == 2
    assert compute_feature("f.payers_60m", event("TRANSFER", counterparty={"account_id": "P1"}), h) == 2
    assert compute_feature("f.dev_fail_30m", event("LOGIN", device_id="D1"), h) == 1
    assert compute_feature("f.small_card_10m", event("CARD_TXN", card_id="K1"), h) == 1


def test_cash_count_uses_customer_while_cashouts_and_cash_max_use_account():
    rows = [
        event("MFS_CASHOUT", seq=1, account_id="A1", customer={"id": "C1"}, amount=50),
        event("MFS_CASHOUT", seq=2, account_id="A2", customer={"id": "C1"}, amount=80),
        event("MFS_CASHOUT", seq=3, account_id="A1", customer={"id": "C2"}, amount=90),
    ]
    h = FakeHistory(rows)
    current = event("LOGIN", account_id="A1", customer={"id": "C1"})
    assert compute_feature("f.cash_count_60m", current, h) == 2
    assert compute_feature("f.cashouts_10m", current, h) == 2
    assert compute_feature("f.cash_max_45m", current, h) == 90


def test_device_threshold_and_small_card_threshold_are_inclusive():
    rows = [
        event("CARD_TXN", seq=1, card_id="K1", amount=100),
        event("CARD_TXN", seq=2, card_id="K1", amount=101),
        event("TRANSFER", seq=3, device_id="D1", amount=10000),
        event("MFS_CASHOUT", seq=4, device_id="D1", amount=9999),
    ]
    h = FakeHistory(rows)
    assert compute_feature("f.small_card_10m", event("CARD_TXN", card_id="K1"), h) == 1
    assert compute_feature("f.dev_big_60m", event("LOGIN", device_id="D1"), h) == 1


def test_out_new_sum_includes_missing_or_null_first_seen():
    rows = [
        event("TRANSFER", seq=1, amount=100, counterparty={"first_seen": None}),
        event("TRANSFER", seq=2, amount=200, counterparty={"first_seen": "2026-01-01"}),
        event("TRANSFER", seq=3, amount=300, counterparty={}),
    ]
    assert compute_feature("f.out_new_sum_90m", event("LOGIN"), FakeHistory(rows)) == 400


def test_out_new_sum_includes_missing_counterparty_object():
    row = event("TRANSFER", seq=1, amount=125)
    row.pop("counterparty")
    assert compute_feature("f.out_new_sum_90m", event("LOGIN"), FakeHistory([row])) == 125


def test_history_and_event_are_not_mutated():
    rows = [event("TRANSFER", seq=1)]
    current = event("TRANSFER")
    before_rows, before_current = deepcopy(rows), deepcopy(current)
    compute_feature("f.out_sum_30m_inc", current, FakeHistory(rows))
    assert rows == before_rows
    assert current == before_current


def test_dotted_path_and_timestamp_helpers():
    assert dotted_get({"a": {}}, "a.b") is MISSING
    assert dotted_get({"a": {"b": None}}, "a.b") is None
    assert parse_timestamp("2026-12-10T12:00:00+06:00").utcoffset() == timedelta(hours=6)


def test_compute_features_batch_and_unknown_name():
    h = FakeHistory([event("TRANSFER", seq=1, amount=40)])
    result = compute_features({"f.out_count_10m", "f.out_sum_30m", "f.unknown"}, event("LOGIN"), h)
    assert result == {"f.out_count_10m": 1, "f.out_sum_30m": 40, "f.unknown": None}


def test_official_night_0_p03_expected_feature_values():
    history = FakeHistory([
        event("LOGIN", seq=2, ts="2026-12-10T22:40:00+06:00", success=False,
              customer={"id": "C-113"}, device_id="D-ff02"),
        event("LOGIN", seq=3, ts="2026-12-10T23:03:00+06:00", success=False,
              customer={"id": "C-113"}, device_id="D-ff02"),
        event("SIM_SWAP", seq=4, ts="2026-12-10T23:05:00+06:00",
              customer={"id": "C-113"}),
    ])
    current = event("TRANSFER", seq=6, ts="2026-12-10T23:20:00+06:00",
                    account_id="A-113", customer={"id": "C-113"}, device_id="D-ff02",
                    counterparty={"account_id": "X-771", "first_seen": None}, amount=15000)
    assert compute_feature("f.mins_since_sim_swap", current, history) == 15
    assert compute_feature("f.out_count_10m", current, history) == 0
    assert compute_feature("f.failed_logins_45m", current, history) == 2


def test_history_reader_protocol_query_uses_the_frozen_contract():
    h = FakeHistory()
    compute_feature("f.out_count_10m", event("LOGIN"), h)
    key, value, types, since, until = h.calls[-1]
    assert (key, value, types) == ("account_id", "A1", {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})
    assert since == parse_timestamp(stamp()) - timedelta(minutes=10)
    assert until == parse_timestamp(stamp())


def test_aggregations_return_expected_empty_values():
    assert aggregate_events("count", []) is None
    assert aggregate_events("sum", [{"amount": None}]) == 0
    assert aggregate_events("max", []) is None
    assert aggregate_events("distinct", [{"v": None}], value_path="v") == 0
    assert aggregate_events("latest", [{"v": None}], value_path="v") is None
    assert aggregate_events("minutes_since", []) is None


def test_unsupported_aggregate_fails_loudly():
    with pytest.raises(ValueError):
        aggregate_events("not-supported", [{"amount": 1}])


def test_invalid_timestamp_is_rejected():
    with pytest.raises(ValueError):
        parse_timestamp("not-a-timestamp")


# Independent transcription of the official Rule Language §2 feature table
# (Night_Watch_Rule_Language.pdf, printed pages 11–15).
OFFICIAL_FEATURE_CONTRACTS = {
    # key: (event types, grouping path, window minutes, aggregate, value path, include current)
    "f.agents_90m": ({"MFS_CASHOUT"}, "account_id", 90, "distinct", "agent_id", True),
    "f.bills_20m": ({"BILL_PAY"}, "account_id", 20, "count", None, False),
    "f.card_30m": ({"CARD_TXN"}, "card_id", 30, "count", None, False),
    "f.card_cnt_5m": ({"CARD_TXN"}, "card_id", 5, "count", None, False),
    "f.card_count_10m": ({"CARD_TXN"}, "card_id", 10, "count", None, False),
    "f.card_max_120m": ({"CARD_TXN"}, "card_id", 120, "max", "amount", True),
    "f.card_max_30m": ({"CARD_TXN"}, "card_id", 30, "max", "amount", False),
    "f.card_txn_15m": ({"CARD_TXN"}, "card_id", 15, "count", None, False),
    "f.cash_count_60m": ({"MFS_CASHOUT"}, "customer.id", 60, "count", None, False),
    "f.cash_max_45m": ({"MFS_CASHOUT"}, "account_id", 45, "max", "amount", False),
    "f.cashouts_10m": ({"MFS_CASHOUT"}, "account_id", 10, "count", None, False),
    "f.cp_senders_30m": ({"TRANSFER"}, "counterparty.account_id", 30, "distinct", "account_id", True),
    "f.cust_amt_60m": ({"TRANSFER", "LOGIN"}, "customer.id", 60, "sum", "amount", False),
    "f.dev_big_60m": ({"TRANSFER", "MFS_CASHOUT"}, "device_id", 60, "count", None, False),
    "f.dev_fail_30m": ({"LOGIN"}, "device_id", 30, "count", None, False),
    "f.dev_people_60m": ({"LOGIN", "TRANSFER"}, "device_id", 60, "distinct", "customer.id", False),
    "f.devices_60m": ({"LOGIN"}, "customer.id", 60, "distinct", "device_id", False),
    "f.failed_25m": ({"LOGIN"}, "customer.id", 25, "count", None, False),
    "f.failed_logins_20m": ({"LOGIN"}, "customer.id", 20, "count", None, False),
    "f.failed_logins_30m": ({"LOGIN"}, "customer.id", 30, "count", None, False),
    "f.failed_logins_45m": ({"LOGIN"}, "customer.id", 45, "count", None, False),
    "f.failed_logins_60m": ({"LOGIN"}, "customer.id", 60, "count", None, False),
    "f.last_memo": ({"TRANSFER"}, "account_id", None, "latest", "memo", False),
    "f.last_out_memo": ({"TRANSFER", "MFS_CASHOUT"}, "account_id", None, "latest", "memo", False),
    "f.last_reset_method": ({"PASSWORD_RESET"}, "customer.id", None, "latest", "method", False),
    "f.mins_since_device_change": ({"DEVICE_CHANGE"}, "customer.id", None, "minutes_since", None, False),
    "f.mins_since_fail": ({"LOGIN"}, "customer.id", None, "minutes_since", None, False),
    "f.mins_since_login": ({"LOGIN"}, "customer.id", None, "minutes_since", None, False),
    "f.mins_since_out": ({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}, "account_id", None, "minutes_since", None, False),
    "f.mins_since_reset": ({"PASSWORD_RESET"}, "customer.id", None, "minutes_since", None, False),
    "f.mins_since_sim_swap": ({"SIM_SWAP"}, "customer.id", None, "minutes_since", None, False),
    "f.new_device": ({"DEVICE_CHANGE"}, "customer.id", None, "latest", "new_device_id", False),
    "f.out_cnt_60m": ({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}, "account_id", 60, "count", None, False),
    "f.out_count_10m": ({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}, "account_id", 10, "count", None, False),
    "f.out_count_15m": ({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}, "account_id", 15, "count", None, False),
    "f.out_count_20m": ({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}, "account_id", 20, "count", None, False),
    "f.out_count_25m": ({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}, "account_id", 25, "count", None, False),
    "f.out_count_30m": ({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}, "account_id", 30, "count", None, False),
    "f.out_new_sum_90m": ({"TRANSFER"}, "account_id", 90, "sum", "amount", False),
    "f.out_sum_30m_inc": ({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}, "account_id", 30, "sum", "amount", True),
    "f.out_sum_15m": ({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}, "account_id", 15, "sum", "amount", False),
    "f.out_sum_30m": ({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}, "account_id", 30, "sum", "amount", False),
    "f.out_sum_60m": ({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}, "account_id", 60, "sum", "amount", False),
    "f.out_sum_90m": ({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}, "account_id", 90, "sum", "amount", False),
    "f.payers_60m": ({"TRANSFER"}, "counterparty.account_id", 60, "distinct", "account_id", False),
    "f.senders_15m": ({"TRANSFER"}, "counterparty.account_id", 15, "distinct", "account_id", True),
    "f.senders_to_cp_60m": ({"TRANSFER"}, "counterparty.account_id", 60, "distinct", "account_id", True),
    "f.small_card_10m": ({"CARD_TXN"}, "card_id", 10, "count", None, False),
    "f.tr_max_60m": ({"TRANSFER"}, "account_id", 60, "max", "amount", False),
}


def test_registry_matches_independent_official_feature_contract_table():
    assert set(FEATURES) == set(OFFICIAL_FEATURE_CONTRACTS)
    for name, expected in OFFICIAL_FEATURE_CONTRACTS.items():
        spec = FEATURES[name]
        actual = (
            set(spec.event_types), spec.key, spec.window_minutes, spec.aggregate,
            spec.value_path, spec.include_current,
        )
        assert actual == expected, f"Official contract mismatch for {name}: {actual!r}"


def test_every_feature_executes_one_matching_historical_event():
    """Exercise all 49 registry entries, not only the common feature families."""
    for name, spec in FEATURES.items():
        kind = sorted(spec.event_types)[0]
        row = event(kind, seq=1, ts=stamp(-4), amount=17, agent_id="AG-1",
                    memo="historical memo", method="SMS_OTP", new_device_id="D-NEW",
                    success=False, counterparty={"account_id": "P1", "first_seen": None})
        if name == "f.dev_big_60m":
            row["amount"] = 10000
        if name == "f.small_card_10m":
            row["amount"] = 100
        if name == "f.mins_since_login":
            row["success"] = True
        current = event("SESSION_END", ts=stamp(), amount=999)
        actual = compute_feature(name, current, FakeHistory([row]))
        if spec.aggregate == "count":
            expected = 1
        elif spec.aggregate == "sum":
            expected = row["amount"]
        elif spec.aggregate == "max":
            expected = row["amount"]
        elif spec.aggregate == "distinct":
            expected = 1
        elif spec.aggregate == "latest":
            expected = row.get(spec.value_path)
        elif spec.aggregate == "minutes_since":
            expected = 4
        else:
            raise AssertionError(f"Unsupported aggregate: {spec.aggregate}")
        assert actual == expected, f"Historical computation failed for {name}: {actual!r} != {expected!r}"


def test_every_feature_uses_the_official_grouping_value_from_current_event():
    for name, spec in FEATURES.items():
        current = event("SESSION_END")
        current_group = dotted_get(current, spec.key)
        wrong_group_row = event(sorted(spec.event_types)[0], seq=1, ts=stamp(-1))
        if "." in spec.key:
            parent, child = spec.key.split(".", 1)
            wrong_group_row[parent] = dict(wrong_group_row.get(parent, {}), **{child: "OTHER-GROUP"})
        else:
            wrong_group_row[spec.key] = "OTHER-GROUP"
        assert current_group is not MISSING
        result = compute_feature(name, current, FakeHistory([wrong_group_row]))
        assert result == spec.empty_result, f"Wrong-group event leaked into {name}"


def test_every_bounded_feature_includes_left_edge_and_excludes_one_second_before():
    for name, spec in FEATURES.items():
        if spec.window_minutes is None:
            continue
        current = event("SESSION_END", ts=stamp())
        current_group = dotted_get(current, spec.key)
        at_edge = event(sorted(spec.event_types)[0], seq=1,
                        ts=stamp(-spec.window_minutes), amount=250,
                        success=False, agent_id="AG-EDGE",
                        counterparty={"account_id": "P1", "first_seen": None})
        outside = event(sorted(spec.event_types)[0], seq=2,
                        ts=stamp(-spec.window_minutes, -1), amount=900,
                        success=False, agent_id="AG-OUTSIDE",
                        counterparty={"account_id": "P1", "first_seen": None})
        if spec.key == "customer.id":
            at_edge["customer"]["id"] = current_group
            outside["customer"]["id"] = current_group
        elif spec.key == "counterparty.account_id":
            at_edge["counterparty"]["account_id"] = current_group
            outside["counterparty"]["account_id"] = current_group
        else:
            at_edge[spec.key] = current_group
            outside[spec.key] = current_group
        if name == "f.dev_big_60m":
            at_edge["amount"] = outside["amount"] = 10000
        if name == "f.small_card_10m":
            at_edge["amount"] = outside["amount"] = 100
        result = compute_feature(name, current, FakeHistory([at_edge, outside]))
        if spec.aggregate == "count":
            expected = 1
        elif spec.aggregate in {"sum", "max"}:
            expected = at_edge["amount"]
        elif spec.aggregate == "distinct":
            expected = 1
        else:
            raise AssertionError(f"Unexpected bounded aggregate for {name}: {spec.aggregate}")
        assert result == expected, f"Boundary mismatch for {name}: {result!r} != {expected!r}"


def test_every_feature_returns_missing_when_its_current_group_key_is_missing():
    for name, spec in FEATURES.items():
        current = event("SESSION_END")
        if "." in spec.key:
            parent, child = spec.key.split(".", 1)
            current[parent].pop(child, None)
        else:
            current.pop(spec.key, None)
        assert compute_feature(name, current, FakeHistory()) is None, name


def test_special_predicates_match_official_thresholds_and_exact_booleans():
    # >= 10,000 is inclusive; a boolean is not a numeric amount.
    device_rows = [
        event("TRANSFER", seq=1, device_id="D1", amount=9999),
        event("TRANSFER", seq=2, device_id="D1", amount=10000),
        event("MFS_CASHOUT", seq=3, device_id="D1", amount=10001),
        event("TRANSFER", seq=4, device_id="D1", amount=True),
    ]
    assert compute_feature("f.dev_big_60m", event("LOGIN", device_id="D1"), FakeHistory(device_rows)) == 2

    login_rows = [
        event("LOGIN", seq=1, device_id="D1", customer={"id": "C1"}, success=False),
        event("LOGIN", seq=2, device_id="D1", customer={"id": "C1"}, success=0),
        event("LOGIN", seq=3, device_id="D1", customer={"id": "C1"}, success=None),
        event("LOGIN", seq=4, device_id="D1", customer={"id": "C1"}, success=True),
    ]
    h = FakeHistory(login_rows)
    assert compute_feature("f.dev_fail_30m", event("LOGIN", device_id="D1"), h) == 1
    assert compute_feature("f.failed_logins_60m", event("TRANSFER"), h) == 1
    assert compute_feature("f.mins_since_fail", event("TRANSFER"), h) == 0
    assert compute_feature("f.mins_since_login", event("TRANSFER"), h) == 0

    card_rows = [
        event("CARD_TXN", seq=1, card_id="CARD-1", amount=100),
        event("CARD_TXN", seq=2, card_id="CARD-1", amount=101),
        event("CARD_TXN", seq=3, card_id="CARD-1", amount=True),
    ]
    assert compute_feature("f.small_card_10m", event("LOGIN", card_id="CARD-1"), FakeHistory(card_rows)) == 1


def test_out_new_sum_skips_non_new_payees_and_missing_or_boolean_amounts():
    rows = [
        event("TRANSFER", seq=1, amount=100, counterparty={"account_id": "P1", "first_seen": None}),
        event("TRANSFER", seq=2, amount=200, counterparty={"account_id": "P2", "first_seen": "2026-01-01"}),
        event("TRANSFER", seq=3, amount=300, counterparty={"account_id": "P3"}),
        event("TRANSFER", seq=4, amount=True, counterparty={"account_id": "P4", "first_seen": None}),
    ]
    no_amount = event("TRANSFER", seq=5, counterparty={"account_id": "P5", "first_seen": None})
    no_amount.pop("amount")
    rows.append(no_amount)
    assert compute_feature("f.out_new_sum_90m", event("LOGIN"), FakeHistory(rows)) == 400


def test_all_accepted_historical_decisions_count_regardless_of_verdict():
    rows = [
        event("TRANSFER", seq=1, amount=10, decision="APPROVE"),
        event("TRANSFER", seq=2, amount=20, decision="HOLD"),
        event("TRANSFER", seq=3, amount=30, decision="DECLINE"),
    ]
    # HistoryReader exposes accepted history, regardless of the earlier decision.
    assert compute_feature("f.out_sum_30m", event("LOGIN"), FakeHistory(rows)) == 60
    assert compute_feature("f.out_count_30m", event("LOGIN"), FakeHistory(rows)) == 3


def test_every_bounded_feature_includes_current_timestamp_edge_and_excludes_future_rows():
    for name, spec in FEATURES.items():
        if spec.window_minutes is None:
            continue
        current = event("SESSION_END", ts=stamp())
        group_value = dotted_get(current, spec.key)
        at_right_edge = event(sorted(spec.event_types)[0], seq=1, ts=stamp(),
                              amount=13, success=False, agent_id="RIGHT",
                              counterparty={"account_id": "P1", "first_seen": None})
        after_right_edge = event(sorted(spec.event_types)[0], seq=2, ts=stamp(seconds=1),
                                 amount=97, success=False, agent_id="FUTURE",
                                 counterparty={"account_id": "P1", "first_seen": None})
        if spec.key == "customer.id":
            at_right_edge["customer"]["id"] = after_right_edge["customer"]["id"] = group_value
        elif spec.key == "counterparty.account_id":
            at_right_edge["counterparty"]["account_id"] = group_value
            after_right_edge["counterparty"]["account_id"] = group_value
        else:
            at_right_edge[spec.key] = after_right_edge[spec.key] = group_value
        if name == "f.dev_big_60m":
            at_right_edge["amount"] = after_right_edge["amount"] = 10000
        if name == "f.small_card_10m":
            at_right_edge["amount"] = after_right_edge["amount"] = 100
        result = compute_feature(name, current, FakeHistory([at_right_edge, after_right_edge]))
        expected = 13 if spec.aggregate in {"sum", "max"} else 1
        assert result == expected, f"Right-edge/future filtering mismatch for {name}: {result!r}"


# Integration tests against Person 1's concrete HistoryStore.
def _set_group(row, key, value):
    if "." in key:
        parent, child = key.split(".", 1)
        row.setdefault(parent, {})[child] = value
    else:
        row[key] = value


def test_all_49_features_run_against_actual_history_store():
    assert len(FEATURES) == 49
    for name, spec in FEATURES.items():
        store = HistoryStore()
        kind = sorted(spec.event_types)[0]
        row = event(kind, seq=1, ts=stamp(-4), amount=17, agent_id="AG-1",
                    memo="history", method="SMS_OTP", new_device_id="D-NEW",
                    success=False)
        _set_group(row, spec.key, dotted_get(event("SESSION_END"), spec.key))
        if name == "f.dev_big_60m":
            row["amount"] = 10000
        if name == "f.small_card_10m":
            row["amount"] = 100
        if name == "f.mins_since_login":
            row["success"] = True
        store.append(row)
        current = event("SESSION_END", ts=stamp())
        actual = compute_feature(name, current, store)
        if spec.aggregate == "count":
            expected = 1
        elif spec.aggregate == "sum":
            expected = row["amount"]
        elif spec.aggregate == "max":
            expected = row["amount"]
        elif spec.aggregate == "distinct":
            expected = 1
        elif spec.aggregate == "latest":
            expected = row.get(spec.value_path)
        elif spec.aggregate == "minutes_since":
            expected = 4
        else:
            raise AssertionError(f"Unexpected aggregate for {name}")
        assert actual == expected, f"{name}: expected {expected!r}, got {actual!r}"


def test_actual_history_store_includes_approved_held_and_declined_events():
    store = HistoryStore()
    for seq, decision, amount in (
        (1, "APPROVE", 100), (2, "HOLD", 200), (3, "DECLINE", 300)
    ):
        store.append(event("TRANSFER", seq=seq, ts=stamp(-3 + seq),
                           decision=decision, amount=amount))
    current = event("LOGIN", ts=stamp())
    assert compute_feature("f.out_count_30m", current, store) == 3
    assert compute_feature("f.out_sum_30m", current, store) == 600


def test_actual_history_store_keeps_pre_rules_update_history_visible():
    store = HistoryStore()
    store.append(event("TRANSFER", seq=1, ts=stamp(-5), amount=425))
    store.append({"type": "RULES_UPDATE", "seq": 2, "ts": stamp(-2),
                  "rules": {"version": "v2", "rules": []}})
    current = event("LOGIN", seq=3, ts=stamp())
    assert compute_feature("f.out_sum_30m", current, store) == 425
    assert store.by_seq(2)["type"] == "RULES_UPDATE"
    assert [row["type"] for row in store.query(
        key="account_id", value="A1", types={"TRANSFER"}
    )] == ["TRANSFER"]


def test_all_six_current_inclusive_features_count_current_exactly_once():
    expected = {
        "f.agents_90m": 2,
        "f.card_max_120m": 250,
        "f.cp_senders_30m": 2,
        "f.out_sum_30m_inc": 350,
        "f.senders_15m": 2,
        "f.senders_to_cp_60m": 2,
    }
    assert set(expected) == set(CURRENT_INCLUSIVE_FEATURES)
    for name, expected_value in expected.items():
        spec = FEATURES[name]
        kind = sorted(spec.event_types)[0]
        store = HistoryStore()
        previous = event(kind, seq=1, ts=stamp(-2), amount=100,
                         agent_id="AG-OLD", account_id="A2")
        current = event(kind, seq=2, ts=stamp(), amount=250,
                        agent_id="AG-NEW", account_id="A1")
        _set_group(previous, spec.key, dotted_get(current, spec.key))
        if name in {"f.cp_senders_30m", "f.senders_15m", "f.senders_to_cp_60m"}:
            previous["account_id"] = "A2"
            current["account_id"] = "A1"
        store.append(previous)
        assert compute_feature(name, current, store) == expected_value, name
        assert [row["seq"] for row in store.query(
            key=spec.key, value=dotted_get(current, spec.key),
            types=set(spec.event_types)
        )] == [1], "HistoryStore must expose earlier rows only; current is added once by Person 3"


def test_distinct_aggregation_scales_to_large_history():
    import time
    values = [f"sender-{i}" for i in range(20000)]
    values.extend(values[:2000])
    started = time.perf_counter()
    result = distinct_values(values)
    elapsed = time.perf_counter() - started
    assert len(result) == 20000
    assert result[:3] == ["sender-0", "sender-1", "sender-2"]
    assert elapsed < 2.0, f"distinct aggregation unexpectedly slow: {elapsed:.3f}s"


def test_distinct_optimization_preserves_json_numeric_and_boolean_equality():
    assert distinct_values([1, 1.0, True, False, 0, 0.0, None, MISSING]) == [1, True, False, 0]
    assert distinct_values([{"a": 1, "b": [2]}, {"b": [2.0], "a": 1.0}]) == [
        {"a": 1, "b": [2]}
    ]


def test_sum_preserves_exact_large_integer_arithmetic():
    huge = 2**60 + 1
    store = HistoryStore()
    store.append(event("TRANSFER", seq=1, ts=stamp(-1), amount=huge))
    store.append(event("TRANSFER", seq=2, ts=stamp(-1), amount=2))
    assert compute_feature("f.out_sum_30m", event("LOGIN"), store) == huge + 2
    assert isinstance(compute_feature("f.out_sum_30m", event("LOGIN"), store), int)


def test_all_bounded_features_use_real_history_store_inclusive_time_bounds():
    for name, spec in FEATURES.items():
        if spec.window_minutes is None:
            continue
        current = event("SESSION_END", ts=stamp())
        group_value = dotted_get(current, spec.key)
        store = HistoryStore()

        outside = event(sorted(spec.event_types)[0], seq=1,
                        ts=stamp(-spec.window_minutes, -1), amount=900,
                        agent_id="OUTSIDE", success=False,
                        counterparty={"account_id": "P1", "first_seen": None})
        at_left_edge = event(sorted(spec.event_types)[0], seq=2,
                             ts=stamp(-spec.window_minutes), amount=250,
                             agent_id="EDGE", success=False,
                             counterparty={"account_id": "P1", "first_seen": None})
        _set_group(outside, spec.key, group_value)
        _set_group(at_left_edge, spec.key, group_value)

        if name == "f.dev_big_60m":
            outside["amount"] = at_left_edge["amount"] = 10000
        if name == "f.small_card_10m":
            outside["amount"] = at_left_edge["amount"] = 100

        store.append(outside)
        store.append(at_left_edge)
        actual = compute_feature(name, current, store)

        if spec.aggregate == "count":
            expected = 1
        elif spec.aggregate in {"sum", "max"}:
            expected = at_left_edge["amount"]
        elif spec.aggregate == "distinct":
            expected = 1
        else:
            raise AssertionError(f"Unexpected bounded aggregate: {name} / {spec.aggregate}")
        assert actual == expected, f"HistoryStore boundary mismatch for {name}: {actual!r}"


def test_null_current_group_key_is_missing_for_every_feature():
    for name, spec in FEATURES.items():
        current = event("SESSION_END")
        _set_group(current, spec.key, None)
        assert compute_feature(name, current, HistoryStore()) is None, name


def test_current_event_policy_is_correct_for_all_49_features():
    for name, spec in FEATURES.items():
        current = event(sorted(spec.event_types)[0], amount=250,
                        agent_id="AG-CURRENT", success=False,
                        counterparty={"account_id": "P1", "first_seen": None})
        result = compute_feature(name, current, HistoryStore())
        if not spec.include_current:
            assert result == spec.empty_result, name
        elif spec.aggregate == "distinct":
            assert result == 1, name
        elif spec.aggregate in {"sum", "max"}:
            assert result == 250, name
        else:
            raise AssertionError(f"Unexpected inclusive aggregate for {name}")
