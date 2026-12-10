"""Session routing and single-writer boundary owned by Topu."""

import asyncio
from app.compat import timeout, timeout_at
from copy import deepcopy
from dataclasses import dataclass, field

from .contracts import (
    AckResponse, CompilationError, CompiledRuleset, Event, HistoryWriter, RawRuleset,
    Response, RuleResult, SessionServices, SessionState, ValidatedDelivery, ValidationError,
)
from .sequencer import CachedResponse, PendingDelivery, Sequencer, same_payload
from .validation import validate_accounts

_COMPILE_BUDGET_SECONDS = 7.7
_DELIVERY_BUDGET_SECONDS = 7.8


def _ack() -> AckResponse:
    return {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


@dataclass(slots=True)
class SessionActor:
    state: SessionState
    history: HistoryWriter
    services: SessionServices
    sequencer: Sequencer = field(default_factory=Sequencer)
    failure: Exception | None = field(default=None, init=False)

    async def submit(self, delivery: ValidatedDelivery) -> Response:
        """Submit or replay a delivery for this session."""
        seq = delivery.event["seq"]
        queue = self.sequencer
        cached = queue.responses.get(seq)
        if cached is not None:
            if not same_payload(cached.payload, delivery.payload):
                return 409, {"error": "PAYLOAD_MISMATCH"}
            return deepcopy(cached.response)

        loop = asyncio.get_running_loop()
        pending = queue.pending.get(seq)
        if pending is None:
            if seq < self.state.next_seq or (
                queue.gap_deadline is not None and loop.time() >= queue.gap_deadline
                and seq < min(queue.pending)
            ):
                return 409, {"error": "STALE_SEQ"}
            if self.failure is not None:
                raise RuntimeError("session processing failed") from self.failure
            admitted_at = loop.time()
            deadline = admitted_at + _DELIVERY_BUDGET_SECONDS
            pending = PendingDelivery(
                deepcopy(delivery), loop.create_future(), deadline,
                min(deadline, admitted_at + _COMPILE_BUDGET_SECONDS),
            )
            queue.pending[seq] = pending
            queue.wakeup.set()
            if queue.processor is None:
                queue.processor = asyncio.create_task(self._drain())
        elif not same_payload(pending.delivery.payload, delivery.payload):
            return 409, {"error": "PAYLOAD_MISMATCH"}
        return deepcopy(await asyncio.shield(pending.completion))

    async def _drain(self) -> None:
        queue = self.sequencer
        loop = asyncio.get_running_loop()
        try:
            while queue.pending:
                seq = self.state.next_seq
                if seq not in queue.pending:
                    seq = await queue.wait_for_seq(seq, self.state.config["gap_timeout_ms"])
                    self.state.next_seq = seq
                pending = queue.pending[seq]
                if loop.time() >= pending.deadline:
                    # An expired delivery never enters the pipeline or history.
                    self.state.next_seq = seq + 1
                    del queue.pending[seq]
                    pending.completion.set_exception(asyncio.TimeoutError())
                    pending.completion.exception()
                    continue
                response = await self._process(pending)
                saved = CachedResponse(pending.delivery.payload, deepcopy(response))
                self.history.append(pending.delivery.event)
                queue.responses[seq] = saved
                self.state.next_seq = seq + 1
                del queue.pending[seq]
                pending.completion.set_result(saved.response)
        except asyncio.CancelledError:
            for pending in queue.pending.values():
                pending.completion.cancel()
            queue.pending.clear()
            raise
        except Exception as error:
            # A collaborator may have partially changed its state. Never retry it.
            self.failure = error
            for pending in queue.pending.values():
                pending.completion.set_exception(error)
                pending.completion.exception()
            queue.pending.clear()
        finally:
            queue.processor = None

    async def _process(self, pending: PendingDelivery) -> Response:
        event = pending.delivery.event
        match event["type"]:
            case "SESSION_START":
                return await self._activate(event["config"]["rules"], pending.compile_deadline)
            case "RULES_UPDATE":
                return await self._activate(event["rules"], pending.compile_deadline)
            case "SESSION_END":
                return 200, _ack()
            case _:
                return 200, self.services.process_event(event, self.state, self._decide_rules)

    async def _activate(self, raw: RawRuleset, deadline: float) -> Response:
        try:
            if asyncio.get_running_loop().time() >= deadline:
                raise asyncio.TimeoutError
            async with timeout_at(deadline):
                rules = await self.services.compile_ruleset(deepcopy(raw))
        except (CompilationError, asyncio.TimeoutError):
            return 422, {"error": "COMPILATION_FAILED"}
        self.state.rules = rules
        return 200, _ack()

    def _decide_rules(self, event: Event) -> RuleResult:
        rules = self.state.rules
        names = self.services.referenced_facts(rules)
        facts = self.services.resolve_facts(event, self.state, names)
        return self.services.evaluate(rules, facts)


@dataclass(slots=True)
class SessionRegistry:
    services: SessionServices
    actors: dict[str, SessionActor] = field(default_factory=dict, init=False)

    async def submit(self, delivery: ValidatedDelivery) -> Response:
        """Route a validated delivery to its session and await its response."""
        event = delivery.event
        session_id = event["session_id"]
        actor = self.actors.get(session_id)
        if actor is None:
            if event["type"] != "SESSION_START":
                return 400, {"error": "UNKNOWN_SESSION"}
            config = deepcopy(event["config"])
            raw = config["rules"]
            history = self.services.new_history()
            state = SessionState(
                session_id, config, 1, history,
                CompiledRuleset(raw["version"], deepcopy(raw["default"]), []),
                self.services.init_ledger(config),
            )
            actor = self.actors[session_id] = SessionActor(state, history, self.services)
        try:
            validate_accounts(event, actor.state.config)
        except ValidationError as error:
            return 400, {"error": error.code}
        return await actor.submit(delivery)
