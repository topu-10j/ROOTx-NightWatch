# Person 3 — Historical Feature Computation

## Ownership
Person 3 owns only `app/feature_registry.py`, `app/aggregations.py`, `app/features.py`, and `tests/test_features.py`. The implementation is deterministic and read-only. It does not own persistence, history indexing, HTTP endpoints, rule parsing, or ledger behavior.

## Public API
```python
compute_feature(name: str, event: Event, history: HistoryReader) -> FactValue
compute_features(names: set[str], event: Event, history: HistoryReader) -> dict[str, FactValue]
```
Unknown feature names and missing current grouping keys resolve to `None`.

## Implementation
- Declarative immutable FeatureSpec registry for all 49 published concrete feature keys.
- Generic count, sum, max, distinct, latest and minutes-since aggregations.
- Dotted path resolution, strict JSON type equality, ISO timestamp parsing and inclusive time windows.
- Current event is locally added only for the six official inclusive features.
- Latest-value features do not fall back when the latest event lacks the requested value.
- Numeric sum/max skips missing, null and boolean amounts.
- No event/history mutation.

## Integration status
The module follows the handbook's HistoryReader query/by_seq protocol. The inspected `musa` branch did not contain the shared `app/contracts.py` or Person 1's real HistoryReader. Real shared-contract integration and the full team suite remain pending.
