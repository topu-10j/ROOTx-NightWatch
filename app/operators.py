from __future__ import annotations

import math
import unicodedata
from typing import Any

from app.contracts import FactValue


def _is_number(val: Any) -> bool:
    return (
        isinstance(val, (int, float))
        and not isinstance(val, bool)
        and not (isinstance(val, float) and math.isnan(val))
    )


def _strict_eq(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a is b
    if _is_number(a) and _is_number(b):
        return float(a) == float(b)
    if isinstance(a, str) and isinstance(b, str):
        return unicodedata.normalize("NFC", a) == unicodedata.normalize("NFC", b)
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


def eval_leaf(node: dict[str, Any], facts: dict[str, FactValue]) -> bool:
    op = node.get("op")

    if op == "is_missing":
        fact_name = _extract_fact_name(node)
        if not fact_name:
            return False
        return fact_name not in facts or facts[fact_name] is None

    if op in ("eq", "neq", "gt", "gte", "lt", "lte"):
        fact_name = _extract_fact_name(node)
        if not fact_name or fact_name not in facts or facts[fact_name] is None:
            return False
        lhs = facts[fact_name]
        rhs = _extract_target_value(node)

        if op == "eq":
            return _strict_eq(lhs, rhs)
        if op == "neq":
            return not _strict_eq(lhs, rhs)

        if not (_is_number(lhs) and _is_number(rhs)):
            return False

        if op == "gt":
            return float(lhs) > float(rhs)
        if op == "gte":
            return float(lhs) >= float(rhs)
        if op == "lt":
            return float(lhs) < float(rhs)
        if op == "lte":
            return float(lhs) <= float(rhs)

    if op in ("in", "not_in"):
        fact_name = _extract_fact_name(node)
        if not fact_name or fact_name not in facts or facts[fact_name] is None:
            return False
        lhs = facts[fact_name]
        values = node.get("values")
        if not isinstance(values, list):
            values = node.get("value", [])
        if not isinstance(values, list):
            return False
        matched = any(_strict_eq(lhs, item) for item in values)
        return matched if op == "in" else not matched

    if op == "contains_any":
        fact_name = _extract_fact_name(node)
        if not fact_name or fact_name not in facts or facts[fact_name] is None:
            return False
        lhs = facts[fact_name]
        if not isinstance(lhs, str):
            return False
        values = node.get("values")
        if not isinstance(values, list):
            values = node.get("value", [])
        if not isinstance(values, list) or not values:
            return False
        norm_lhs = _normalize_text(lhs)
        for item in values:
            if isinstance(item, str):
                if _normalize_text(item) in norm_lhs:
                    return True
        return False

    return False


def eval_ast(node: dict[str, Any], facts: dict[str, FactValue]) -> bool:
    op = node.get("op")
    if op == "all":
        clauses = node.get("clauses")
        if not isinstance(clauses, list):
            clauses = node.get("all", [])
        return all(eval_ast(child, facts) for child in clauses)
    if op == "any":
        clauses = node.get("clauses")
        if not isinstance(clauses, list):
            clauses = node.get("any", [])
        return any(eval_ast(child, facts) for child in clauses)
    if op == "not":
        child = node.get("child") if "child" in node else node.get("not")
        if child is None:
            return False
        return not eval_ast(child, facts)
    return eval_leaf(node, facts)
