"""Strict rule operator boundary owned by Rishad."""

from .contracts import FactValue, JsonValue, Operator


def compare(op: Operator, fact: FactValue, value: JsonValue) -> bool:
    """Compare a resolved fact and a JSON literal according to Rule Language §1.4."""
    raise NotImplementedError
