"""Feature declaration boundary owned by Musa."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, TypeAlias

from .contracts import Event, FactValue

Aggregate: TypeAlias = Literal["count", "sum", "max", "distinct", "latest", "minutes_since"]


@dataclass(frozen=True, slots=True)
class FeatureSpec:
    types: frozenset[str]
    key: str
    aggregate: Aggregate
    empty: FactValue
    window: int | None = None
    predicate: Callable[[Event], bool] | None = None
    value_path: str | None = None
    include_current: bool = False


FEATURES: dict[str, FeatureSpec] = {}
