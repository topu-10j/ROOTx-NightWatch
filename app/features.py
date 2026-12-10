"""Historical feature boundary owned by Musa."""

from .contracts import Event, FactValue, HistoryReader


def compute_feature(name: str, event: Event, history: HistoryReader) -> FactValue:
    """Compute one keyword from a read-only view of earlier events."""
    raise NotImplementedError
