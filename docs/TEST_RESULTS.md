# Person 3 Test Results

Environment: Python 3.13.5, pytest 9.0.2, pytest-cov.

Commands:
```bash
python -m compileall -q app tests
python -m pytest -q
python -m pytest --cov=app --cov-report=term-missing -q
```

Latest local results:
- 80 tests passed.
- compileall passed.
- 87% total coverage: aggregations 85%, feature_registry 87%, features 90%.

The tests include a Night 0 P-03 regression: `f.mins_since_sim_swap=15`, `f.out_count_10m=0`, and `f.failed_logins_45m=2`.

GitHub Actions workflow was committed, but the Actions run list returned zero runs and no commit status checks were available at the time of verification. GitHub-hosted execution is not yet confirmed; local success is not a hosted CI pass.
