"""Sequencing state owned by Topu's session actor."""

import asyncio
from app.compat import timeout, timeout_at
from asyncio import Future, Task
from dataclasses import dataclass, field
from json import dumps

from .contracts import JsonValue, Response, ValidatedDelivery


@dataclass(frozen=True, slots=True)
class PendingDelivery:
    delivery: ValidatedDelivery
    completion: Future[Response]
    deadline: float
    compile_deadline: float


@dataclass(frozen=True, slots=True)
class CachedResponse:
    payload: dict[str, JsonValue]
    response: Response


@dataclass(slots=True)
class Sequencer:
    pending: dict[int, PendingDelivery] = field(default_factory=dict)
    responses: dict[int, CachedResponse] = field(default_factory=dict)
    gap_deadline: float | None = None
    processor: Task[None] | None = None
    wakeup: asyncio.Event = field(default_factory=asyncio.Event)

    async def wait_for_seq(self, seq: int, gap_timeout_ms: int) -> int:
        """Wait for the missing slot and skip to the first buffered seq on expiry."""
        loop = asyncio.get_running_loop()
        self.gap_deadline = loop.time() + gap_timeout_ms / 1000
        try:
            while seq not in self.pending:
                self.wakeup.clear()
                try:
                    async with timeout_at(self.gap_deadline):
                        await self.wakeup.wait()
                except asyncio.TimeoutError:
                    return min(self.pending)
            return seq
        finally:
            self.gap_deadline = None


def same_payload(left: dict[str, JsonValue], right: dict[str, JsonValue]) -> bool:
    """Compare parsed JSON without conflating booleans and numbers."""
    return dumps(left, sort_keys=True) == dumps(right, sort_keys=True)
