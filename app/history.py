"""Accepted event history owned by Topu."""

from datetime import datetime
from typing import Any

from .contracts import Event


class HistoryStore:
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
        raise NotImplementedError

    def by_seq(self, seq: int) -> Event | None:
        raise NotImplementedError

    def append(self, event: Event) -> None:
        raise NotImplementedError
