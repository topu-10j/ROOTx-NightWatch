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


import asyncio
from app.compiler import compile_ruleset


def test_compile_outcome_first_and_last_with_quoted_literals() -> None:
    raw = {
        "version": "2026.1",
        "default": {"decision": "APPROVE", "reason": "DEFAULT_OK"},
        "rules": [
            {
                "id": "R-OUT-FIRST",
                "priority": 1,
                "enabled": True,
                "text": 'DECLINE if txn.memo contains_any ["টেস্ট বাংলা", "Suspicious Word"]',
                "stop": False,
            },
            {
                "id": "R-OUT-LAST",
                "priority": 2,
                "enabled": True,
                "text": "if account.balance >= 50000 then HOLD freeze reason HIGH_VALUE",
                "stop": True,
            },
        ],
    }
    compiled = asyncio.run(compile_ruleset(raw))
    assert len(compiled.rules) == 2
    assert compiled.rules[0].then["decision"] == "DECLINE"
    assert compiled.rules[0].when["values"] == ["টেস্ট বাংলা", "Suspicious Word"]
    assert compiled.rules[1].then["decision"] == "HOLD"
    assert compiled.rules[1].then["freeze"] is True
    assert compiled.rules[1].stop is True


def test_compile_failure_raises_compilation_error() -> None:
    raw = {
        "version": "2026.1",
        "default": {"decision": "APPROVE", "reason": "DEFAULT_OK"},
        "rules": [
            {"id": "R-BAD", "priority": 1, "enabled": True, "text": "completely invalid syntax $$$"}
        ],
    }
    try:
        asyncio.run(compile_ruleset(raw))
        assert False, "Expected CompilationError"
    except CompilationError as exc:
        assert exc.code == "COMPILATION_FAILED"


from app.ast_validator import validate_ast_node, validate_ruleset


def test_ast_validator_allows_unknown_fact_and_intentional_type_mismatch() -> None:
    node = {
        "op": "gt",
        "left": {"fact": "unknown.custom_feature_99m"},
        "right": "not-a-number",
    }
    validate_ast_node(node)


def test_ast_validator_rejects_excessive_depth() -> None:
    deep: dict = {"op": "is_missing", "fact": "x"}
    for _ in range(20):
        deep = {"op": "not", "child": deep}

    try:
        validate_ast_node(deep, max_depth=5)
        assert False, "Expected CompilationError for max_depth"
    except CompilationError as exc:
        assert exc.code == "COMPILATION_FAILED"


def test_validate_ruleset_checks_all_rules() -> None:
    rs = CompiledRuleset(
        version="1.0",
        default={"decision": "APPROVE"},
        rules=[
            CompiledRule(
                id="R-1",
                priority=1,
                enabled=False,
                when={"op": "gte", "left": {"fact": "account.balance"}, "right": 100},
                then={"decision": "HOLD", "freeze": False},
            )
        ],
    )
    assert validate_ruleset(rs).version == "1.0"
