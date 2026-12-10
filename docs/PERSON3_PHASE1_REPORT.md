# Person 3 — Phase 1 and Phase 2 Progress Report

## Ownership and scope
Person 3 owns only `app/feature_registry.py`, `app/aggregations.py`, `app/features.py`, and `tests/test_features.py`. The authorized CI workflow is `.github/workflows/person3-tests.yml`. No Person 1, 2 or 4 source file was edited, overwritten or deleted.

## Official feature audit
Audited against Night_Watch_Rule_Language.pdf, §1.6 and Keyword Table, printed pages 11–15. The independent contract test contains all 49 exact feature definitions and verifies event types, grouping path, window, aggregation, value path and current-event inclusion. Exactly six features include the current event:
- `f.agents_90m`
- `f.card_max_120m`
- `f.cp_senders_30m`
- `f.out_sum_30m_inc`
- `f.senders_15m`
- `f.senders_to_cp_60m`

## Test coverage added
- Independent 49-feature contract audit.
- One historical-event execution check for every registered feature.
- Group-key isolation check for every feature.
- Missing-current-group check for every feature.
- Every bounded feature: exact left edge included; one second before excluded.
- Existing current-event, threshold, missing/null, strict JSON equality, latest-value, whole-minute floor, and Night 0 P-03 regression tests retained.

## Latest verification
- Local: 85 passed; compileall passed; 87% total coverage.
- GitHub Actions run: https://github.com/topu-10j/ROOTx-NightWatch/actions/runs/48554677701
- Commit: `b7e5a698531b946500905c0c974ae1b08b180bb5`
- GitHub-hosted result: **96 passed**, **88% total coverage**, compile step passed.

## Integration pending
The inspected `musa` branch contains no `app/contracts.py` or real Person 1 HistoryReader module. The exact HistoryReader Protocol in the Execution Handbook is followed, and the tests use a fake reader. Person 1 must provide/publish the shared contract and reader implementation before integration tests can be completed. Person 2's compiler and Person 4's ledger are not required for this isolated feature-engine acceptance suite; full team integration later depends on their published modules.

## Commands
```bash
python -m pip install pytest pytest-cov
python -m compileall -q app tests
python -m pytest -q
python -m pytest --cov=app --cov-report=term-missing -q
```
