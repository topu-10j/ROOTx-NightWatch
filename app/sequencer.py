"""Sequencing state owned by Topu's session actor."""

from asyncio import Future, Task
from dataclasses import dataclass, field

from .contracts import JsonValue, Response, ValidatedDelivery


@dataclass(frozen=True, slots=True)
class PendingDelivery:
    delivery: ValidatedDelivery
    completion: Future[Response]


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
