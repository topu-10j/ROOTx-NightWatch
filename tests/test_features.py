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
    """Small HistoryReader test double; deliberately never returns current event."""
    def __init__(self, events=()):
        self.events = list(events)
        self.calls = []

    def query(self, *, key, value, types, since=None, until=None):
        self.calls.append((key, value, set(types), since, until))
        result = []
        for row in sorted(self.events, key=lambda item: item.get("seq", 0)):
            if row.get("type") not in types:
                continue
            actual = dotted_get(row, key)
            from app.aggregations import strict_json_equal
            if actual is MISSING or not strict_json_equal(actual, value):
                continue
            ts = parse_timestamp(row["ts"])
            if since is not None and ts < since:
                continue
            if until is not None and ts > until:
                continue
            result.append(row)
        return result

    def by_seq(self, seq):
        return next((row for row in self.events if row.get("seq") == seq), None)


def event(kind="TRANSFER", **kwargs):
    result = {"type": kind, "ts": stamp(), "seq": 99, "account_id": "A1",
              "customer": {"id": "C1"}, "device_id": "D1", "amount": 250,
              "counterparty": {"account_id": "P1", "first_seen": None}}
    result.update(kwargs)
    return result


def test_registry_has_exact_49_features_and_current_set():
    validate_registry()
    assert len(FEATURES) == 49
    assert {name for name, spec in FEATURES.items() if spec.include_current} == set(CURRENT_INCLUSIVE_FEATURES)
    assert len(FEATURES) == len(set(FEATURES))


def test_unknown_feature_and_missing_group_return_none():
    history = FakeHistory()
    assert compute_feature("f.not_real", event(), history) is None
    missing = event()
    missing.pop("account_id")
    assert compute_feature("f.out_count_10m", missing, history) is None
    assert compute_feature("f.out_count_10m", event(account_id=None), history) is None


def test_count_window_includes_left_boundary_and_excludes_one_second_before():
    rows = [event("TRANSFER", seq=1, ts=stamp(-10)),
            event("TRANSFER", seq=2, ts=stamp(-10, seconds=-1)),
            event("TRANSFER", seq=3, ts=stamp(-5))]
    assert compute_feature("f.out_count_10m", event("LOGIN"), FakeHistory(rows)) == 2


def test_current_event_is_added_only_for_inclusive_feature():
    history = FakeHistory([event("TRANSFER", seq=1, amount=100)])
    current = event("TRANSFER")
    assert compute_feature("f.out_sum_30m_inc", current, history) == 350
    assert compute_feature("f.out_sum_30m", current, history) == 100


def test_inclusive_distinct_sender_adds_current_once():
    current = event("TRANSFER", account_id="S2", counterparty={"account_id": "P1"})
    history = FakeHistory([event("TRANSFER", seq=1, account_id="S1", counterparty={"account_id": "P1"}),
                           event("TRANSFER", seq=2, account_id="S1", counterparty={"account_id": "P1"})])
    assert compute_feature("f.senders_15m", current, history) == 2


def test_distinct_preserves_json_type_identity():
    assert strict_json_equal(True, 1) is False
    assert strict_json_equal(1, 1.0) is True
    assert distinct_values([1, 1.0, "1", True, 1, "1"]) == [1, "1", True]


def test_failed_login_requires_exact_boolean_false():
    history = FakeHistory([event("LOGIN", seq=1, success=False),
                           event("LOGIN", seq=2, success=0),
                           event("LOGIN", seq=3, success=None)])
    assert compute_feature("f.failed_logins_30m", event("TRANSFER"), history) == 1


def test_latest_value_does_not_fall_back_when_latest_is_missing():
    history = FakeHistory([event("TRANSFER", seq=1, memo="older memo"), event("TRANSFER", seq=2)])
    assert compute_feature("f.last_memo", event("LOGIN"), history) is None


def test_latest_event_uses_sequence_order_not_received_at():
    history = FakeHistory([event("TRANSFER", seq=1, memo="first", received_at=stamp(5)),
                           event("TRANSFER", seq=2, memo="second", received_at=stamp(-5))])
    assert compute_feature("f.last_memo", event("LOGIN"), history) == "second"


def test_minutes_since_floors_to_whole_minutes():
    history = FakeHistory([event("LOGIN", seq=1, ts=stamp(-3, seconds=25), success=True)])
    assert compute_feature("f.mins_since_login", event("TRANSFER"), history) == 2


def test_sums_skip_missing_null_and_boolean_amounts():
    missing_amount = event("TRANSFER", seq=4)
    missing_amount.pop("amount")
    history = FakeHistory([event("TRANSFER", seq=1, amount=100), event("TRANSFER", seq=2, amount=None),
                           event("TRANSFER", seq=3, amount=True), missing_amount])
    assert compute_feature("f.out_sum_30m", event("LOGIN"), history) == 100


def test_maximum_empty_is_none_and_count_empty_is_zero():
    history = FakeHistory()
    assert compute_feature("f.tr_max_60m", event("LOGIN"), history) is None
    assert compute_feature("f.out_count_10m", event("LOGIN"), history) == 0


def test_grouping_prevents_cross_account_and_cross_payee_leakage():
    history = FakeHistory([event("TRANSFER", seq=1, account_id="A2", counterparty={"account_id": "P1"}),
                           event("TRANSFER", seq=2, account_id="A1", counterparty={"account_id": "P2"}),
                           event("TRANSFER", seq=3, account_id="A1", counterparty={"account_id": "P1"})])
    assert compute_feature("f.out_count_30m", event("LOGIN", account_id="A1"), history) == 2
    assert compute_feature("f.payers_60m", event("TRANSFER", counterparty={"account_id": "P1"}), history) == 2


def test_device_and_card_groups_are_separate():
    history = FakeHistory([event("LOGIN", seq=1, device_id="D1", success=False),
                           event("LOGIN", seq=2, device_id="D2", success=False),
                           event("CARD_TXN", seq=3, card_id="CARD-1", amount=50),
                           event("CARD_TXN", seq=4, card_id="CARD-2", amount=50)])
    assert compute_feature("f.dev_fail_30m", event("LOGIN", device_id="D1"), history) == 1
    assert compute_feature("f.small_card_10m", event("CARD_TXN", card_id="CARD-1"), history) == 1


def test_small_card_and_large_device_thresholds():
    history = FakeHistory([event("CARD_TXN", seq=1, card_id="CARD-1", amount=100),
                           event("CARD_TXN", seq=2, card_id="CARD-1", amount=101),
                           event("TRANSFER", seq=3, device_id="D1", amount=10000),
                           event("TRANSFER", seq=4, device_id="D1", amount=9999)])
    assert compute_feature("f.small_card_10m", event("CARD_TXN", card_id="CARD-1"), history) == 1
    assert compute_feature("f.dev_big_60m", event("LOGIN", device_id="D1"), history) == 1


def test_out_new_sum_includes_missing_or_null_first_seen_only():
    history = FakeHistory([event("TRANSFER", seq=1, amount=100, counterparty={"first_seen": None}),
                           event("TRANSFER", seq=2, amount=200, counterparty={"first_seen": "2026-01-01"}),
                           event("TRANSFER", seq=3, amount=300, counterparty={})])
    assert compute_feature("f.out_new_sum_90m", event("LOGIN"), history) == 400


def test_cash_count_groups_by_customer_not_account():
    history = FakeHistory([event("MFS_CASHOUT", seq=1, account_id="A1", customer={"id": "C1"}),
                           event("MFS_CASHOUT", seq=2, account_id="A2", customer={"id": "C1"}),
                           event("MFS_CASHOUT", seq=3, account_id="A1", customer={"id": "C2"})])
    assert compute_feature("f.cash_count_60m", event("LOGIN", customer={"id": "C1"}), history) == 2


def test_compute_features_returns_requested_names():
    history = FakeHistory([event("TRANSFER", seq=1, amount=40)])
    result = compute_features({"f.out_count_10m", "f.out_sum_30m", "f.unknown"}, event("LOGIN"), history)
    assert result == {"f.out_count_10m": 1, "f.out_sum_30m": 40, "f.unknown": None}


def test_history_and_event_are_not_mutated():
    rows = [event("TRANSFER", seq=1)]
    current = event("TRANSFER")
    before_rows, before_current = deepcopy(rows), deepcopy(current)
    compute_feature("f.out_sum_30m_inc", current, FakeHistory(rows))
    assert rows == before_rows
    assert current == before_current


def test_dotted_get_missing_and_timestamp_parse():
    assert dotted_get({"a": {}}, "a.b") is MISSING
    assert dotted_get({"a": {"b": None}}, "a.b") is None
    assert parse_timestamp("2026-12-10T12:00:00+06:00").utcoffset() == timedelta(hours=6)


def test_all_registered_features_can_be_invoked_without_crashing():
    history = FakeHistory()
    for name in FEATURES:
        compute_feature(name, event("TRANSFER"), history)


def test_agents_feature_counts_distinct_agents_including_current():
    history = FakeHistory([event("MFS_CASHOUT", seq=1, agent_id="AG-1"),
                           event("MFS_CASHOUT", seq=2, agent_id="AG-1")])
    assert compute_feature("f.agents_90m", event("MFS_CASHOUT", agent_id="AG-2"), history) == 2


def test_card_max_120m_includes_current_but_30m_does_not():
    history = FakeHistory([event("CARD_TXN", seq=1, card_id="CARD-1", amount=700)])
    current = event("CARD_TXN", card_id="CARD-1", amount=900)
    assert compute_feature("f.card_max_120m", current, history) == 900
    assert compute_feature("f.card_max_30m", current, history) == 700


def test_cp_senders_and_senders_to_cp_include_current_but_payers_does_not():
    history = FakeHistory([event("TRANSFER", seq=1, account_id="S1", counterparty={"account_id": "PAYEE"})])
    current = event("TRANSFER", account_id="S2", counterparty={"account_id": "PAYEE"})
    assert compute_feature("f.cp_senders_30m", current, history) == 2
    assert compute_feature("f.senders_to_cp_60m", current, history) == 2
    assert compute_feature("f.payers_60m", current, history) == 1


def test_current_inclusive_feature_does_not_include_nonmatching_current_event():
    assert compute_feature("f.out_sum_30m_inc", event("LOGIN"), FakeHistory()) == 0


def test_numeric_json_group_keys_compare_by_json_number_type():
    history = FakeHistory([event("TRANSFER", seq=1, account_id=7)])
    assert compute_feature("f.out_count_30m", event("LOGIN", account_id=7.0), history) == 1
