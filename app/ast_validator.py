from __future__ import annotations

from typing import Any, Never, cast

from app.contracts import CompilationError, CompiledRule, CompiledRuleset, Condition


OFFICIAL_REASON_CODES = frozenset({
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
    "NONE",
})


def _validate_official_reason(reason: object, context: str) -> None:
    if not isinstance(reason, str) or reason not in OFFICIAL_REASON_CODES:
        raise CompilationError(f"Invalid or disallowed reason code in {context}: {reason!r}")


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


def validate_then_block(then: Any, *, context: str = "then") -> None:
    if not isinstance(then, dict):
        raise CompilationError("Rule 'then' block must be a dict")
    decision = then.get("decision")
    if not isinstance(decision, str) or decision not in ALLOWED_DECISIONS:
        raise CompilationError(f"Invalid rule decision: {decision!r}")
    freeze = then.get("freeze", False)
    if not isinstance(freeze, bool):
        raise CompilationError("Rule 'then.freeze' must be a boolean")
    _validate_official_reason(then.get("reason"), context)


def validate_compiled_rule(rule: CompiledRule, *, max_depth: int = MAX_AST_DEPTH) -> None:
    if not isinstance(rule, CompiledRule):
        raise CompilationError("Expected CompiledRule instance")
    if not isinstance(rule.id, str) or not rule.id.strip():
        raise CompilationError("CompiledRule missing valid 'id'")
    if isinstance(rule.priority, bool) or not isinstance(rule.priority, int):
        raise CompilationError(f"Rule {rule.id!r} has invalid 'priority'")
    if not isinstance(rule.enabled, bool):
        raise CompilationError(f"Rule {rule.id!r} has invalid 'enabled'")
    if not isinstance(rule.stop, bool):
        raise CompilationError(f"Rule {rule.id!r} has invalid 'stop'")
    validate_ast_node(rule.when, depth=0, max_depth=max_depth)
    validate_then_block(rule.then, context=f"rule {rule.id!r}")


def validate_ruleset(ruleset: CompiledRuleset, *, max_depth: int = MAX_AST_DEPTH) -> CompiledRuleset:
    if not isinstance(ruleset, CompiledRuleset):
        raise CompilationError("Expected CompiledRuleset instance")
    if not isinstance(ruleset.version, str) or not ruleset.version.strip():
        raise CompilationError("Ruleset 'version' must be a non-empty string")
    if not isinstance(ruleset.default, dict):
        raise CompilationError("Ruleset 'default' must be a dict")
    validate_then_block(ruleset.default, context="default")
    if not isinstance(ruleset.rules, list):
        raise CompilationError("Ruleset 'rules' must be a list")

    for rule in ruleset.rules:
        validate_compiled_rule(rule, max_depth=max_depth)
    return ruleset


def _reject_condition_mutation(*args: Any, **kwargs: Any) -> Never:
    raise TypeError("Validated conditions are read-only")


class _ConditionDict(dict):
    __setitem__ = __delitem__ = __ior__ = clear = pop = popitem = setdefault = update = _reject_condition_mutation


class _ConditionList(list):
    __setitem__ = __delitem__ = __iadd__ = __imul__ = _reject_condition_mutation
    append = clear = extend = insert = pop = remove = reverse = sort = _reject_condition_mutation


def _canonical_condition(node: dict[str, Any]) -> _ConditionDict:
    op = node.get("op")
    for group in ("all", "any"):
        if group in node or op == group:
            children = node[group] if group in node else node["clauses"]
            return _ConditionDict({group: _ConditionList(_canonical_condition(child) for child in children)})
    if "not" in node or op == "not":
        child = node["not"] if "not" in node else node["child"]
        return _ConditionDict({"not": _canonical_condition(child)})

    fact = node.get("fact")
    if not isinstance(fact, str) or not fact.strip():
        fact = node["left"]["fact"]
    if op in MEMBERSHIP_OPS:
        value = _ConditionList(_get_values_list(node))
    elif op == "is_missing":
        value = None
    else:
        _, value = _get_comparison_rhs(node)
    return _ConditionDict(fact=fact, op=op, value=value)


def validate_condition(node: object) -> Condition:
    """Return a read-only condition in the shared dict/list AST format."""
    validate_ast_node(node)
    return cast(Condition, _canonical_condition(cast(dict[str, Any], node)))
