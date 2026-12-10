"""Internal AST validation boundary owned by Rishad."""

from .contracts import Condition


def validate_condition(node: object) -> Condition:
    """Return a structurally valid condition or raise CompilationError."""
    raise NotImplementedError
