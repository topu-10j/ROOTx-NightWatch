# ROOTx Night Watch

Night Watch is the ROOTx decision API for the RUET BYTE CITY AI Hackathon. It
applies English fraud rules to a synthetic banking event stream and tracks
balances, holds, freezes, and transaction history for each simulated night.

## Architecture

| Layer | Implementation |
| --- | --- |
| HTTP and sessions | FastAPI in `app/main.py` validates events and routes them to a per-session processor. The sequencer buffers gaps, handles duplicates, and replays committed responses. |
| Rules | The compiler builds and validates a rule AST at session start and on ruleset updates. The evaluator applies enabled rules in priority order using strict operators. |
| Facts | The indexed history store supplies 49 historical features. The resolver also provides eight built-in facts from the event and pre-event ledger state. Time windows use `ts` in Dhaka time. |
| Banking | The ledger applies credits, debits, holds, freezes, analyst verdicts, and internal transfers using whole Taka integers. Each session has one writer. |

## Install and run

Use Python 3.13. Run the following commands from the repository root in Windows PowerShell.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:PORT = '8000'
.\.venv\Scripts\python.exe -m app
```

On macOS or Linux, use `.venv/bin/python` and launch with
`PORT=8000 .venv/bin/python -m app`. The app binds to `0.0.0.0`, defaults
to port 8000, and starts one Uvicorn worker. The bundled compiler requires
no provider credentials.

## API

`GET /health` returns HTTP 200 and `{"status":"ok"}`.

`POST /decide` accepts one JSON event. Each event has a `session_id`, a
positive integer `seq`, a `type`, and `ts` and `received_at` timestamps in
`YYYY-MM-DDTHH:MM:SS+06:00` format. Begin with `SESSION_START` at sequence 1.
Save this example as `session-start.json`.

```json
{
  "session_id": "S-demo",
  "seq": 1,
  "type": "SESSION_START",
  "ts": "2026-12-10T22:30:00+06:00",
  "received_at": "2026-12-10T22:30:00+06:00",
  "config": {
    "night_start": "2026-12-10T22:30:00+06:00",
    "night_end": "2026-12-11T02:00:00+06:00",
    "gap_timeout_ms": 1500,
    "hold_capacity_per_hour": 5,
    "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}],
    "rules": {
      "version": "R-demo",
      "default": {"decision": "APPROVE", "reason": "NONE"},
      "rules": []
    }
  }
}
```

```powershell
curl.exe -i http://127.0.0.1:8000/decide -H "Content-Type: application/json" --data-binary "@session-start.json"
```

The start request returns HTTP 200 with
`{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}`.
Send subsequent events with the same session ID. Money responses include the
decision, reason codes, matched rules, actions, available balance after the
event, rule facts, and an explanation. Reuse the original payload for retries.
Validation failures return HTTP 400, conflicting duplicates or skipped
sequences return HTTP 409, and rule compilation failures return HTTP 422.
See [Night 0](fixtures/night_0.json) for a complete event sequence and
[CONTRACTS.md](CONTRACTS.md) for the shared interfaces.

## Verification

Run the full suite from the repository root with the virtual environment's
Python executable.

```text
python -m pytest -q -m "integration or not integration" -p no:cacheprovider
```

The verified production code checkpoint `21e447e` passed 404 tests, including
49 historical features, eight built-in facts, and all nine official error
mappings. The single-worker loopback HTTP replay matched all seven Night 0
responses in delivery order `1, 2, 4, 3, 5, 6, 7`. The live stress run matched
all 90 requests across three simultaneous sessions, with a maximum response
latency of 1.663 seconds. A separate run against the built Docker image
also passed all seven Night 0 deliveries and all 90 stress requests, with
a maximum response latency of 0.874 seconds.

## Docker and Railway

The root [Dockerfile](Dockerfile) installs the pinned dependencies from
`requirements.txt` on Python 3.13 and launches `python -m app` as a non-root
user. To verify an image locally, build it and pass an explicit `PORT`.

```text
docker build -t rootx-nightwatch .
docker run --rm -e PORT=8080 -p 127.0.0.1:8080:8080 rootx-nightwatch
```

The [Railway configuration](railway.json) sets one replica and a 90-second
readiness check at `/health`. Railway supplies `PORT`. For a new service,
use the root Dockerfile, its default start command, one replica in one
region, and the same health check in the service settings. Existing services
that use Railway Config as Code can read `railway.json` until January 1,
2027. [Railway Dockerfiles](https://docs.railway.com/builds/dockerfiles)
[Railway Config as Code](https://docs.railway.com/config-as-code)

## Limitations

- Session state is in memory. A process restart clears active sessions,
  balances, history, and replay responses. Keep one worker and one replica.
- The deterministic compiler supports the tested English rule forms.
  Unsupported wording can return HTTP 422. The prior ruleset remains active
  after a failed update.
- The verification uses the published fixture and local scenarios. Hosted
  latency and hidden grader cases remain unmeasured.
