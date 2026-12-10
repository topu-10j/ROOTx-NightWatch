from __future__ import annotations

OFFICIAL_REASON_CODES = {
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
    "NONE",
}


def _validate_official_reason(reason: object, context: str) -> None:
    if not isinstance(reason, str) or reason not in OFFICIAL_REASON_CODES:
        from app.contracts import CompilationError
        raise CompilationError(f"Invalid or disallowed reason code in {context}: {reason!r}")


from typing import Any

from app.contracts import CompilationError, CompiledRule, CompiledRuleset


MAX_AST_DEPTH = 16
COMPARISON_OPS = frozenset({"eq", "neq", "gt", "gte", "lt", "lte"})
MEMBERSHIP_OPS = frozenset({"in", "not_in", "contains_any"})
LOGICAL_GROUP_OPS = frozenset({"all", "any"})
ALLOWED_DECISIONS = frozenset({"DECLINE", "HOLD", "APPROVE"})


def _is_valid_scalar_literal(val: Any) -> bool:
    return val is None or isinstance(val, (bool, int, float, str))


def _has_fact(node: dict[str, Any]) -> bool:
    fact = node.get("fact")
    if isinstance(fact, str) and fact.strip():
        return True
    left = node.get("left")
    return isinstance(left, dict) and isinstance(left.get("fact"), str) and bool(left["fact"].strip())


def _get_values_list(node: dict[str, Any]) -> Any:
    if "values" in node:
        return node.get("values")
    return node.get("value")


def _get_comparison_rhs(node: dict[str, Any]) -> tuple[bool, Any]:
    if "value" in node:
        return True, node.get("value")
    if "right" in node:
        return True, node.get("right")
    return False, None


def validate_ast_node(node: Any, *, depth: int = 0, max_depth: int = MAX_AST_DEPTH) -> None:
    if depth > max_depth:
        raise CompilationError(f"AST exceeds maximum allowed depth ({max_depth})")

    if not isinstance(node, dict):
        raise CompilationError("AST node must be a dict")

    for key in ("all", "any"):
        if key in node:
            clauses = node[key]
            if not isinstance(clauses, list):
                raise CompilationError(f"Operator {key!r} requires a list")
            for child in clauses:
                validate_ast_node(child, depth=depth + 1, max_depth=max_depth)
            return
    if "not" in node:
        validate_ast_node(node["not"], depth=depth + 1, max_depth=max_depth)
        return

    op = node.get("op")
    if not isinstance(op, str) or not op:
        raise CompilationError("AST node missing valid string 'op'")

    if op in LOGICAL_GROUP_OPS:
        clauses = node.get("clauses") if "clauses" in node else node.get(op)
        if not isinstance(clauses, list):
            raise CompilationError(f"Operator {op!r} requires a 'clauses' list")
        for child in clauses:
            validate_ast_node(child, depth=depth + 1, max_depth=max_depth)
        return

    if op == "not":
        child = node.get("child") if "child" in node else node.get("not")
        if child is None:
            raise CompilationError("Operator 'not' requires a 'child' node")
        validate_ast_node(child, depth=depth + 1, max_depth=max_depth)
        return

    if op == "is_missing":
        if not _has_fact(node):
            raise CompilationError("Operator 'is_missing' requires a non-empty 'fact' string")
        return

    if op in MEMBERSHIP_OPS:
        if not _has_fact(node):
            raise CompilationError(f"Operator {op!r} requires a non-empty 'fact' string")
        values = _get_values_list(node)
        if not isinstance(values, list) or not all(_is_valid_scalar_literal(v) for v in values):
            raise CompilationError(f"Operator {op!r} requires a list of scalar literals")
        return

    if op in COMPARISON_OPS:
        if not _has_fact(node):
            raise CompilationError(f"Operator {op!r} requires a non-empty 'fact'")
        has_rhs, rhs = _get_comparison_rhs(node)
        if not has_rhs or not _is_valid_scalar_literal(rhs):
            raise CompilationError(f"Operator {op!r} requires a valid scalar literal")
        return

    raise CompilationError(f"Unsupported AST operator: {op!r}")


def validate_then_block(then: Any) -> None:
    if not isinstance(then, dict):
        raise CompilationError("Rule 'then' block must be a dict")
    decision = then.get("decision")
    if not isinstance(decision, str) or decision not in ALLOWED_DECISIONS:
        raise CompilationError(f"Invalid rule decision: {decision!r}")
    freeze = then.get("freeze", False)
    if not isinstance(freeze, bool):
        raise CompilationError("Rule 'then.freeze' must be a boolean")
    reason = then.get("reason")
    if reason is not None and (not isinstance(reason, str) or not reason.strip()):
        raise CompilationError("Rule 'then.reason' must be a non-empty string if provided")


def validate_compiled_rule(rule: CompiledRule, *, max_depth: int = MAX_AST_DEPTH) -> None:
    if not isinstance(rule.id, str) or not rule.id.strip():
        raise CompilationError("CompiledRule missing valid 'id'")
    if isinstance(rule.priority, bool) or not isinstance(rule.priority, int):
        raise CompilationError(f"Rule {rule.id!r} has invalid 'priority'")
    if not isinstance(rule.enabled, bool):
        raise CompilationError(f"Rule {rule.id!r} has invalid 'enabled'")
    if not isinstance(rule.stop, bool):
        raise CompilationError(f"Rule {rule.id!r} has invalid 'stop'")
    validate_ast_node(rule.when, depth=0, max_depth=max_depth)
    validate_then_block(rule.then)


def validate_ruleset(ruleset: CompiledRuleset, *, max_depth: int = MAX_AST_DEPTH) -> CompiledRuleset:
    if isinstance(ruleset, dict):
        default_blk = ruleset.get("default")
        if isinstance(default_blk, dict) and "reason" in default_blk:
            _validate_official_reason(default_blk.get("reason"), "default")
        for idx, rule in enumerate(ruleset.get("rules") or []):
            if isinstance(rule, dict) and isinstance(rule.get("then"), dict) and "reason" in rule["then"]:
                _validate_official_reason(rule["then"].get("reason"), f"rules[{idx}].then")
    if not isinstance(ruleset, CompiledRuleset):
        raise CompilationError("Expected CompiledRuleset instance")
    if not isinstance(ruleset.version, str) or not ruleset.version.strip():
        raise CompilationError("Ruleset 'version' must be a non-empty string")
    if not isinstance(ruleset.default, dict):
        raise CompilationError("Ruleset 'default' must be a dict")
    if not isinstance(ruleset.rules, list):
        raise CompilationError("Ruleset 'rules' must be a list")

    for rule in ruleset.rules:
        validate_compiled_rule(rule, max_depth=max_depth)
    return ruleset


from types import MappingProxyType as _MappingProxyType


def _freeze_ast_value(val: object) -> object:
    if isinstance(val, dict):
        return _MappingProxyType({k: _freeze_ast_value(v) for k, v in val.items()})
    if isinstance(val, list):
        return tuple(_freeze_ast_value(item) for item in val)
    return val


def validate_condition(node: object) -> object:
    """Validate a condition AST node and return a frozen representation."""
    from app.contracts import CompilationError

    if node is None:
        return _MappingProxyType({})
    if not isinstance(node, dict):
        raise CompilationError(f"Condition node must be a dict, got {type(node).__name__}")

    if "all" in node:
        children = node["all"]
        if not isinstance(children, list):
            raise CompilationError("'all' condition must be a list")
        frozen_children = tuple(validate_condition(child) for child in children)
        return _MappingProxyType({"all": frozen_children})

    if "any" in node:
        children = node["any"]
        if not isinstance(children, list):
            raise CompilationError("'any' condition must be a list")
        frozen_children = tuple(validate_condition(child) for child in children)
        return _MappingProxyType({"any": frozen_children})

    if "not" in node:
        inner = validate_condition(node["not"])
        return _MappingProxyType({"not": inner})

    fact = node.get("fact")
    op = node.get("op")
    if not isinstance(fact, str) or not fact.strip():
        raise CompilationError(f"Condition leaf missing valid 'fact': {fact!r}")
    if not isinstance(op, str) or not op.strip():
        raise CompilationError(f"Condition leaf missing valid 'op': {op!r}")

    frozen_leaf = {k: _freeze_ast_value(v) for k, v in node.items()}
    return _MappingProxyType(frozen_leaf)

