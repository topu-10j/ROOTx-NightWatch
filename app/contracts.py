from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable


Event = dict[str, Any]
FactValue = Any
Response = tuple[int, dict[str, Any]]


class CompilationError(Exception):
    """Raised when a ruleset cannot be compiled or validated as a whole."""

    def __init__(self, message: str, *, code: str = "COMPILATION_FAILED") -> None:
        super().__init__(message)
        self.code = code


@dataclass
class CompiledRule:
    id: str
    priority: int
    enabled: bool
    when: dict[str, Any]
    then: dict[str, Any]
    stop: bool = False


@dataclass
class CompiledRuleset:
    version: str
    default: dict[str, Any]
    rules: list[CompiledRule] = field(default_factory=list)


@dataclass
class RuleResult:
    decision: str
    reason_codes: list[str]
    matched_rules: list[str]
    freeze: bool
    facts: dict[str, FactValue]


CompileRulesetFn = Callable[[dict[str, Any]], Any]
ReferencedFactsFn = Callable[[CompiledRuleset], set[str]]
EvaluateFn = Callable[[CompiledRuleset, dict[str, FactValue]], RuleResult]
