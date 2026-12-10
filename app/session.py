"""Session routing and single-writer boundary owned by Topu."""

from dataclasses import dataclass, field

from .contracts import HistoryWriter, Response, SessionServices, SessionState, ValidatedDelivery
from .sequencer import Sequencer


@dataclass(slots=True)
class SessionActor:
    state: SessionState
    history: HistoryWriter
    services: SessionServices
    sequencer: Sequencer = field(default_factory=Sequencer)

    async def submit(self, delivery: ValidatedDelivery) -> Response:
        """Submit or replay a delivery for this session."""
        raise NotImplementedError


@dataclass(slots=True)
class SessionRegistry:
    services: SessionServices
    actors: dict[str, SessionActor] = field(default_factory=dict, init=False)

    async def submit(self, delivery: ValidatedDelivery) -> Response:
        """Route a validated delivery to its session and await its response."""
        raise NotImplementedError
