from __future__ import annotations

import math
import unicodedata
from typing import Any

from app.contracts import FactValue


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
    # NFC normalization plus Unicode-aware case folding; normalize again after folding.
    folded = unicodedata.normalize("NFC", val).casefold()
    return unicodedata.normalize("NFC", folded)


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


def eval_leaf(node: dict[str, Any], facts: dict[str, FactValue]) -> bool:
    op = node.get("op")

    if op == "is_missing":
        fact_name = _extract_fact_name(node)
        if not fact_name:
            return False
        return fact_name not in facts or facts[fact_name] is None

    if op in ("eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any"):
        fact_name = _extract_fact_name(node)
        if not fact_name or fact_name not in facts or facts[fact_name] is None:
            return False
        lhs = facts[fact_name]
    else:
        return False

    if op in ("eq", "neq"):
        eq = _strict_eq(lhs, _extract_target_value(node))
        return eq if op == "eq" else not eq

    if op in ("gt", "gte", "lt", "lte"):
        rhs = _extract_target_value(node)
        if not (_is_number(lhs) and _is_number(rhs)):
            return False
        if op == "gt":
            return lhs > rhs
        if op == "gte":
            return lhs >= rhs
        if op == "lt":
            return lhs < rhs
        return lhs <= rhs

    if op in ("in", "not_in"):
        values = _list_values(node)
        if not isinstance(values, list):
            return False
        matched = any(_strict_eq(lhs, item) for item in values)
        return matched if op == "in" else not matched

    # contains_any is defined only for a present string fact and a list of strings.
    if not isinstance(lhs, str):
        return False
    values = _list_values(node)
    if not isinstance(values, list) or not values:
        return False
    norm_lhs = _normalize_text(lhs)
    return any(
        isinstance(item, str) and _normalize_text(item) in norm_lhs
        for item in values
    )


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
