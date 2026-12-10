from __future__ import annotations

from app.contracts import CompiledRule, CompiledRuleset
from app.operators import eval_ast
from app.rule_engine import evaluate, referenced_facts


def leaf(fact: str, op: str, value=None):
    return {"fact": fact, "op": op, "value": value}


def rule(rule_id, priority, when, decision="APPROVE", reason="NONE", freeze=False, stop=False, enabled=True):
    return CompiledRule(
        id=rule_id,
        priority=priority,
        enabled=enabled,
        when=when,
        then={"decision": decision, "reason": reason, "freeze": freeze},
        stop=stop,
    )


def ruleset(*rules):
    return CompiledRuleset(
        version="test-v1",
        default={"decision": "APPROVE", "reason": "NONE"},
        rules=list(rules),
    )


def test_official_ast_shapes_and_nested_fact_references():
    condition = {
        "all": [
            leaf("account.balance", "gte", 100),
            {
                "any": [
                    leaf("event.rail", "eq", "NPSB"),
                    {"not": leaf("counterparty.confirmed_fraud", "eq", True)},
                ]
            },
        ]
    }
    assert eval_ast(condition, {
        "account.balance": 100,
        "event.rail": "BEFTN",
        "counterparty.confirmed_fraud": False,
    })
    rs = ruleset(rule("nested", 1, condition))
    assert referenced_facts(rs) == {
        "account.balance", "event.rail", "counterparty.confirmed_fraud"
    }


def test_referenced_facts_include_rules_after_stop_and_skip_disabled():
    rs = ruleset(
        rule("stop-first", 1, leaf("f.first", "eq", True), decision="DECLINE", stop=True),
        rule("after-stop", 2, {"not": leaf("f.after", "is_missing", None)}, decision="HOLD"),
        rule("disabled", 0, leaf("f.disabled", "eq", True), enabled=False),
    )
    assert referenced_facts(rs) == {"f.first", "f.after"}
    result = evaluate(rs, {"f.first": True, "f.after": True, "f.disabled": True, "extra": 1})
    assert result.matched_rules == ["stop-first"]
    assert result.facts == {"f.first": True, "f.after": True}


def test_missing_null_and_neq_are_strict():
    assert eval_ast(leaf("x", "is_missing", None), {})
    assert eval_ast(leaf("x", "is_missing", None), {"x": None})
    assert not eval_ast(leaf("x", "is_missing", None), {"x": 0})
    assert not eval_ast(leaf("x", "eq", None), {})
    assert not eval_ast(leaf("x", "neq", 1), {})
    assert not eval_ast(leaf("x", "neq", 1), {"x": None})
    assert not eval_ast(leaf("x", "eq", 1), {"x": True})
    assert not eval_ast(leaf("x", "eq", 1), {"x": "1"})


def test_integer_comparisons_remain_exact_above_float_precision():
    boundary = 2**53
    assert eval_ast(leaf("x", "gt", boundary), {"x": boundary + 1})
    assert not eval_ast(leaf("x", "eq", boundary), {"x": boundary + 1})
    assert eval_ast(leaf("x", "gte", boundary + 1), {"x": boundary + 1})
    assert not eval_ast(leaf("x", "gt", 0), {"x": True})


def test_equality_is_case_sensitive_but_contains_any_is_unicode_normalized():
    assert not eval_ast(leaf("name", "eq", "MUSA"), {"name": "musa"})
    assert eval_ast(
        {"fact": "memo", "op": "contains_any", "value": ["CAF\u00c9"]},
        {"memo": "order: cafe\u0301"},
    )
    assert eval_ast(
        {"fact": "memo", "op": "contains_any", "value": ["STRASSE"]},
        {"memo": "Die Straße"},
    )
    assert not eval_ast(
        {"fact": "memo", "op": "contains_any", "value": ["fraud"]},
        {},
    )


def test_priority_stop_precedence_reason_dedup_and_freeze():
    rs = ruleset(
        rule("z-hold", 10, leaf("a", "eq", True), decision="HOLD", reason="SHARED"),
        rule("a-decline", 20, leaf("b", "eq", True), decision="DECLINE", reason="SHARED", freeze=True),
        rule("after-stop", 30, leaf("c", "eq", True), decision="APPROVE", reason="LATE", stop=True),
        rule("never", 40, leaf("d", "eq", True), decision="DECLINE", reason="OTHER", freeze=True),
    )
    result = evaluate(rs, {"a": True, "b": True, "c": True, "d": True})
    assert result.matched_rules == ["z-hold", "a-decline", "after-stop"]
    assert result.decision == "DECLINE"
    assert result.reason_codes == ["SHARED", "LATE"]
    assert result.freeze is True


def test_equal_priority_is_stable_by_rule_id_and_non_decline_does_not_freeze():
    rs = ruleset(
        rule("z-rule", 5, leaf("z", "eq", True), decision="DECLINE", freeze=True),
        rule("a-rule", 5, leaf("a", "eq", True), decision="HOLD", freeze=True),
    )
    result = evaluate(rs, {"a": True, "z": True})
    assert result.matched_rules == ["a-rule", "z-rule"]
    assert result.decision == "DECLINE"
    assert result.freeze is True


def test_default_result_when_no_rule_matches():
    result = evaluate(ruleset(rule("no-match", 1, leaf("x", "eq", 1))), {"x": 2})
    assert result.decision == "APPROVE"
    assert result.reason_codes == ["NONE"]
    assert result.matched_rules == []
    assert result.freeze is False
