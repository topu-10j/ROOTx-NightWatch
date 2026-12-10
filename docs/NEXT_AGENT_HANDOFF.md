# ROOTx Night Watch — Person 3 Handoff

## Repository
https://github.com/topu-10j/ROOTx-NightWatch

## Branch
`musa`

## Owned files
- `app/feature_registry.py`
- `app/aggregations.py`
- `app/features.py`
- `tests/test_features.py`

## Completed
- 49 concrete official feature keys registered.
- Six current-event-inclusive features are explicitly listed and enforced.
- Generic aggregation helpers and HistoryReader-backed feature computation implemented.
- 80 local tests pass; compileall passes; 87% total coverage.
- Night 0 P-03 feature values reproduced in a regression test.
- GitHub Actions workflow added at `.github/workflows/person3-tests.yml`.

## Pending
1. Integrate against the real shared `app/contracts.py` and Person 1 HistoryReader when published.
2. Coordinate feature references with Person 2's compiler.
3. Run the complete team test suite and API-level Night 0 replay after integration.
4. Verify GitHub Actions execution; no hosted run/check was visible at last inspection.
5. Open a PR only after team coordination.

## Commands
```bash
python -m pip install pytest pytest-cov
python -m compileall -q app tests
python -m pytest -q
python -m pytest --cov=app --cov-report=term-missing -q
```

Do not modify Person 1/2/4 files without explicit team permission. Do not claim integration or hosted CI success until actually verified.
