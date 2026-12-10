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
