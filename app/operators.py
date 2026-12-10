from __future__ import annotations

import math
import unicodedata
from typing import Any

from app.contracts import FactValue, JsonValue, Operator


def _is_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_number(val: Any) -> bool:
    return _is_int(val) or (isinstance(val, float) and not math.isnan(val))


def _strict_eq(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a is b
    if _is_number(a) and _is_number(b):
        # Python compares int/float without coercing the integer to a float first.
        return a == b
    return type(a) is type(b) and a == b


def _normalize_text(val: str) -> str:
    return unicodedata.normalize("NFC", val).lower()


def _extract_fact_name(node: dict[str, Any]) -> str | None:
    fact = node.get("fact")
    if isinstance(fact, str) and fact:
        return fact
    left = node.get("left")
    if isinstance(left, dict) and isinstance(left.get("fact"), str) and left["fact"]:
        return left["fact"]
    return None


def _extract_target_value(node: dict[str, Any]) -> Any:
    if "value" in node:
        return node.get("value")
    return node.get("right")


def _list_values(node: dict[str, Any]) -> Any:
    values = node.get("values")
    if not isinstance(values, list):
        values = node.get("value", [])
    return values


def compare(op: Operator, fact: FactValue, value: JsonValue) -> bool:
    """Apply a Rule Language operator to a resolved fact and its operand."""
    if op == "is_missing":
        return fact is None
    if fact is None:
        return False

    if op == "eq":
        return _strict_eq(fact, value)
    if op == "neq":
        if type(fact) is not type(value) and not (_is_number(fact) and _is_number(value)):
            return False
        return not _strict_eq(fact, value)

    if op in ("gt", "gte", "lt", "lte"):
        if not (_is_number(fact) and _is_number(value)):
            return False
        if op == "gt":
            return fact > value
        if op == "gte":
            return fact >= value
        if op == "lt":
            return fact < value
        return fact <= value

    if op in ("in", "not_in"):
        if not isinstance(value, list):
            return False
        matched = any(_strict_eq(fact, item) for item in value)
        return matched if op == "in" else not matched

    if op != "contains_any" or not isinstance(fact, str) or not isinstance(value, list):
        return False
    normalized = _normalize_text(fact)
    return any(isinstance(item, str) and _normalize_text(item) in normalized for item in value)


def eval_leaf(node: dict[str, Any], facts: dict[str, FactValue]) -> bool:
    fact_name = _extract_fact_name(node)
    if fact_name is None:
        return False
    op = node.get("op")
    if op in ("in", "not_in", "contains_any"):
        value = _list_values(node)
    else:
        value = _extract_target_value(node)
    return compare(op, facts.get(fact_name), value)


def eval_ast(node: dict[str, Any], facts: dict[str, FactValue]) -> bool:
    # Official Rule Language shapes: {"all": [...]}, {"any": [...]}, {"not": cond}.
    # Legacy operator/clauses shapes remain accepted for existing compiled rules.
    if "all" in node or node.get("op") == "all":
        clauses = node.get("all", node.get("clauses", []))
        return isinstance(clauses, list) and all(eval_ast(child, facts) for child in clauses)
    if "any" in node or node.get("op") == "any":
        clauses = node.get("any", node.get("clauses", []))
        return isinstance(clauses, list) and any(eval_ast(child, facts) for child in clauses)
    if "not" in node or node.get("op") == "not":
        child = node["not"] if "not" in node else node.get("child")
        if not isinstance(child, dict):
            return False
        return not eval_ast(child, facts)
    return eval_leaf(node, facts)
