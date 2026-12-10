import asyncio
import socket
import threading

import httpx
import uvicorn

from app.builtin_facts import resolve_facts
from app.contracts import CompiledRuleset, RuleResult, SessionServices
from app.history import HistoryStore
from app.ledger import init_ledger
from app.main import create_app
from app.pipeline import process_event

HOST = "127.0.0.1"
CUSTOMER = {
    "id": "C-concurrent",
    "segment": "SALARIED",
    "age_band": "26-35",
    "avg_monthly_out": 1000,
    "home_geo": "Dhaka",
    "account_age_days": 365,
    "last_active_days": 1,
}
TS = "2026-12-10T10:00:00+06:00"


def _free_port():
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        return sock.getsockname()[1]


def _session_start():
    return {
        "session_id": "S-ledger-concurrency",
        "seq": 1,
        "ts": TS,
        "received_at": TS,
        "type": "SESSION_START",
        "config": {
            "night_start": "2026-12-10T00:00:00+06:00",
            "night_end": "2026-12-11T00:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-concurrent", "customer_id": "C-concurrent", "balance": 1000}],
            "rules": {
                "version": "v1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
    }


def _transfer(seq):
    return {
        "session_id": "S-ledger-concurrency",
        "seq": seq,
        "ts": TS,
        "received_at": TS,
        "type": "TRANSFER",
        "customer": CUSTOMER,
        "account_id": "A-concurrent",
        "rail": "NPSB",
        "device_id": "D-concurrent",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": "X-external",
            "bank": "External",
            "name": "Payee",
            "first_seen": None,
        },
        "amount": 100,
        "memo": "concurrent-{}".format(seq),
    }


async def _wait_for_health(client, server, thread, base_url):
    for _ in range(100):
        if not thread.is_alive():
            raise RuntimeError("uvicorn server stopped before becoming ready")
        try:
            response = await client.get(base_url + "/health")
            if response.status_code == 200 and response.json() == {"status": "ok"}:
                return
        except httpx.ConnectError:
            await asyncio.sleep(0.05)
    raise TimeoutError("uvicorn server did not become ready")


async def _exercise_concurrent_api():
    port = _free_port()
    async def compile_rules(raw):
        return CompiledRuleset(raw["version"], raw["default"], [])

    def evaluate(ruleset, facts):
        return RuleResult(ruleset.default["decision"], ["NONE"], [], False, facts)

    services = SessionServices(
        compile_ruleset=compile_rules,
        referenced_facts=lambda _rules: set(),
        evaluate=evaluate,
        resolve_facts=resolve_facts,
        new_history=HistoryStore,
        init_ledger=init_ledger,
        process_event=process_event,
    )
    server = uvicorn.Server(uvicorn.Config(
        create_app(services),
        host=HOST,
        port=port,
        log_level="error",
        access_log=False,
    ))
    thread = threading.Thread(target=server.run, name="night-watch-uvicorn", daemon=True)
    thread.start()
    base_url = "http://{}:{}".format(HOST, port)
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            await _wait_for_health(client, server, thread, base_url)
            started = await client.post(base_url + "/decide", json=_session_start())
            assert started.status_code == 200
            assert started.json() == {
                "decision": "ACK",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
            }

            responses = await asyncio.gather(*(
                client.post(base_url + "/decide", json=_transfer(seq))
                for seq in range(2, 32)
            ))

            assert len(responses) == 30
            assert all(response.status_code == 200 for response in responses)
            bodies = [response.json() for response in responses]
            assert sum(body["decision"] == "APPROVE" for body in bodies) == 10
            assert sum(body["decision"] == "DECLINE" for body in bodies) == 20
            assert all(
                body["reason_codes"] == ["INSUFFICIENT_FUNDS"]
                for body in bodies
                if body["decision"] == "DECLINE"
            )
            assert all(body["balance_after"] >= 0 for body in bodies)
            assert bodies[-1]["balance_after"] == 0
    finally:
        server.should_exit = True
        await asyncio.to_thread(thread.join, 10)
        assert not thread.is_alive(), "uvicorn server did not shut down"


def test_real_http_concurrent_transfers_do_not_overdraw():
    asyncio.run(_exercise_concurrent_api())
