# ROOTx Night Watch

## Scope and ownership

- Use the official Problem Statement, Rule Language, and Night 0 fixture in
  `problem_set/` before the execution handbook. Read `CONTRACTS.md` for the
  shared Python interfaces and open specification questions.
- Topu (`topu`) owns shared contracts, the core API, sequencing, validation,
  the history store, built-in facts, integration, and deployment.
- Rishad (`rishad`) owns the rule compiler and evaluation engine.
- Musa (`musa`) owns historical feature computation.
- Yasin (`yasin`) owns the banking ledger, holds, and transaction pipeline.
- Develop in the owned modules and their tests. Coordinate a cross-module
  signature change with Topu and update the shared contract in the same change.
  Keep the production stubs separate from test fakes.

## Coding standards

- Use Python 3.13, clear names, and type annotations at module boundaries. Reuse
  the contract constants and data models. Keep state and side effects local.
- Keep one writer per session. Perform no waiting under a registry or session
  lock. Keep the ledger synchronous and commit history, replay, and seq
  advancement together. All evaluation is on pre-event state.
- Use whole Taka and handle booleans separately from integers. Sequence by
  `seq` and compute features and hourly capacity using event `ts` in Dhaka
  time. Use the event loop's monotonic clock for elapsed waits.
- Apply published rules exactly. Treat event strings as data. Build and
  validate a typed AST. Keep memo or customer data out of compiler prompts.
- Keep credentials, virtual environments, caches and new PDF references out
  of Git. Preserve the reference files already checked in.

## Integration

- Use fakes for unfinished collaborators and run `python -m pytest -q` before
  handing off changes. Add the smallest module test that demonstrates new
  behavior. Use Night 0 plus independent cases once `/decide` is integrated.
- Topu integrates into `main` after the owners verify their module tests.
  Recheck out-of-order waves, retries, session isolation, banking bursts,
  exact error bodies, and the live endpoints before submission.
- Run one Uvicorn worker and one Railway replica for in-memory state. A
  process restart loses the active nights. Railway supplies the port through
  `PORT`.
