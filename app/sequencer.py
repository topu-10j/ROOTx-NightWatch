"""Sequencing state owned by Topu's session actor."""

import asyncio
from asyncio import Future, Task
from dataclasses import dataclass, field
from json import dumps

from .contracts import Event, JsonValue, Response


@dataclass(frozen=True, slots=True)
class PendingDelivery:
    event: Event
    completion: Future[Response]
    deadline: float
    compile_deadline: float
    payload_key: str


@dataclass(frozen=True, slots=True)
class CachedResponse:
    payload_key: str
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
                if loop.time() >= self.gap_deadline:
                    return min(self.pending)
                self.wakeup.clear()
                try:
                    async with asyncio.timeout_at(self.gap_deadline):
                        await self.wakeup.wait()
                except TimeoutError:
                    # The loop can dispatch timers a clock tick early.
                    continue
            return seq
        finally:
            self.gap_deadline = None


def payload_key(payload: dict[str, JsonValue]) -> str:
    """Canonical parsed JSON that keeps booleans and numbers distinct."""
    return dumps(payload, sort_keys=True, separators=(",", ":"))
