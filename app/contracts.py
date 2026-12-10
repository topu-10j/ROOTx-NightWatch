from typing_extensions import NotRequired, TypeAlias, TypedDict
"""Shared wire shapes, rule representations, and module boundaries."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from typing_extensions import NotRequired
from typing import Any, Literal, Protocol

JsonValue: TypeAlias = str | int | float | bool | None | list["JsonValue"] | dict[str, "JsonValue"]
Event: TypeAlias = dict[str, Any]
FactValue: TypeAlias = JsonValue
Facts: TypeAlias = dict[str, FactValue]
Decision: TypeAlias = Literal["APPROVE", "HOLD", "DECLINE"]
RuleReason: TypeAlias = Literal[
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
    "NONE",
]
ReasonCode: TypeAlias = RuleReason | Literal[
    "ACCOUNT_FROZEN", "INSUFFICIENT_FUNDS", "HOLD_CAPACITY_EXCEEDED"
]
ValidationCode: TypeAlias = Literal[
    "MALFORMED_JSON",
    "MISSING_FIELD",
    "INVALID_FIELD",
    "UNKNOWN_TYPE",
    "UNKNOWN_SESSION",
    "UNKNOWN_ACCOUNT",
]
ErrorCode: TypeAlias = ValidationCode | Literal[
    "PAYLOAD_MISMATCH", "STALE_SEQ", "COMPILATION_FAILED"
]
Segment: TypeAlias = Literal["STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"]
AgeBand: TypeAlias = Literal["18-25", "26-35", "36-45", "46-59", "60+"]
Rail: TypeAlias = Literal["NPSB", "BEFTN", "RTGS", "INTERNAL"]
EntryMode: TypeAlias = Literal["ONLINE", "POS"]
Verdict: TypeAlias = Literal["FRAUD", "LEGIT"]
Operator: TypeAlias = Literal[
    "eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"
]

MONEY_IN = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})
MONEY_OUT = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})


class RuleDefault(TypedDict):
    decision: Decision
    reason: RuleReason


class RawRule(TypedDict):
    id: str
    priority: int
    enabled: bool
    text: str


class RawRuleset(TypedDict):
    version: str
    default: RuleDefault
    rules: list[RawRule]


class AccountConfig(TypedDict):
    account_id: str
    customer_id: str
    balance: int


class SessionConfig(TypedDict):
    night_start: str
    night_end: str
    hold_capacity_per_hour: int
    gap_timeout_ms: int
    accounts: list[AccountConfig]
    rules: RawRuleset


class Customer(TypedDict):
    id: str
    segment: Segment
    age_band: AgeBand
    avg_monthly_out: int
    home_geo: str
    account_age_days: int
    last_active_days: int


class Beneficiary(TypedDict):
    account_id: str
    bank: str
    name: str


class Counterparty(Beneficiary):
    first_seen: str | None


class Merchant(TypedDict):
    id: str
    category: str
    country: str


class EventEnvelope(TypedDict):
    session_id: str
    seq: int
    ts: str
    received_at: str


class CustomerEvent(EventEnvelope):
    customer: Customer


class PaymentEvent(CustomerEvent):
    account_id: str
    amount: int


class SessionStartEvent(EventEnvelope):
    type: Literal["SESSION_START"]
    config: SessionConfig


class SessionEndEvent(EventEnvelope):
    type: Literal["SESSION_END"]


class RulesUpdateEvent(EventEnvelope):
    type: Literal["RULES_UPDATE"]
    rules: RawRuleset


class AnalystVerdictEvent(EventEnvelope):
    type: Literal["ANALYST_VERDICT"]
    ref_seq: int
    verdict: Verdict


class BeneficiaryAddEvent(CustomerEvent):
    type: Literal["BENEFICIARY_ADD"]
    beneficiary: Beneficiary


class DeviceChangeEvent(CustomerEvent):
    type: Literal["DEVICE_CHANGE"]
    old_device_id: str
    new_device_id: str


class LoginEvent(CustomerEvent):
    type: Literal["LOGIN"]
    device_id: str
    geo: str
    success: bool


class PasswordResetEvent(CustomerEvent):
    type: Literal["PASSWORD_RESET"]
    device_id: str
    method: str


class SimSwapEvent(CustomerEvent):
    type: Literal["SIM_SWAP"]


class BillPayEvent(PaymentEvent):
    type: Literal["BILL_PAY"]
    biller_category: str


class CardTxnEvent(PaymentEvent):
    type: Literal["CARD_TXN"]
    card_id: str
    merchant: Merchant
    entry_mode: EntryMode


class MfsCashoutEvent(PaymentEvent):
    type: Literal["MFS_CASHOUT"]
    agent_id: str
    geo: str
    memo: NotRequired[str | None]


class RemittanceInEvent(PaymentEvent):
    type: Literal["REMITTANCE_IN"]
    source_country: str


class SalaryCreditEvent(PaymentEvent):
    type: Literal["SALARY_CREDIT"]
    source: str


class TransferEvent(PaymentEvent):
    type: Literal["TRANSFER"]
    rail: Rail
    device_id: str
    geo: str
    counterparty: Counterparty
    memo: NotRequired[str | None]


WireEvent: TypeAlias = (
    SessionStartEvent | SessionEndEvent | RulesUpdateEvent | AnalystVerdictEvent
    | BeneficiaryAddEvent | DeviceChangeEvent | LoginEvent | PasswordResetEvent
    | SimSwapEvent | BillPayEvent | CardTxnEvent | MfsCashoutEvent | RemittanceInEvent
    | SalaryCreditEvent | TransferEvent
)


class FreezeAction(TypedDict):
    type: Literal["FREEZE"]
    account_id: str


class AckResponse(TypedDict):
    decision: Literal["ACK"]
    reason_codes: list[Literal["NONE"]]
    matched_rules: list[str]
    actions: list[FreezeAction]


class MoneyResponse(TypedDict):
    decision: Decision
    reason_codes: list[ReasonCode]
    matched_rules: list[str]
    actions: list[FreezeAction]
    balance_after: int
    explanation: str
    facts: NotRequired[Facts]


class ErrorResponse(TypedDict):
    error: ErrorCode


class HealthResponse(TypedDict):
    status: Literal["ok"]


DecisionBody: TypeAlias = AckResponse | MoneyResponse
Response: TypeAlias = tuple[Literal[200], DecisionBody] | tuple[Literal[400, 409, 422], ErrorResponse]


Condition: TypeAlias = "Predicate | AllConditions | AnyCondition | NegatedCondition"


class Predicate(TypedDict):
    fact: str
    op: Operator
    value: JsonValue


class AllConditions(TypedDict):
    all: list[Condition]


class AnyCondition(TypedDict):
    any: list[Condition]


# "not" is the official JSON key and a reserved word in Python.
NegatedCondition = TypedDict("NegatedCondition", {"not": Condition})


class RuleOutcome(RuleDefault):
    freeze: NotRequired[bool]


@dataclass(frozen=True, slots=True)
class CompiledRule:
    id: str
    priority: int
    enabled: bool
    when: Condition
    then: RuleOutcome
    stop: bool


@dataclass(frozen=True, slots=True)
class CompiledRuleset:
    version: str
    default: RuleDefault
    rules: list[CompiledRule]


@dataclass(slots=True)
class RuleResult:
    decision: Decision
    reason_codes: list[RuleReason]
    matched_rules: list[str]
    freeze: bool
    facts: Facts


class CompilationError(Exception):
    """The ruleset could not be compiled as a whole."""


class ValidationError(Exception):
    """A rejected request with an official HTTP 400 error code."""

    def __init__(self, code: ValidationCode) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class ValidatedDelivery:
    """Original payload for replay comparison and a validated processing view."""

    payload: dict[str, "JsonValue"]
    event: Event


class HistoryReader(Protocol):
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
        ...

    def by_seq(self, seq: int) -> Event | None:
        """Return an earlier accepted event, or None."""
        ...


class HistoryWriter(HistoryReader, Protocol):
    def append(self, event: Event) -> None:
        """Record one newly processed event in ascending seq order."""
        ...


@dataclass(frozen=True, slots=True)
class Hold:
    account_id: str
    amount: int
    internal_target: str | None = None


@dataclass(slots=True)
class LedgerState:
    """Mutable once per ordered event, through the ledger team's interfaces."""

    balances: dict[str, int] = field(default_factory=dict)
    frozen_accounts: set[str] = field(default_factory=set)
    open_holds: dict[int, Hold] = field(default_factory=dict)
    confirmed_fraud_payees: set[str] = field(default_factory=set)
    hold_usage: dict[tuple[date, int], int] = field(default_factory=dict)
    verdicts: dict[int, Verdict] = field(default_factory=dict)


@dataclass(slots=True)
class SessionState:
    """The session actor owns mutation. Collaborators use the pre-event view."""

    session_id: str
    config: SessionConfig
    next_seq: int
    history: HistoryReader
    rules: CompiledRuleset
    ledger: LedgerState


DecideRules: TypeAlias = Callable[[Event], RuleResult]


@dataclass(frozen=True, slots=True)
class SessionServices:
    """Ports used by the session registry, supplied by production or by a test."""

    compile_ruleset: Callable[[RawRuleset], Awaitable[CompiledRuleset]]
    referenced_facts: Callable[[CompiledRuleset], set[str]]
    evaluate: Callable[[CompiledRuleset, Facts], RuleResult]
    resolve_facts: Callable[[Event, SessionState, set[str]], Facts]
    new_history: Callable[[], HistoryWriter]
    init_ledger: Callable[[SessionConfig], LedgerState]
    process_event: Callable[[Event, SessionState, DecideRules], DecisionBody]
