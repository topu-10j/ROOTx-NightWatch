"""Rule evaluation boundary owned by Rishad."""

from .contracts import CompiledRuleset, Facts, RuleResult


def referenced_facts(rules: CompiledRuleset) -> set[str]:
    """Collect every fact named by an enabled rule."""
    raise NotImplementedError


def evaluate(rules: CompiledRuleset, facts: Facts) -> RuleResult:
    """Evaluate the active rules using resolved pre-event facts."""
    raise NotImplementedError
