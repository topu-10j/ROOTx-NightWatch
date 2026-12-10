# ROOTx Night Watch — Person 3 Phase 1 Report

## Ownership
Person 3 owns only `app/feature_registry.py`, `app/aggregations.py`, `app/features.py`, and `tests/test_features.py`. This work does not replace the shared HistoryReader or edit another member's module.

## Official feature audit
Checked against `Night_Watch_Rule_Language.pdf`, Section 1.6 and the feature table, pages 11–15. The registry has 49 concrete keys:

`card_30m`, `card_cnt_5m`, `card_count_10m`, `card_max_120m`, `card_max_30m`, `card_txn_15m`, `agents_90m`, `bills_20m`, `cash_count_60m`, `cash_max_45m`, `cashouts_10m`, `cp_senders_30m`, `payers_60m`, `senders_15m`, `senders_to_cp_60m`, `cust_amt_60m`, `dev_big_60m`, `dev_fail_30m`, `dev_people_60m`, `devices_60m`, `failed_25m`, `failed_logins_20m`, `failed_logins_30m`, `failed_logins_45m`, `failed_logins_60m`, `last_memo`, `last_out_memo`, `last_reset_method`, `new_device`, `mins_since_device_change`, `mins_since_fail`, `mins_since_login`, `mins_since_out`, `mins_since_reset`, `mins_since_sim_swap`, `out_cnt_60m`, `out_count_10m`, `out_count_15m`, `out_count_20m`, `out_count_25m`, `out_count_30m`, `out_new_sum_90m`, `out_sum_30m_inc`, `out_sum_15m`, `out_sum_30m`, `out_sum_60m`, `out_sum_90m`, `small_card_10m`, `tr_max_60m`.

Only these six include the current event if it qualifies: `f.agents_90m`, `f.card_max_120m`, `f.cp_senders_30m`, `f.out_sum_30m_inc`, `f.senders_15m`, `f.senders_to_cp_60m`.

## Implemented
- Declarative immutable FeatureSpec registry.
- Generic count, sum, max, distinct, latest and minutes-since aggregation.
- Dotted path lookup, strict JSON type comparison, timestamp parsing and inclusive windows.
- HistoryReader-backed single-feature API and batch helper.
- Correct missing/null handling for `counterparty.first_seen` in `out_new_sum_90m`.
- Read-only computation and no mutation of event/history.

## Local verification
- `python -m pytest -q`: 80 passed.
- `python -m compileall -q app tests`: passed.
- pytest-cov: 87% total (aggregations 85%, registry 87%, features 90%).
- Night 0 P-03 feature values reproduced in a dedicated test: `mins_since_sim_swap=15`, `out_count_10m=0`, `failed_logins_45m=2`.

## GitHub CI status
Workflow: `.github/workflows/person3-tests.yml`. The branch's Actions run list returned zero runs and the commit status API returned no checks at verification time. The workflow endpoint returned 404. Therefore GitHub-hosted execution is pending; local tests must not be represented as a GitHub Actions pass.

## Integration pending
The inspected `musa` branch does not contain `app/contracts.py` or Person 1's real HistoryReader. Real shared-contract integration, full team suite, and API-level Night 0 replay must happen after those files are available. No Person 1/2/4 source files were edited.

## Next commands
```bash
python -m pip install pytest pytest-cov
python -m compileall -q app tests
python -m pytest -q
python -m pytest --cov=app --cov-report=term-missing -q
```
