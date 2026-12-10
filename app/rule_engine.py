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

    # Official Rule Language group shapes.
    if "all" in node or "any" in node:
        for child in node.get("all", node.get("any", [])):
            _collect_node_facts(child, out)
        return
    if "not" in node:
        _collect_node_facts(node["not"], out)
        return

    # Retain support for the older tagged AST representation.
    op = node.get("op")
    if op in ("all", "any"):
        clauses = node.get("clauses", node.get(op, []))
        if isinstance(clauses, list):
            for child in clauses:
                _collect_node_facts(child, out)
        return
    if op == "not":
        _collect_node_facts(node.get("child", node.get("not")), out)
        return

    fact = node.get("fact")
    if isinstance(fact, str) and fact:
        out.add(fact)
        return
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
    """Aggregate matched outcomes: DECLINE > HOLD > APPROVE, first-seen reasons."""
    if not matched:
        default_decision = str(default.get("decision", "APPROVE"))
        default_reason = default.get("reason")
        reasons = [str(default_reason)] if default_reason else []
        return default_decision, reasons, False

    best_decision = max(
        (str(rule.then.get("decision", "APPROVE")) for rule in matched),
        key=lambda decision: _SEVERITY_RANK.get(decision, 0),
    )

    reasons: list[str] = []
    seen_reasons: set[str] = set()
    freeze = False

    for rule in matched:
        decision = str(rule.then.get("decision", "APPROVE"))
        if decision == "DECLINE" and rule.then.get("freeze", False) is True:
            freeze = True
        reason = rule.then.get("reason")
        if isinstance(reason, str) and reason and reason not in seen_reasons:
            seen_reasons.add(reason)
            reasons.append(reason)

    return best_decision, reasons, freeze


def evaluate(rules: CompiledRuleset, facts: dict[str, FactValue]) -> RuleResult:
    validate_ruleset(rules)

    # Collect references from every enabled rule before applying stop semantics.
    all_enabled_refs = referenced_facts(rules)
    filtered_facts: dict[str, FactValue] = {
        key: value
        for key, value in facts.items()
        if key in all_enabled_refs and not key.startswith("event.")
    }

    ordered_rules = sorted(
        (rule for rule in rules.rules if rule.enabled),
        key=lambda rule: (rule.priority, rule.id),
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
