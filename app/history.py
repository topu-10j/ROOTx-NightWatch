"""Accepted event history owned by Topu."""

from bisect import bisect_left, bisect_right, insort_right
from collections import defaultdict
from copy import deepcopy
from datetime import datetime
from json import dumps
from operator import itemgetter
from typing import Any

from .contracts import Event

type HistoryIndex = dict[tuple[str, str], list[tuple[datetime, int]]]


def get_path(event: Event, path: str) -> Any:
    value = event
    for part in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


class HistoryStore:
    def __init__(self) -> None:
        self._events: dict[int, tuple[datetime, Event]] = {}
        self._indexes: dict[str, HistoryIndex] = {}

    def query(
        self,
        *,
        key: str,
        value: Any,
        types: set[str],
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list[Event]:
        """Return earlier accepted events in seq order within inclusive bounds."""
        if value is None or not types:
            return []
        if key not in self._indexes:
            index = self._indexes[key] = defaultdict(list)
            for seq, (timestamp, event) in self._events.items():
                self._index_event(index, key, timestamp, seq, event)
        index = self._indexes[key]
        value_key = dumps(value, sort_keys=True)
        found = []
        for event_type in types:
            bucket = index.get((value_key, event_type), ())
            left = bisect_left(bucket, since, key=itemgetter(0)) if since is not None else 0
            right = bisect_right(bucket, until, key=itemgetter(0)) if until is not None else len(bucket)
            found.extend(seq for _, seq in bucket[left:right])
        return [deepcopy(self._events[seq][1]) for seq in sorted(found)]

    def by_seq(self, seq: int) -> Event | None:
        entry = self._events.get(seq)
        return deepcopy(entry[1]) if entry is not None else None

    def append(self, event: Event) -> None:
        seq = event["seq"]
        if self._events and seq <= next(reversed(self._events)):
            raise ValueError("history requires strictly ascending sequence numbers")
        stored = deepcopy(event)
        timestamp = datetime.fromisoformat(stored["ts"])
        self._events[seq] = (timestamp, stored)
        for key, index in self._indexes.items():
            self._index_event(index, key, timestamp, seq, stored)

    @staticmethod
    def _index_event(
        index: HistoryIndex, key: str, timestamp: datetime, seq: int, event: Event,
    ) -> None:
        value = get_path(event, key)
        if value is not None:
            bucket = index[dumps(value, sort_keys=True), event["type"]]
            entry = (timestamp, seq)
            if not bucket or bucket[-1] <= entry:
                bucket.append(entry)
            else:
                insort_right(bucket, entry)
