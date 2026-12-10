# Night Watch shared contracts

The official Problem Statement (PS), Rule Language (RL), and Night 0 fixture in
`problem_set/` take precedence over the execution handbook. Phase 1 supplies
the types in `app/contracts.py`, importable module interfaces, and the live
`GET /health` route. The decision endpoint will be wired in integration.

## Module ownership

| Branch | Owner | Modules |
| --- | --- | --- |
| `topu` | Topu, core and integration | `contracts`, `main`, `validation`, `session`, `sequencer`, `history`, `builtin_facts`, deployment and shared tests |
| `rishad` | Rishad, rules | `compiler`, `ast_validator`, `operators`, `rule_engine` |
| `musa` | Musa, historical feature computation | `feature_registry`, `aggregations`, `features` |
| `yasin` | Yasin, banking ledger, holds, and transaction pipeline | `ledger`, `holds`, `pipeline` |

Python modules are under `app/`. Topu coordinates changes to shared interfaces
and the common test fixture.

## Wire types and validation

- `WireEvent` specifies all 15 payload shapes using TypedDicts. `Event` is the
  validated JSON dict passed across modules. Treat it and its nested values as
  read-only. Keep timestamps and dates as wire strings in events. Parse them
  to aware datetimes or dates at the point of use.
- `validation.parse_event(body: bytes) -> ValidatedDelivery` returns the original
  JSON object and the event shaped for processing. The processing view excludes
  fields outside the schema for that event type. `validate_accounts(event,
  config) -> None` checks session account membership. Validation and session
  lookup precede sequencing. Reject invalid events without recording them.
  Follow PS §7 for enums, integer amounts, whole-second `+06:00` timestamps,
  the optional nullable memo, and the required nullable `first_seen`.
  RL §1.2 guarantees well-formed incoming rulesets. The compiler validates
  the AST it produces.
- `Response` pairs HTTP status with `AckResponse`, `MoneyResponse`, or
  `ErrorResponse`. The only Phase 1 route returns HTTP 200 with
  `{"status":"ok"}`. Use exact uppercase wire names for decisions and codes.

| Status | Body or error code |
| --- | --- |
| 200 | ACK body for non-money events, money response for money events |
| 400 | `MALFORMED_JSON`, `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT` |
| 409 | `PAYLOAD_MISMATCH`, `STALE_SEQ` |
| 422 | `COMPILATION_FAILED` on an otherwise valid ruleset control event |

The ACK body is `{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}`.
Each error body has one key, `error`, whose value is the listed code.

## Collaborator interfaces

| Module | Signature | Contract |
| --- | --- | --- |
| `compiler` | `async compile_ruleset(raw: RawRuleset) -> CompiledRuleset` | Compile enabled rules as a unit. Raise `CompilationError` on failure. |
| `rule_engine` | `referenced_facts(rules: CompiledRuleset) -> set[str]` | Include every enabled rule's references, even if a stop rule could prevent evaluation. |
| `rule_engine` | `evaluate(rules: CompiledRuleset, facts: Facts) -> RuleResult` | Pure evaluation by ascending priority and then ascending rule ID. Record matches in evaluation order. `freeze` records any matching DECLINE rule with freeze enabled. |
| `builtin_facts` | `resolve_facts(event: Event, state: SessionState, names: set[str]) -> Facts` | Resolve each name once using the pre-event state. Use the published `event.*` fields, the eight built-ins in RL §1.5, and `features.compute_feature` for `f.*`. |
| `features` | `compute_feature(name: str, event: Event, history: HistoryReader) -> FactValue` | Compute one published historical keyword. Return `None` for missing values and unknown features. |
| `ledger` | `init_ledger(config: SessionConfig) -> LedgerState` | Initialize fresh per-session ledger state. |
| `ledger` | `available_balance(ledger: LedgerState, account_id: str) -> int` | Read exact whole Taka available before the current event. |
| `ledger` | `is_confirmed_fraud(ledger: LedgerState, payee_id: str) -> bool` | Read the current confirmation state for a payee. |
| `pipeline` | `process_event(event: Event, state: SessionState, decide_rules: DecideRules) -> DecisionBody` | Apply PS §10 synchronously. Use `decide_rules(event)` only at step 4. Topu handles session start, rules update, and session end. |
| `session` | `async SessionRegistry.submit(delivery: ValidatedDelivery) -> Response` | Route a validated delivery to its session and await one response. |

`CompiledRule.when` is a dict AST with one of the official leaf, `all`, `any`,
or `not` shapes. Use `value=None` for `is_missing` when no value is expressed.
An omitted `then.freeze` defaults to false. Treat a published
`CompiledRuleset` and its nested lists and dicts as read-only. Rule evaluation
receives resolved `event.*` values but excludes them from `RuleResult.facts`.
With no matches use the ruleset default. Preserve strict JSON types and missing
semantics from RL §1.4.

The pipeline applies credits, freeze and funds prechecks before evaluating
rules. The callback sees the balance and history from before the event. The
pipeline then applies hourly hold capacity, final-decision freeze, and money
effects in that order. It preserves rule facts and matched IDs on a capacity
override. Rules that were evaluated supply a `facts` object even when it is
empty. Keep the money explanation faithful to the outcome. Analyst verdicts
look up the outcome of an earlier processed payment.

### Yasin's ledger integration

- The branch exposes the synchronous `process_event(event, state, decide_rules)`
  signature and reads the shared `RuleResult` attributes through the callback.
  Keep using the public balance and fraud accessors. Pass the payee ID
  positionally while the fraud accessor's keyword name differs from the stub.
- The branch's `init_ledger(config)` returns its own `app.ledger.LedgerState`,
  with reservations, money outcome records, and hourly capacity. Pair the
  initializer and pipeline from the same implementation. Reconcile this type
  with `app.contracts.LedgerState` and `SessionState.ledger` before merging.
  The branch's hold helpers and money outcome records belong to Yasin. Topu
  owns the full event history and HTTP replay cache.
- Send only validated events to the pipeline. In particular, remove unrecognized
  `amount` and `account_id` fields from non-money events and reject unknown
  money accounts before dispatch.

## History and state ownership

- `HistoryReader.query(*, key, value, types, since=None, until=None)` returns a
  list of matching earlier accepted events in ascending `seq`. Bounds are
  inclusive and use aware datetimes compared to `ts`. A missing grouping
  value matches nothing. Use dotted keys such as `account_id`, `customer.id`,
  `device_id`, `card_id`, and `counterparty.account_id`. `by_seq(seq)` returns
  an earlier accepted event or `None`. Records are read-only to callers.
  `HistoryWriter.append(event)` belongs to the actor. Its reader and writer
  refer to the same per-session store.
- History includes all valid processed events, including declined and held
  payments and control events that consumed a seq with 422. Exclude invalid,
  lost, duplicate, and currently processing events. Retain earlier history
  across updates. Musa can add the current event locally for the six
  current-inclusive features listed in RL §2.
- One `SessionActor` owns each session. Topu owns the config, active rules,
  `next_seq`, history, and sequence bookkeeping. `Sequencer` holds pending
  deliveries, replay responses, a monotonic gap deadline and the processor
  task. A past seq absent from the replay cache represents a skipped slot.
  Keep the replay cache through `SESSION_END` to answer duplicates.
- One processor per session commits each response and history entry exactly
  once after processing. Take defensive snapshots for the replay cache and
  avoid sharing mutable response objects with request handlers. Identical
  in-flight deliveries wait on the same completion. Isolate the completion
  from individual request cancellation. Release locks before awaiting work
  or gaps. Different sessions can progress while one compiles.
- Start/update compilation happens at its sequence turn. A failed start uses
  its config, accounts and a default-only ruleset. A failed update keeps the
  previous ruleset. Record and replay the 422 in both cases.
- Yasin alone mutates `LedgerState` through the ordered pipeline. The ledger owns
  balances, freezes, reservations keyed by seq, verdict bookkeeping, confirmed
  payees and capacity keyed by Dhaka calendar date and hour. Finish the
  synchronous ledger operation before the actor publishes its response.

## Developing with mocks

Topu can instantiate `SessionServices` with an async fake compiler and pure
evaluator and ledger callables, without importing a teammate's implementation.
Rishad can evaluate AST fixtures using a literal facts dict. Musa can use
`Mock(spec=HistoryReader)` with controlled `query` and `by_seq` results. Yasin
gets rules through the `DecideRules` callback and can verify that early exits
skip it. Topu can patch the public feature and ledger accessor functions in
resolver tests. The Phase 1 production stubs raise `NotImplementedError` when
called.

## Open specification decisions

| Topic | What needs confirmation | Phase 1 position |
| --- | --- | --- |
| Multiple rule matches (PS §§8, 10 and RL §1.2) | Final decision precedence, reason order and deduplication, and whether NONE survives alongside a fraud reason. | Isolate policy in the VM. The handbook proposes DECLINE > HOLD > APPROVE and deduplication in first-match order. |
| Duplicate equality (PS §§6, 7.2, 8.4) | Whether differences in ignored fields, `received_at`, optional null versus omission, or JSON numeric representation affect equality. | Preserve both the original parsed JSON object and the validated event. |
| Multiple gaps and races (PS §§6.2, 8.4, 12) | Whether a timeout skips one seq or the whole hole up to the next buffered seq, when a later hole starts its deadline, and how to handle arrival at the deadline. | Use monotonic timing. The handbook proposes skipping to the next buffered seq. |
| Supported event paths (PS §7.2, RL §§1.5, 2) | RL says a dotted path can address any event field, while the keyword table omits envelope fields such as `ts` and `seq`. | Start from the published keyword table. Ignore undocumented fields. |
| Verdict edge cases (PS §§7.4, 10.4) | Whether a conflicting second verdict can confirm a payee and whether a verdict that refers to a future seq should be rejected or ACKed. | Follow §10.4 for money effects. A future reference has no money effect. Flag the response and conflicting-verdict semantics for the organizer. |
| Request timeout (PS §§5.1, 12) | How to reconcile grader-side timeout with a server that already committed the response when the connection is lost. | Keep the commit and replay atomic. Design the processor to meet the 8-second deadline. |

Participant Guidelines were referenced by the official problem statement and
are absent from `problem_set/`. Confirm conduct, organizer access and
submission details before submission.
