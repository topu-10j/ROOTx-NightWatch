"""Declarative registry for the published Night Watch historical features.

This module deliberately owns feature metadata only. It does not define or
replace the shared Event / HistoryReader contracts owned by Person 1.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from .aggregations import MISSING, dotted_get
from .contracts import Event

Predicate = Callable[[Event], bool]


@dataclass(frozen=True, slots=True)
class FeatureSpec:
    """How one published feature is queried and aggregated."""

    event_types: frozenset[str]
    key: str
    window_minutes: int | None
    aggregate: str
    predicate: Predicate | None = None
    value_path: str | None = None
    include_current: bool = False
    empty_result: Any = None


def _amount_at_least(limit: int) -> Predicate:
    return lambda event: _is_number(event.get("amount")) and event["amount"] >= limit


def _amount_at_most(limit: int) -> Predicate:
    return lambda event: _is_number(event.get("amount")) and event["amount"] <= limit


def _success_is(value: bool) -> Predicate:
    return lambda event: event.get("success") is value


def _first_seen_missing(event: Event) -> bool:
    """Match a missing or explicit-null counterparty.first_seen value."""
    value = dotted_get(event, "counterparty.first_seen")
    return value is MISSING or value is None


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


OUTGOING_TYPES = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})


def _spec(
    types: set[str] | frozenset[str], key: str, window: int | None,
    aggregate: str, *, predicate: Predicate | None = None,
    value: str | None = None, current: bool = False, empty: Any = None,
) -> FeatureSpec:
    return FeatureSpec(
        event_types=frozenset(types), key=key, window_minutes=window,
        predicate=predicate, aggregate=aggregate, value_path=value,
        include_current=current, empty_result=empty,
    )


FEATURES: dict[str, FeatureSpec] = {
    # Card activity: all group by card_id and inspect CARD_TXN history.
    "f.card_30m": _spec({"CARD_TXN"}, "card_id", 30, "count", empty=0),
    "f.card_cnt_5m": _spec({"CARD_TXN"}, "card_id", 5, "count", empty=0),
    "f.card_count_10m": _spec({"CARD_TXN"}, "card_id", 10, "count", empty=0),
    "f.card_max_120m": _spec({"CARD_TXN"}, "card_id", 120, "max", value="amount", current=True),
    "f.card_max_30m": _spec({"CARD_TXN"}, "card_id", 30, "max", value="amount"),
    "f.card_txn_15m": _spec({"CARD_TXN"}, "card_id", 15, "count", empty=0),

    # Cash and bill activity.
    "f.agents_90m": _spec({"MFS_CASHOUT"}, "account_id", 90, "distinct", value="agent_id", current=True, empty=0),
    "f.bills_20m": _spec({"BILL_PAY"}, "account_id", 20, "count", empty=0),
    "f.cash_count_60m": _spec({"MFS_CASHOUT"}, "customer.id", 60, "count", empty=0),
    "f.cash_max_45m": _spec({"MFS_CASHOUT"}, "account_id", 45, "max", value="amount"),
    "f.cashouts_10m": _spec({"MFS_CASHOUT"}, "account_id", 10, "count", empty=0),

    # Distinct sender accounts to the same counterparty/payee account.
    "f.cp_senders_30m": _spec({"TRANSFER"}, "counterparty.account_id", 30, "distinct", value="account_id", current=True, empty=0),
    "f.payers_60m": _spec({"TRANSFER"}, "counterparty.account_id", 60, "distinct", value="account_id", empty=0),
    "f.senders_15m": _spec({"TRANSFER"}, "counterparty.account_id", 15, "distinct", value="account_id", current=True, empty=0),
    "f.senders_to_cp_60m": _spec({"TRANSFER"}, "counterparty.account_id", 60, "distinct", value="account_id", current=True, empty=0),

    # Customer and device features.
    "f.cust_amt_60m": _spec({"TRANSFER", "LOGIN"}, "customer.id", 60, "sum", value="amount", empty=0),
    "f.dev_big_60m": _spec({"TRANSFER", "MFS_CASHOUT"}, "device_id", 60, "count", predicate=_amount_at_least(10000), empty=0),
    "f.dev_fail_30m": _spec({"LOGIN"}, "device_id", 30, "count", predicate=_success_is(False), empty=0),
    "f.dev_people_60m": _spec({"LOGIN", "TRANSFER"}, "device_id", 60, "distinct", value="customer.id", empty=0),
    "f.devices_60m": _spec({"LOGIN"}, "customer.id", 60, "distinct", value="device_id", empty=0),

    # Failed login counters.
    "f.failed_25m": _spec({"LOGIN"}, "customer.id", 25, "count", predicate=_success_is(False), empty=0),
    "f.failed_logins_20m": _spec({"LOGIN"}, "customer.id", 20, "count", predicate=_success_is(False), empty=0),
    "f.failed_logins_30m": _spec({"LOGIN"}, "customer.id", 30, "count", predicate=_success_is(False), empty=0),
    "f.failed_logins_45m": _spec({"LOGIN"}, "customer.id", 45, "count", predicate=_success_is(False), empty=0),
    "f.failed_logins_60m": _spec({"LOGIN"}, "customer.id", 60, "count", predicate=_success_is(False), empty=0),

    # Latest matching event and minutes-since features inspect unbounded earlier history.
    "f.last_memo": _spec({"TRANSFER"}, "account_id", None, "latest", value="memo"),
    "f.last_out_memo": _spec({"TRANSFER", "MFS_CASHOUT"}, "account_id", None, "latest", value="memo"),
    "f.last_reset_method": _spec({"PASSWORD_RESET"}, "customer.id", None, "latest", value="method"),
    "f.new_device": _spec({"DEVICE_CHANGE"}, "customer.id", None, "latest", value="new_device_id"),

    # Minutes since the latest earlier qualifying event.
    "f.mins_since_device_change": _spec({"DEVICE_CHANGE"}, "customer.id", None, "minutes_since"),
    "f.mins_since_fail": _spec({"LOGIN"}, "customer.id", None, "minutes_since", predicate=_success_is(False)),
    "f.mins_since_login": _spec({"LOGIN"}, "customer.id", None, "minutes_since", predicate=_success_is(True)),
    "f.mins_since_out": _spec(OUTGOING_TYPES, "account_id", None, "minutes_since"),
    "f.mins_since_reset": _spec({"PASSWORD_RESET"}, "customer.id", None, "minutes_since"),
    "f.mins_since_sim_swap": _spec({"SIM_SWAP"}, "customer.id", None, "minutes_since"),

    # Outgoing event counts.
    "f.out_cnt_60m": _spec(OUTGOING_TYPES, "account_id", 60, "count", empty=0),
    "f.out_count_10m": _spec(OUTGOING_TYPES, "account_id", 10, "count", empty=0),
    "f.out_count_15m": _spec(OUTGOING_TYPES, "account_id", 15, "count", empty=0),
    "f.out_count_20m": _spec(OUTGOING_TYPES, "account_id", 20, "count", empty=0),
    "f.out_count_25m": _spec(OUTGOING_TYPES, "account_id", 25, "count", empty=0),
    "f.out_count_30m": _spec(OUTGOING_TYPES, "account_id", 30, "count", empty=0),

    # Outgoing amount aggregates.
    "f.out_new_sum_90m": _spec({"TRANSFER"}, "account_id", 90, "sum", predicate=_first_seen_missing, value="amount", empty=0),
    "f.out_sum_30m_inc": _spec(OUTGOING_TYPES, "account_id", 30, "sum", value="amount", current=True, empty=0),
    "f.out_sum_15m": _spec(OUTGOING_TYPES, "account_id", 15, "sum", value="amount", empty=0),
    "f.out_sum_30m": _spec(OUTGOING_TYPES, "account_id", 30, "sum", value="amount", empty=0),
    "f.out_sum_60m": _spec(OUTGOING_TYPES, "account_id", 60, "sum", value="amount", empty=0),
    "f.out_sum_90m": _spec(OUTGOING_TYPES, "account_id", 90, "sum", value="amount", empty=0),

    # Card testing and transfer maximum.
    "f.small_card_10m": _spec({"CARD_TXN"}, "card_id", 10, "count", predicate=_amount_at_most(100), empty=0),
    "f.tr_max_60m": _spec({"TRANSFER"}, "account_id", 60, "max", value="amount"),
}

CURRENT_INCLUSIVE_FEATURES = frozenset({
    "f.agents_90m",
    "f.card_max_120m",
    "f.cp_senders_30m",
    "f.out_sum_30m_inc",
    "f.senders_15m",
    "f.senders_to_cp_60m",
})


def validate_registry() -> None:
    """Raise ValueError if registry metadata violates structural invariants."""
    if len(FEATURES) != 49:
        raise ValueError(f"Expected 49 concrete features, found {len(FEATURES)}")
    if len(CURRENT_INCLUSIVE_FEATURES) != 6:
        raise ValueError("Exactly six features must include the current event")
    if not CURRENT_INCLUSIVE_FEATURES <= FEATURES.keys():
        raise ValueError("Current-inclusive feature missing from registry")
    for name, spec in FEATURES.items():
        if not name.startswith("f."):
            raise ValueError(f"Feature key must start with 'f.': {name}")
        if not spec.event_types or spec.aggregate not in {"count", "sum", "max", "distinct", "latest", "minutes_since"}:
            raise ValueError(f"Invalid specification for {name}")
        if spec.include_current != (name in CURRENT_INCLUSIVE_FEATURES):
            raise ValueError(f"Current-event policy mismatch for {name}")


validate_registry()
