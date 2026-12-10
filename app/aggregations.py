"""Feature aggregation boundary owned by Musa."""

from collections.abc import Sequence

from .contracts import Event, FactValue
from .feature_registry import FeatureSpec


def aggregate(spec: FeatureSpec, event: Event, candidates: Sequence[Event]) -> FactValue:
    """Aggregate qualifying candidates in event order using the supplied feature spec."""
    raise NotImplementedError
