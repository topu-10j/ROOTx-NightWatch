# Person 3 Test Results

## Local test environment
Python 3.13.5, pytest 9.0.2, pytest-cov.

- Local `python -m pytest -q`: 80 passed.
- Local `python -m compileall -q app tests`: passed.
- Local coverage: 87% total (aggregations 85%, registry 87%, features 90%).

## GitHub Actions — verified
Workflow: `.github/workflows/person3-tests.yml`

- Run: https://github.com/topu-10j/ROOTx-NightWatch/actions/runs/48553041421
- Branch: `musa`
- Commit tested: `d0ccc891a49caf0282d8337fee13437faa9c37fe`
- Result: **success**
- GitHub-hosted test result: **91 passed**
- GitHub-hosted coverage: **88% total**
- Python compile step: passed

Earlier CI attempts failed due test-fixture/expectation issues; those were corrected and the latest run above passed.
