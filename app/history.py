"""Accepted event history owned by Topu."""

from collections import defaultdict
from copy import deepcopy
from datetime import datetime
from json import dumps
from typing import Any

from .contracts import Event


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
        self._indexes: dict[str, dict[str, list[int]]] = {}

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
            for seq, (_, event) in self._events.items():
                self._index_event(index, key, seq, event)
        result = []
        for seq in self._indexes[key].get(dumps(value, sort_keys=True), ()):
            timestamp, event = self._events[seq]
            if (event["type"] in types and (since is None or since <= timestamp)
                    and (until is None or timestamp <= until)):
                result.append(deepcopy(event))
        return result

    def by_seq(self, seq: int) -> Event | None:
        entry = self._events.get(seq)
        return deepcopy(entry[1]) if entry is not None else None

    def append(self, event: Event) -> None:
        seq = event["seq"]
        if self._events and seq <= next(reversed(self._events)):
            raise ValueError("history requires strictly ascending sequence numbers")
        stored = deepcopy(event)
        self._events[seq] = (datetime.fromisoformat(stored["ts"]), stored)
        for key, index in self._indexes.items():
            self._index_event(index, key, seq, stored)

    @staticmethod
    def _index_event(index: dict[str, list[int]], key: str, seq: int, event: Event) -> None:
        value = get_path(event, key)
        if value is not None:
            index[dumps(value, sort_keys=True)].append(seq)
