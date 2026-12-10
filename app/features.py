"""HistoryReader-backed implementation of Night Watch historical features."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Protocol

from .aggregations import (
    MISSING, aggregate_events, dotted_get, parse_timestamp,
    strict_json_equal, within_inclusive_window,
)
from .feature_registry import FEATURES, FeatureSpec

Event = dict[str, Any]
FactValue = Any


class HistoryReader(Protocol):
    """Frozen Person 1 contract; repeated here only as a typing protocol."""

    def query(
        self, *, key: str, value: Any, types: set[str],
        since: datetime | None = None, until: datetime | None = None,
    ) -> list[Event]: ...

    def by_seq(self, seq: int) -> Event | None: ...


def _query_history(spec: FeatureSpec, event: Event, history: HistoryReader, group_value: Any) -> list[Event]:
    event_time = parse_timestamp(event.get("ts"))
    since = event_time - timedelta(minutes=spec.window_minutes) if spec.window_minutes is not None else None
    # A bounded feature uses inclusive event-time bounds. An unbounded latest/since
    # feature must inspect all earlier accepted history, ordered by sequence; do not
    # impose an accidental timestamp upper bound on it.
    until = event_time if spec.window_minutes is not None else None
    rows = history.query(
        key=spec.key,
        value=group_value,
        types=set(spec.event_types),
        since=since,
        until=until,
    )
    # Defensive validation protects this module when used with a simple test double.
    result: list[Event] = []
    for row in rows:
        if not isinstance(row, dict) or row.get("type") not in spec.event_types:
            continue
        if since is not None and not within_inclusive_window(row, since, event_time):
            continue
        row_group = dotted_get(row, spec.key)
        if row_group is MISSING or row_group is None or not strict_json_equal(row_group, group_value):
            continue
        if spec.predicate is not None and not spec.predicate(row):
            continue
        result.append(row)
    return result


def _current_qualifies(spec: FeatureSpec, event: Event, group_value: Any) -> bool:
    if event.get("type") not in spec.event_types:
        return False
    current_group = dotted_get(event, spec.key)
    if current_group is MISSING or current_group is None:
        return False
    if not strict_json_equal(current_group, group_value):
        return False
    # The current event is at the right edge of its own time window.
    return spec.predicate is None or spec.predicate(event)


def compute_feature(name: str, event: Event, history: HistoryReader) -> FactValue:
    """Compute one published feature without mutating the event or history."""
    spec = FEATURES.get(name)
    if spec is None or not isinstance(event, dict):
        return None

    group_value = dotted_get(event, spec.key)
    if group_value is MISSING or group_value is None:
        return None

    rows = _query_history(spec, event, history, group_value)
    if spec.include_current and _current_qualifies(spec, event, group_value):
        # The current event is not returned by HistoryReader; append exactly once.
        rows.append(event)

    now = parse_timestamp(event.get("ts"))
    return aggregate_events(
        spec.aggregate,
        rows,
        value_path=spec.value_path,
        now=now,
        empty_result=spec.empty_result,
    )


def compute_features(names: set[str], event: Event, history: HistoryReader) -> dict[str, FactValue]:
    """Compute a set of requested features; unknown names resolve to None."""
    return {name: compute_feature(name, event, history) for name in sorted(names)}
