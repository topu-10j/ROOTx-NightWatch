import asyncio
from app.compat import timeout, timeout_at
import json
from datetime import datetime
from unittest.mock import Mock

import httpx
import pytest

from app import builtin_facts, session
from app.contracts import (
    CompilationError, CompiledRuleset, LedgerState, RuleResult, SessionServices, SessionState,
)
from app.history import HistoryStore
from app.main import create_app
from app.validation import parse_event


TS = "2026-12-10T22:31:59+06:00"
CUSTOMER = {
    "id": "C-1", "segment": "SALARIED", "age_band": "26-35",
    "avg_monthly_out": 3,
    "home_geo": "Dhaka", "account_age_days": 200, "last_active_days": 0,
}
PAYEE = {"account_id": "X-1", "bank": "External", "name": "Payee"}
ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


def event(kind, seq=2, sid="S-1", **fields):
    return {"type": kind, "seq": seq, "ts": TS, "received_at": TS, "session_id": sid, **fields}


def rules(version="v1", decision="APPROVE"):
    return {"version": version, "default": {"decision": decision, "reason": "NONE"}, "rules": []}


def start(sid="S-1", version="v1", decision="APPROVE"):
    return event("SESSION_START", 1, sid, config={
        "night_start": "2026-12-10T22:00:00+06:00", "night_end": "2026-12-11T02:00:00+06:00",
        "hold_capacity_per_hour": 2, "gap_timeout_ms": 1500,
        "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 2000}],
        "rules": rules(version, decision),
    })


PAYMENT = {"customer": CUSTOMER, "account_id": "A-1", "amount": 100}
TRANSFER = {**PAYMENT, "rail": "NPSB", "device_id": "D-1", "geo": "Dhaka",
            "counterparty": {**PAYEE, "first_seen": None}}


def transfer(seq=2, sid="S-1", **fields):
    return event("TRANSFER", seq, sid, **{**TRANSFER, **fields})


@pytest.mark.parametrize("payload", [
    start(), event("SESSION_END"), event("RULES_UPDATE", rules=rules()),
    event("ANALYST_VERDICT", ref_seq=1, verdict="FRAUD"),
    event("BENEFICIARY_ADD", customer=CUSTOMER, beneficiary=PAYEE),
    event("DEVICE_CHANGE", customer=CUSTOMER, old_device_id="D-1", new_device_id="D-2"),
    event("LOGIN", customer=CUSTOMER, device_id="D-1", geo="Dhaka", success=False),
    event("PASSWORD_RESET", customer=CUSTOMER, device_id="D-1", method="OTP"),
    event("SIM_SWAP", customer=CUSTOMER),
    event("BILL_PAY", **PAYMENT, biller_category="UTILITY"),
    event("CARD_TXN", **PAYMENT, card_id="K-1", entry_mode="POS",
          merchant={"id": "M-1", "category": "RETAIL", "country": "BD"}),
    event("MFS_CASHOUT", **PAYMENT, agent_id="G-1", geo="Dhaka", memo=None),
    event("REMITTANCE_IN", **PAYMENT, source_country="GB"),
    event("SALARY_CREDIT", **PAYMENT, source="PAYROLL"),
    transfer(),
], ids=lambda payload: payload["type"])
def test_all_wire_event_models(payload):
    delivery = parse_event(json.dumps({**payload, "extra": [True, 1]}).encode())
    assert delivery.event == payload
    assert delivery.payload["extra"] == [True, 1]


async def compile_ruleset(raw):
    if raw["version"] == "bad":
        raise CompilationError
    return CompiledRuleset(raw["version"], raw["default"], [])


def fake_services(compile_=compile_ruleset):
    def make_ledger(config):
        return LedgerState({a["account_id"]: a["balance"] for a in config["accounts"]})

    def resolve(event, state, names):
        return {"account.balance": state.ledger.balances[event["account_id"]]}

    def evaluate(ruleset, facts):
        return RuleResult(ruleset.default["decision"], ["NONE"], [], False, facts)

    def process(event, state, decide_rules):
        if event["type"] != "TRANSFER":
            assert "amount" not in event
            return ACK
        outcome = decide_rules(event)
        account = event["account_id"]
        if outcome.decision == "APPROVE":
            state.ledger.balances[account] -= event["amount"]
        return {
            "decision": outcome.decision, "reason_codes": outcome.reason_codes,
            "matched_rules": [], "actions": [], "explanation": "Fake ledger.",
            "balance_after": state.ledger.balances[account], "facts": outcome.facts,
        }

    return SessionServices(
        compile_, lambda ruleset: {"account.balance"}, evaluate, resolve,
        HistoryStore, make_ledger, process,
    )


def client(services=None):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(services or fake_services())),
        base_url="http://test",
    )


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
@pytest.mark.parametrize(("payload", "error"), [
    (b"{", "MALFORMED_JSON"), (b"[]", "MALFORMED_JSON"),
    (b'{"a": NaN}', "MALFORMED_JSON"),
    (b'{"type": "LOGIN", "type": "TRANSFER"}', "MALFORMED_JSON"),
    ({}, "MISSING_FIELD"), ({"type": "NOPE"}, "UNKNOWN_TYPE"),
    (transfer(amount=None), "MISSING_FIELD"), (transfer(amount=True), "INVALID_FIELD"),
    (transfer(amount=3.0), "INVALID_FIELD"), (transfer(amount=0), "INVALID_FIELD"),
    (transfer(counterparty=PAYEE), "MISSING_FIELD"),
    (transfer(counterparty={**PAYEE, "first_seen": "2026-02-30"}), "INVALID_FIELD"),
    (transfer(ts="2026-12-10T16:31:59Z"), "INVALID_FIELD"),
    (transfer(received_at="2026-12-10T22:30:00+06:00"), "INVALID_FIELD"),
    (transfer(customer={**CUSTOMER, "segment": "INVALID"}), "INVALID_FIELD"),
    (event("LOGIN", customer=CUSTOMER, device_id="D-1", geo="Dhaka", success=1), "INVALID_FIELD"),
    (transfer(), "UNKNOWN_SESSION"),
])
async def test_exact_http_validation_error(payload, error):
    async with client() as http:
        args = {"content": payload} if isinstance(payload, bytes) else {"json": payload}
        response = await http.post("/decide", **args)
    assert (response.status_code, response.json()) == (400, {"error": error})


@pytest.mark.anyio
async def test_account_validation_preserves_slot_and_filters_unknown_fields():
    async with client() as http:
        assert (await http.post("/decide", json=start())).json() == ACK
        for invalid in (
            transfer(account_id="A-missing"),
            transfer(rail="INTERNAL"),
            transfer(customer={**CUSTOMER, "id": "C-other"}),
        ):
            response = await http.post("/decide", json=invalid)
            assert response.status_code == 400
            assert response.json()["error"] == (
                "INVALID_FIELD" if invalid["customer"]["id"] == "C-other" else "UNKNOWN_ACCOUNT"
            )
        login = event("LOGIN", customer=CUSTOMER, device_id="D-1", geo="Dhaka", success=True,
                      amount=100, account_id="A-1")
        assert (await http.post("/decide", json=login)).json() == ACK
        after = await http.post("/decide", json=transfer(3))
        assert after.json()["balance_after"] == 1900


@pytest.mark.anyio
async def test_reordering_concurrent_duplicates_and_replay_after_update():
    async with client() as http:
        await http.post("/decide", json=start())
        later = transfer(3, extra={"check": True})
        first = asyncio.create_task(http.post("/decide", json=later))
        duplicate = asyncio.create_task(http.post("/decide", json=later))
        await asyncio.sleep(0)
        assert not first.done() and not duplicate.done()
        mismatch = await http.post("/decide", json={**later, "extra": {"check": 1}})
        assert (mismatch.status_code, mismatch.json()) == (409, {"error": "PAYLOAD_MISMATCH"})
        previous = await http.post("/decide", json=transfer(2))
        assert previous.json()["balance_after"] == 1900
        one, two = await asyncio.gather(first, duplicate)
        assert one.json() == two.json()
        assert one.json()["balance_after"] == 1800
        assert one.json()["facts"] == {"account.balance": 1900}
        await http.post("/decide", json=event("RULES_UPDATE", 4, rules=rules("v2", "DECLINE")))
        assert (await http.post("/decide", json=transfer(5))).json()["decision"] == "DECLINE"
        assert (await http.post("/decide", json=event("SESSION_END", 6))).json() == ACK
        assert (await http.post("/decide", json=later)).json() == one.json()


@pytest.mark.anyio
async def test_gap_skips_to_first_buffered_and_rejects_late_delivery():
    async with client() as http:
        await http.post("/decide", json=start())
        loop = asyncio.get_running_loop()
        began = loop.time()
        later = await http.post("/decide", json=transfer(4))
        assert loop.time() - began >= 1.49
        assert later.json()["balance_after"] == 1900
        for seq in (2, 3):
            late = await http.post("/decide", json=transfer(seq))
            assert (late.status_code, late.json()) == (409, {"error": "STALE_SEQ"})


@pytest.mark.anyio
async def test_expired_payment_cannot_mutate_ledger(monkeypatch):
    monkeypatch.setattr(session, "_DELIVERY_BUDGET_SECONDS", 0.05)
    setup = start()
    setup["config"]["gap_timeout_ms"] = 100
    async with client() as http:
        assert (await http.post("/decide", json=setup)).json() == ACK
        expired = await http.post("/decide", json=transfer(3))
        assert expired.status_code == 504
        assert (await http.post("/decide", json=transfer(4))).json()["balance_after"] == 1900


@pytest.mark.anyio
async def test_concurrent_descending_payment_burst():
    async with client() as http:
        await http.post("/decide", json=start())
        payments = await asyncio.gather(*(
            http.post("/decide", json=transfer(seq, amount=1))
            for seq in range(31, 1, -1)
        ))
    assert [payment.json()["balance_after"] for payment in payments] == list(range(1970, 2000))


@pytest.mark.anyio
async def test_sessions_progress_independently_and_waiter_cancellation_isolated():
    entered = asyncio.Event()
    release = asyncio.Event()

    async def blocking_compile(raw):
        if raw["version"] == "slow":
            entered.set()
            await release.wait()
        return await compile_ruleset(raw)

    async with client(fake_services(blocking_compile)) as http:
        first_start = start(version="slow")
        first = asyncio.create_task(http.post("/decide", json=first_start))
        await entered.wait()
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        async with timeout(1):
            assert (await http.post("/decide", json=start("S-2"))).json() == ACK
            assert (await http.post("/decide", json=transfer(sid="S-2"))).json()["balance_after"] == 1900
        retry = asyncio.create_task(http.post("/decide", json=first_start))
        release.set()
        assert (await retry).json() == ACK
        assert (await http.post("/decide", json=transfer())).json()["balance_after"] == 1900


@pytest.mark.anyio
async def test_failed_compilations_consume_seq_and_replay_with_correct_defaults():
    async with client() as http:
        failed_start = start(version="bad", decision="DECLINE")
        failed_update = event("RULES_UPDATE", 3, rules=rules("bad"))
        for payload, probe in ((failed_start, transfer(2)), (failed_update, transfer(4))):
            response = await http.post("/decide", json=payload)
            duplicate = await http.post("/decide", json=payload)
            assert (response.status_code, response.json()) == (422, {"error": "COMPILATION_FAILED"})
            assert (duplicate.status_code, duplicate.json()) == (422, response.json())
            assert (await http.post("/decide", json=probe)).json()["decision"] == "DECLINE"


@pytest.mark.anyio
async def test_compile_timeout_releases_session(monkeypatch):
    async def unavailable(_raw):
        await asyncio.Event().wait()

    monkeypatch.setattr(session, "_COMPILE_BUDGET_SECONDS", 0.02)
    async with client(fake_services(unavailable)) as http:
        start_response = await http.post("/decide", json=start())
        assert (start_response.status_code, start_response.json()) == (
            422, {"error": "COMPILATION_FAILED"},
        )
        assert (await http.post("/decide", json=transfer())).json()["balance_after"] == 1900


def test_history_inclusive_bounds_grouping_order_and_snapshots():
    store = HistoryStore()
    login = event("LOGIN", customer=CUSTOMER, success=False)
    store.append(login)
    login["customer"] = {"id": "changed"}
    instant = datetime.fromisoformat(TS)
    args = {"key": "customer.id", "value": "C-1", "types": {"LOGIN"},
            "since": instant, "until": instant}
    items = store.query(**args)
    assert [record["seq"] for record in items] == [2]
    items[0]["customer"]["id"] = "changed"
    store.append(event("LOGIN", 4, customer=CUSTOMER, success=True))
    assert [record["seq"] for record in store.query(**args)] == [2, 4]
    assert store.by_seq(2)["customer"]["id"] == "C-1"
    assert store.by_seq(3) is None
    assert store.query(key="success", value=0, types={"LOGIN"}) == []
    assert store.query(**{**args, "value": None}) == []


def test_builtin_facts_and_event_paths_use_pre_event_inputs(monkeypatch):
    history = HistoryStore()
    history.append(event("BENEFICIARY_ADD", 2, customer=CUSTOMER, beneficiary=PAYEE,
                         ts="2026-12-10T22:30:00+06:00"))
    history.append(event("BENEFICIARY_ADD", 3, customer=CUSTOMER,
                         beneficiary={**PAYEE, "account_id": "X-other"}))
    state = SessionState("S-1", start()["config"], 4, history,
                         CompiledRuleset("v1", rules()["default"], []), LedgerState())
    monkeypatch.setattr(builtin_facts.ledger, "available_balance", Mock(return_value=1999))
    monkeypatch.setattr(builtin_facts.ledger, "is_confirmed_fraud", Mock(return_value=True))
    compute = Mock(return_value=False)
    monkeypatch.setattr(builtin_facts.features, "compute_feature", compute)
    item = transfer(4, amount=10**25 + 1,
                    counterparty={**PAYEE, "first_seen": "2026-12-08"})
    expected = {
        "account.balance": 1999, "txn.hour": 22, "txn.geo_is_home": True,
        "txn.amount_pct_of_monthly_avg": item["amount"] * 100 // 3,
        "counterparty.is_new": False, "counterparty.first_seen_days": 2,
        "counterparty.confirmed_fraud": True, "counterparty.mins_since_beneficiary_add": 1,
        "event.customer.id": "C-1", "event.memo": None, "event.received_at": None,
        "f.sample": False, "unknown.fact": None,
    }
    assert builtin_facts.resolve_facts(item, state, set(expected)) == expected
    compute.assert_called_once_with("f.sample", item, history)
    assert builtin_facts.resolve_facts(transfer(), state, {"counterparty.is_new"}) == {
        "counterparty.is_new": True,
    }
