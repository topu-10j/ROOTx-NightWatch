"""Event-field and built-in fact resolution owned by Topu."""

from .contracts import Event, Facts, SessionState


def resolve_facts(event: Event, state: SessionState, names: set[str]) -> Facts:
    """Resolve enabled rule references against pre-event state."""
    raise NotImplementedError
