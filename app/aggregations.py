"""Pure aggregation and JSON-value helpers for Night Watch features."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable, Sequence

MISSING = object()


def dotted_get(data: Any, path: str | None, default: Any = MISSING) -> Any:
    """Read a dotted mapping path without raising for missing/null segments."""
    if path is None:
        return default
    current = data
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return default
        current = current[part]
    return current


def parse_timestamp(value: Any) -> datetime:
    """Parse an ISO-8601 timestamp; naive values are treated as UTC."""
    if isinstance(value, datetime):
        result = value
    elif isinstance(value, str):
        text = value[:-1] + "+00:00" if value.endswith("Z") else value
        result = datetime.fromisoformat(text)
    else:
        raise ValueError(f"Unsupported timestamp: {value!r}")
    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone.utc)
    return result


def strict_json_equal(left: Any, right: Any) -> bool:
    """JSON equality: booleans differ from numbers; integer/float are both numbers."""
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left is right
    if is_json_number(left) or is_json_number(right):
        return is_json_number(left) and is_json_number(right) and left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, list):
        return len(left) == len(right) and all(strict_json_equal(a, b) for a, b in zip(left, right))
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(strict_json_equal(left[k], right[k]) for k in left)
    return left == right


def distinct_values(values: Iterable[Any]) -> list[Any]:
    """Return first-seen distinct JSON values using strict JSON type equality."""
    result: list[Any] = []
    for value in values:
        if value is MISSING or value is None:
            continue
        if not any(strict_json_equal(value, existing) for existing in result):
            result.append(value)
    return result


def is_json_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def count_events(events: Sequence[dict[str, Any]]) -> int:
    return len(events)


def sum_values(events: Sequence[dict[str, Any]], value_path: str) -> int | float:
    total: int | float = 0
    for event in events:
        value = dotted_get(event, value_path)
        if is_json_number(value):
            total += value
    return total


def max_values(events: Sequence[dict[str, Any]], value_path: str) -> int | float | None:
    values = [dotted_get(event, value_path) for event in events]
    numbers = [value for value in values if is_json_number(value)]
    return max(numbers) if numbers else None


def distinct_count(events: Sequence[dict[str, Any]], value_path: str) -> int:
    return len(distinct_values(dotted_get(event, value_path) for event in events))


def latest_value(events: Sequence[dict[str, Any]], value_path: str) -> Any:
    """Read value from the latest event; never fall back if it is absent/null."""
    if not events:
        return None
    value = dotted_get(events[-1], value_path)
    return None if value is MISSING else value


def minutes_since(events: Sequence[dict[str, Any]], now: datetime) -> int | None:
    if not events:
        return None
    latest = parse_timestamp(events[-1].get("ts"))
    delta = now - latest
    total_microseconds = (
        (delta.days * 86_400 + delta.seconds) * 1_000_000
        + delta.microseconds
    )
    return total_microseconds // 60_000_000


def within_inclusive_window(event: dict[str, Any], start: datetime, end: datetime) -> bool:
    try:
        timestamp = parse_timestamp(event.get("ts"))
    except (TypeError, ValueError):
        return False
    return start <= timestamp <= end


def aggregate_events(
    aggregate: str, events: Sequence[dict[str, Any]], *, value_path: str | None = None,
    now: datetime | None = None, empty_result: Any = None,
) -> Any:
    if not events:
        return empty_result
    if aggregate == "count":
        return count_events(events)
    if aggregate == "sum":
        return sum_values(events, value_path or "amount")
    if aggregate == "max":
        return max_values(events, value_path or "amount")
    if aggregate == "distinct":
        return distinct_count(events, value_path or "")
    if aggregate == "latest":
        return latest_value(events, value_path or "")
    if aggregate == "minutes_since":
        if now is None:
            raise ValueError("now is required for minutes_since")
        return minutes_since(events, now)
    raise ValueError(f"Unsupported aggregate: {aggregate}")
