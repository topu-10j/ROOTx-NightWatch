from __future__ import annotations

from typing import Any

from app.ast_validator import validate_ruleset
from app.contracts import CompiledRule, CompiledRuleset, FactValue, RuleResult
from app.operators import eval_ast


_SEVERITY_RANK: dict[str, int] = {
    "DECLINE": 3,
    "HOLD": 2,
    "APPROVE": 1,
}


def _collect_node_facts(node: Any, out: set[str]) -> None:
    if not isinstance(node, dict):
        return
    op = node.get("op")
    if op in ("all", "any"):
        clauses = node.get("clauses")
        if not isinstance(clauses, list):
            clauses = node.get(op, [])
        for child in clauses:
            _collect_node_facts(child, out)
    elif op == "not":
        child = node.get("child") if "child" in node else node.get("not")
        _collect_node_facts(child, out)
    elif op in ("is_missing", "in", "not_in", "contains_any"):
        fact = node.get("fact")
        if isinstance(fact, str) and fact:
            out.add(fact)
    elif op in ("eq", "neq", "gt", "gte", "lt", "lte"):
        fact = node.get("fact")
        if isinstance(fact, str) and fact:
            out.add(fact)
        left = node.get("left")
        if isinstance(left, dict) and isinstance(left.get("fact"), str) and left["fact"]:
            out.add(left["fact"])


def referenced_facts(rules: CompiledRuleset) -> set[str]:
    refs: set[str] = set()
    for rule in rules.rules:
        if rule.enabled:
            _collect_node_facts(rule.when, refs)
    return refs


def aggregate_matched_decisions(
    matched: list[CompiledRule],
    default: dict[str, Any],
) -> tuple[str, list[str], bool]:
    """Provisional decision aggregator (DECLINE > HOLD > APPROVE, first-seen reasons)."""
    if not matched:
        default_decision = str(default.get("decision", "APPROVE"))
        default_reason = default.get("reason")
        reasons = [str(default_reason)] if default_reason else []
        return default_decision, reasons, False

    best_decision = max(
        (str(r.then.get("decision", "APPROVE")) for r in matched),
        key=lambda d: _SEVERITY_RANK.get(d, 0),
    )

    reasons: list[str] = []
    seen_reasons: set[str] = set()
    freeze = False

    for rule in matched:
        dec = str(rule.then.get("decision", "APPROVE"))
        r_freeze = bool(rule.then.get("freeze", False))
        if dec == "DECLINE" and r_freeze:
            freeze = True
        reason = rule.then.get("reason")
        if isinstance(reason, str) and reason and reason not in seen_reasons:
            seen_reasons.add(reason)
            reasons.append(reason)

    return best_decision, reasons, freeze


def evaluate(rules: CompiledRuleset, facts: dict[str, FactValue]) -> RuleResult:
    validate_ruleset(rules)

    all_enabled_refs = referenced_facts(rules)
    filtered_facts: dict[str, FactValue] = {
        k: v
        for k, v in facts.items()
        if k in all_enabled_refs and not k.startswith("event.")
    }

    ordered_rules = sorted(
        (r for r in rules.rules if r.enabled),
        key=lambda r: (r.priority, r.id),
    )

    matched_rules: list[str] = []
    matched_rule_objs: list[CompiledRule] = []

    for rule in ordered_rules:
        if eval_ast(rule.when, facts):
            matched_rules.append(rule.id)
            matched_rule_objs.append(rule)
            if rule.stop:
                break

    decision, reason_codes, freeze = aggregate_matched_decisions(matched_rule_objs, rules.default)

    return RuleResult(
        decision=decision,
        reason_codes=reason_codes,
        matched_rules=matched_rules,
        freeze=freeze,
        facts=filtered_facts,
    )
