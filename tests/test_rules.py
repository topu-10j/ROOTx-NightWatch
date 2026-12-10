from app.contracts import CompiledRule, CompiledRuleset, CompilationError, RuleResult


def test_contracts_dataclasses_and_error() -> None:
    rule = CompiledRule(
        id="R-1",
        priority=10,
        enabled=True,
        when={"op": "gte", "left": {"fact": "account.balance"}, "right": 1000},
        then={"decision": "HOLD", "reason": "HIGH_BALANCE", "freeze": False},
        stop=False,
    )
    ruleset = CompiledRuleset(
        version="1.0",
        default={"decision": "APPROVE", "reason": "DEFAULT_ALLOW"},
        rules=[rule],
    )
    result = RuleResult(
        decision="APPROVE",
        reason_codes=["DEFAULT_ALLOW"],
        matched_rules=[],
        freeze=False,
        facts={},
    )
    err = CompilationError("invalid rule")

    assert ruleset.version == "1.0"
    assert ruleset.rules[0].id == "R-1"
    assert result.decision == "APPROVE"
    assert err.code == "COMPILATION_FAILED"
