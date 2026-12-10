from __future__ import annotations

import math
import unicodedata
from typing import Any

from app.contracts import FactValue


def _is_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and not (isinstance(val, float) and math.isnan(val))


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


def eval_leaf(node: dict[str, Any], facts: dict[str, FactValue]) -> bool:
    op = node.get("op")

    if op == "is_missing":
        fact_name = node["fact"]
        return fact_name not in facts or facts[fact_name] is None

    if op in ("eq", "neq", "gt", "gte", "lt", "lte"):
        fact_name = node["left"]["fact"]
        if fact_name not in facts or facts[fact_name] is None:
            return False
        lhs = facts[fact_name]
        rhs = node["right"]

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

    if op == "in":
        fact_name = node["fact"]
        if fact_name not in facts or facts[fact_name] is None:
            return False
        lhs = facts[fact_name]
        values = node.get("values", [])
        return any(_strict_eq(lhs, item) for item in values)

    if op == "contains_any":
        fact_name = node["fact"]
        if fact_name not in facts or facts[fact_name] is None:
            return False
        lhs = facts[fact_name]
        if not isinstance(lhs, str):
            return False
        norm_lhs = _normalize_text(lhs)
        values = node.get("values", [])
        for item in values:
            if isinstance(item, str) and _normalize_text(item) in norm_lhs:
                return True
        return False

    return False


def eval_ast(node: dict[str, Any], facts: dict[str, FactValue]) -> bool:
    op = node.get("op")
    if op == "all":
        clauses = node.get("clauses", [])
        return all(eval_ast(child, facts) for child in clauses)
    if op == "any":
        clauses = node.get("clauses", [])
        return any(eval_ast(child, facts) for child in clauses)
    if op == "not":
        child = node["child"]
        return not eval_ast(child, facts)
    return eval_leaf(node, facts)
