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


from app.operators import eval_ast
from app.rule_engine import evaluate, referenced_facts


def test_strict_equality_numeric_and_nfc_contains_any() -> None:
    assert eval_ast({"op": "eq", "left": {"fact": "flag"}, "right": True}, {"flag": 1}) is False
    assert eval_ast({"op": "eq", "left": {"fact": "amt"}, "right": 100}, {"amt": "100"}) is False
    assert eval_ast({"op": "gt", "left": {"fact": "amt"}, "right": 50}, {"amt": True}) is False
    assert eval_ast({"op": "is_missing", "fact": "missing_f"}, {}) is True
    assert eval_ast({"op": "gte", "left": {"fact": "missing_f"}, "right": 10}, {}) is False

    nfc = "\u0995\u09be"
    nfd_like = "\u0995\u09be"
    assert eval_ast(
        {"op": "contains_any", "fact": "memo", "values": [nfc]},
        {"memo": f"পেমেন্ট {nfd_like}"},
    ) is True


def test_referenced_facts_includes_after_stop_and_excludes_event_from_result_facts() -> None:
    r1 = CompiledRule(
        id="R-1",
        priority=10,
        enabled=True,
        when={"op": "gt", "left": {"fact": "event.amount"}, "right": 100},
        then={"decision": "HOLD", "reason": "HIGH_AMT", "freeze": False},
        stop=True,
    )
    r2 = CompiledRule(
        id="R-2",
        priority=20,
        enabled=True,
        when={"op": "gte", "left": {"fact": "f.out_sum_30m"}, "right": 500},
        then={"decision": "DECLINE", "reason": "BURST", "freeze": True},
        stop=False,
    )
    r_disabled = CompiledRule(
        id="R-OFF",
        priority=5,
        enabled=False,
        when={"op": "is_missing", "fact": "f.disabled_only"},
        then={"decision": "DECLINE", "reason": "OFF", "freeze": True},
        stop=False,
    )
    rs = CompiledRuleset(version="1.0", default={"decision": "APPROVE", "reason": "OK"}, rules=[r1, r2, r_disabled])

    refs = referenced_facts(rs)
    assert refs == {"event.amount", "f.out_sum_30m"}

    res = evaluate(rs, {"event.amount": 200, "f.out_sum_30m": 600, "extra": 999})
    assert res.matched_rules == ["R-1"]
    assert res.decision == "HOLD"
    assert res.freeze is False
    assert "event.amount" not in res.facts
    assert res.facts == {"f.out_sum_30m": 600}


def test_nested_groups_empty_groups_and_priority_tie_order() -> None:
    raw = {
        "version": "2026.2",
        "default": {"decision": "APPROVE", "reason": "DEFAULT_OK"},
        "rules": [
            {
                "id": "R-TIE-B",
                "priority": 10,
                "enabled": True,
                "text": "HOLD if (f.out_sum_30m > 100 and not txn.geo_is_home) or f.failed_logins_30m >= 3",
            },
            {
                "id": "R-TIE-A",
                "priority": 10,
                "enabled": True,
                "text": "DECLINE freeze reason FRAUD_RING if empty all",
            },
            {
                "id": "R-EMPTY-ANY",
                "priority": 20,
                "enabled": True,
                "text": "HOLD if empty any",
            },
        ],
    }
    compiled = asyncio.run(compile_ruleset(raw))
    assert eval_ast(compiled.rules[1].when, {}) is True
    assert eval_ast(compiled.rules[2].when, {}) is False

    res = evaluate(
        compiled,
        {"f.out_sum_30m": 250, "txn.geo_is_home": False, "f.failed_logins_30m": 0},
    )
    assert res.matched_rules == ["R-TIE-A", "R-TIE-B"]
    assert res.decision == "DECLINE"
    assert res.freeze is True
    assert res.reason_codes == ["FRAUD_RING", "OUT_SUM_30M"]
