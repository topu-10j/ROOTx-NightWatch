"""Session routing and single-writer boundary owned by Topu."""

import asyncio
from copy import deepcopy
from dataclasses import dataclass, field

from .contracts import (
    AckResponse, CompilationError, CompiledRuleset, DecisionBody, Event, HistoryWriter, RawRuleset,
    Response, RuleResult, SessionServices, SessionState, ValidatedDelivery, ValidationError,
)
from .sequencer import CachedResponse, PendingDelivery, Sequencer, payload_key
from .validation import validate_accounts

_COMPILE_BUDGET_SECONDS = 7.7
_DELIVERY_BUDGET_SECONDS = 7.8


class _DeliveryExpired(TimeoutError):
    pass


def _ack() -> AckResponse:
    return {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


@dataclass(slots=True)
class SessionActor:
    state: SessionState
    history: HistoryWriter
    services: SessionServices
    sequencer: Sequencer = field(default_factory=Sequencer)
    failure: Exception | None = field(default=None, init=False)

    async def submit(
        self, delivery: ValidatedDelivery, *, request_deadline: float | None = None,
    ) -> Response:
        """Submit or replay a delivery for this session."""
        seq = delivery.event["seq"]
        queue = self.sequencer
        key = payload_key(delivery.payload)
        cached = queue.responses.get(seq)
        if cached is not None:
            if cached.payload_key != key:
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
            if request_deadline is not None:
                if admitted_at >= request_deadline:
                    raise TimeoutError
                deadline = min(deadline, request_deadline)
            pending = PendingDelivery(
                deepcopy(delivery.event), loop.create_future(), deadline,
                min(deadline - 0.01, admitted_at + _COMPILE_BUDGET_SECONDS), key,
            )
            queue.pending[seq] = pending
            queue.wakeup.set()
            if queue.processor is None:
                queue.processor = asyncio.create_task(self._drain())
        elif pending.payload_key != key:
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
                try:
                    if loop.time() >= pending.deadline:
                        raise _DeliveryExpired
                    response, rules = await self._process(pending)
                except _DeliveryExpired:
                    # An expired delivery never enters the pipeline or history.
                    self.state.next_seq = seq + 1
                    del queue.pending[seq]
                    pending.completion.set_exception(TimeoutError())
                    pending.completion.exception()
                    continue
                saved = CachedResponse(pending.payload_key, deepcopy(response))
                self.history.append(pending.event)
                if rules is not None:
                    self.state.rules = rules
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

    async def _process(self, pending: PendingDelivery) -> tuple[Response, CompiledRuleset | None]:
        event = pending.event
        match event["type"]:
            case "SESSION_START":
                raw = event["config"]["rules"]
            case "RULES_UPDATE":
                raw = event["rules"]
            case "SESSION_END":
                return (200, _ack()), None
            case _:
                body: DecisionBody = self.services.process_event(event, self.state, self._decide_rules)
                return (200, body), None
        rules = await self._compile(raw, pending.compile_deadline)
        if asyncio.get_running_loop().time() >= pending.deadline:
            raise _DeliveryExpired
        if rules is None:
            return (422, {"error": "COMPILATION_FAILED"}), None
        return (200, _ack()), rules

    async def _compile(self, raw: RawRuleset, deadline: float) -> CompiledRuleset | None:
        loop = asyncio.get_running_loop()
        if loop.time() >= deadline:
            return None

        async def invoke_compiler() -> CompiledRuleset:
            return await self.services.compile_ruleset(deepcopy(raw))

        task = asyncio.create_task(invoke_compiler())
        try:
            while not task.done() and (remaining := deadline - loop.time()) > 0:
                await asyncio.wait({task}, timeout=remaining)
            if task.cancelled() or loop.time() >= deadline:
                return None
            return task.result()
        except (CompilationError, TimeoutError):
            return None
        finally:
            if not task.done():
                task.cancel()
                task.add_done_callback(_consume_compile_result)
            else:
                _consume_compile_result(task)

    def _decide_rules(self, event: Event) -> RuleResult:
        rules = self.state.rules
        names = self.services.referenced_facts(rules)
        facts = self.services.resolve_facts(event, self.state, names)
        return self.services.evaluate(rules, facts)


@dataclass(slots=True)
class SessionRegistry:
    services: SessionServices
    actors: dict[str, SessionActor] = field(default_factory=dict, init=False)

    async def submit(
        self, delivery: ValidatedDelivery, *, request_deadline: float | None = None,
    ) -> Response:
        """Route a validated delivery to its session and await its response."""
        event = delivery.event
        session_id = event["session_id"]
        actor = self.actors.get(session_id)
        if actor is None:
            if event["type"] != "SESSION_START":
                return 400, {"error": "UNKNOWN_SESSION"}
            if request_deadline is not None and asyncio.get_running_loop().time() >= request_deadline:
                raise TimeoutError
            config = deepcopy(event["config"])
            raw = config["rules"]
            history = self.services.new_history()
            state = SessionState(
                session_id, config, 1, history,
                CompiledRuleset(raw["version"], deepcopy(raw["default"]), []),
                self.services.init_ledger(config),
            )
            if request_deadline is not None and asyncio.get_running_loop().time() >= request_deadline:
                raise TimeoutError
            actor = self.actors[session_id] = SessionActor(state, history, self.services)
        try:
            validate_accounts(event, actor.state.config)
        except ValidationError as error:
            return 400, {"error": error.code}
        return await actor.submit(delivery, request_deadline=request_deadline)


def _consume_compile_result(task: asyncio.Future) -> None:
    if not task.cancelled():
        task.exception()
