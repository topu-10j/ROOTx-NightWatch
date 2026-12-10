"""Mini Judge scenarios derived from the public banking and HTTP contracts."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from time import perf_counter

import httpx
import pytest

from app.main import create_app

pytestmark = [pytest.mark.integration, pytest.mark.anyio]

NIGHT_START = datetime(2026, 12, 10, 22, 30, tzinfo=timezone(timedelta(hours=6)))
ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
HOLD_TEXT = (
    "If the amount is at least 1000 Taka, then hold it for the analysts as an account "
    "takeover, and keep checking the rest."
)


class MiniJudge:
    def __init__(self, http):
        self.http = http

    async def expect(self, event, expected, status=200):
        context = event if isinstance(event, bytes) else (event["session_id"], event["seq"], event["type"])
        began = perf_counter()
        try:
            async with asyncio.timeout(8):
                if isinstance(event, bytes):
                    response = await self.http.post("/decide", content=event)
                else:
                    response = await self.http.post("/decide", json=event)
        except TimeoutError as error:
            raise AssertionError(f"{context} exceeded the 8-second deadline") from error
        assert perf_counter() - began < 8, f"{context} exceeded the 8-second deadline"
        assert response.status_code == status, f"{context}: {response.status_code} {response.text}"
        body = response.json()
        graded = {key: value for key, value in expected.items() if key != "explanation"}
        assert graded.keys() <= body.keys(), (context, body, graded)
        actual = {key: body[key] for key in graded}
        # JSON booleans are distinct from integers. Ignore prose in explanations.
        assert json.dumps(actual, sort_keys=True) == json.dumps(graded, sort_keys=True), (
            context, actual, graded,
        )
        if "balance_after" in graded:
            assert isinstance(body.get("explanation"), str) and body["explanation"].strip()
            if "facts" not in graded:
                assert body.get("facts", {}) == {}, (context, body)
        return body


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def judge(anyio_backend):
    # A fresh production app instance per test prevents session state leaking between cases.
    transport = httpx.ASGITransport(app=create_app(), raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://mini-judge") as http:
        yield MiniJudge(http)


def envelope(session, seq, kind, *, second=None, **fields):
    elapsed = seq - 1 if second is None else second
    ts = (NIGHT_START + timedelta(seconds=elapsed)).isoformat()
    return {"session_id": session, "seq": seq, "type": kind, "ts": ts, "received_at": ts, **fields}


def customer(number=1):
    return {
        "id": f"C-{number}", "segment": "SALARIED", "age_band": "26-35",
        "avg_monthly_out": 5000, "home_geo": "Dhaka",
        "account_age_days": 100, "last_active_days": 1,
    }


def ruleset(version="R-0", *, rule_id="R-HOLD", text=None):
    return {
        "version": version,
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [] if text is None else [
            {"id": rule_id, "priority": 10, "enabled": True, "text": text},
        ],
    }


def start(session, *, balance=10000, capacity=5, rules=None):
    return envelope(session, 1, "SESSION_START", config={
        "night_start": NIGHT_START.isoformat(),
        "night_end": (NIGHT_START + timedelta(hours=5)).isoformat(),
        "gap_timeout_ms": 1500,
        "hold_capacity_per_hour": capacity,
        "accounts": [
            {"account_id": "A-1", "customer_id": "C-1", "balance": balance},
            {"account_id": "A-2", "customer_id": "C-2", "balance": 10000},
        ],
        "rules": rules if rules is not None else ruleset(),
    })


def transfer(session, seq, amount, *, source=1, payee="X-1", rail="NPSB", second=None):
    return envelope(
        session, seq, "TRANSFER", second=second, customer=customer(source),
        account_id=f"A-{source}", device_id="D-1", geo="Dhaka", amount=amount, rail=rail,
        counterparty={"account_id": payee, "bank": "Example", "name": "Payee", "first_seen": None},
    )


def money(decision, balance, *, reason="NONE", rule=None, facts=None, freeze=False):
    result = {
        "decision": decision, "balance_after": balance, "reason_codes": [reason],
        "matched_rules": [rule] if rule else [],
        "actions": [{"type": "FREEZE", "account_id": "A-1"}] if freeze else [],
    }
    if facts is not None:
        result["facts"] = facts
    return result


async def test_english_rules_replace_atomically_and_read_pre_update_history(judge):
    sid = "mini-update"
    await judge.expect(start(sid), ACK)
    for seq, second in ((2, 10), (3, 2650)):
        await judge.expect(envelope(sid, seq, "LOGIN", second=second, customer=customer(),
                                    device_id="D-1", geo="Dhaka", success=False), ACK)
    await judge.expect(envelope(sid, 4, "SIM_SWAP", second=2670, customer=customer()), ACK)
    before = transfer(sid, 5, 100, second=2700)
    cached = await judge.expect(before, money("APPROVE", 9900, facts={}))
    replacement = ruleset(
        "R-1", rule_id="R-HISTORY",
        text=("If the customer has failed to log in 2 or more times in the 45 minutes before "
              "this event, and their SIM was swapped 60 minutes ago or less, hold it for the "
              "analysts as an account takeover, and keep checking the rest."),
    )
    await judge.expect(envelope(sid, 6, "RULES_UPDATE", second=2705, rules=replacement), ACK)
    await judge.expect(transfer(sid, 7, 300, second=2710), money(
        "HOLD", 9600, reason="ACCOUNT_TAKEOVER", rule="R-HISTORY",
        facts={"f.failed_logins_45m": 2, "f.mins_since_sim_swap": 0},
    ))
    await judge.expect(transfer(sid, 8, 50, second=2711), money(
        "APPROVE", 9550, facts={"f.failed_logins_45m": 1, "f.mins_since_sim_swap": 0},
    ))
    assert await judge.expect(before, money("APPROVE", 9900, facts={})) == cached


async def test_internal_transfer_hold_capture_refund_and_conservation(judge):
    sid = "mini-internal"
    await judge.expect(start(sid, rules=ruleset(text=HOLD_TEXT)), ACK)
    await judge.expect(transfer(sid, 2, 300, payee="A-2", rail="INTERNAL"),
                       money("APPROVE", 9700, facts={}))
    await judge.expect(transfer(sid, 3, 1200, payee="A-2", rail="INTERNAL"),
                       money("HOLD", 8500, reason="ACCOUNT_TAKEOVER", rule="R-HOLD", facts={}))
    await judge.expect(transfer(sid, 4, 1, source=2, payee="A-1", rail="INTERNAL"),
                       money("APPROVE", 10299, facts={}))
    await judge.expect(envelope(sid, 5, "ANALYST_VERDICT", ref_seq=3, verdict="LEGIT"), ACK)
    await judge.expect(transfer(sid, 6, 1500, payee="A-2", rail="INTERNAL"),
                       money("HOLD", 7001, reason="ACCOUNT_TAKEOVER", rule="R-HOLD", facts={}))
    refund = envelope(sid, 7, "ANALYST_VERDICT", ref_seq=6, verdict="FRAUD")
    await judge.expect(refund, ACK)
    await judge.expect(refund, ACK)
    receiver = await judge.expect(transfer(sid, 8, 1, source=2, payee="A-1", rail="INTERNAL"),
                                  money("APPROVE", 11498, facts={}))
    sender = await judge.expect(transfer(sid, 9, 1, payee="A-2", rail="INTERNAL"),
                                money("APPROVE", 8501, facts={}))
    assert sender["balance_after"] + receiver["balance_after"] + 1 == 20000


async def test_hold_capacity_survives_refund_and_fraud_verdict_affects_future_rules(judge):
    sid = "mini-capacity"
    await judge.expect(start(sid, capacity=1, rules=ruleset(text=HOLD_TEXT)), ACK)
    await judge.expect(transfer(sid, 2, 1500), money(
        "HOLD", 8500, reason="ACCOUNT_TAKEOVER", rule="R-HOLD", facts={},
    ))
    await judge.expect(envelope(sid, 3, "ANALYST_VERDICT", ref_seq=2, verdict="FRAUD"), ACK)
    await judge.expect(transfer(sid, 4, 1200, payee="X-2"), money(
        "APPROVE", 8800, reason="HOLD_CAPACITY_EXCEEDED", rule="R-HOLD", facts={},
    ))
    new_rules = ruleset(
        "R-1", rule_id="R-FRAUD",
        text=("If the payee has been confirmed as a fraudster by the bank's analysts, then "
              "decline it as mule activity, and don't check any further rules."),
    )
    await judge.expect(envelope(sid, 5, "RULES_UPDATE", rules=new_rules), ACK)
    await judge.expect(transfer(sid, 6, 300), money(
        "DECLINE", 8800, reason="MULE_ACTIVITY", rule="R-FRAUD",
        facts={"counterparty.confirmed_fraud": True},
    ))
    await judge.expect(transfer(sid, 7, 300, payee="X-2"), money(
        "APPROVE", 8500, facts={"counterparty.confirmed_fraud": False},
    ))
    await judge.expect(envelope(sid, 8, "RULES_UPDATE", rules=ruleset("R-2", text=HOLD_TEXT)), ACK)
    await judge.expect(transfer(sid, 9, 1000, payee="X-2", second=1800), money(
        "HOLD", 7500, reason="ACCOUNT_TAKEOVER", rule="R-HOLD", facts={},
    ))


async def test_freeze_blocks_outgoing_payments_but_preserves_incoming_credit(judge):
    sid = "mini-freeze"
    freeze_rules = ruleset(
        rule_id="R-FREEZE",
        text=("If the amount is at least 9000 Taka, then decline it as an account takeover, "
              "freeze the account, and don't check any further rules."),
    )
    await judge.expect(start(sid, rules=freeze_rules), ACK)
    await judge.expect(transfer(sid, 2, 9000), money(
        "DECLINE", 10000, reason="ACCOUNT_TAKEOVER", rule="R-FREEZE", facts={}, freeze=True,
    ))
    await judge.expect(transfer(sid, 3, 1), money("DECLINE", 10000, reason="ACCOUNT_FROZEN"))
    await judge.expect(envelope(sid, 4, "SALARY_CREDIT", customer=customer(),
                                account_id="A-1", amount=1100, source="PAYROLL"),
                       money("APPROVE", 11100))
    await judge.expect(transfer(sid, 5, 1), money("DECLINE", 11100, reason="ACCOUNT_FROZEN"))


@pytest.mark.parametrize(("event", "error"), [
    (b'{"type":', "MALFORMED_JSON"),
    (envelope("mini-invalid", 2, "LOGIN"), "MISSING_FIELD"),
    (transfer("mini-invalid", 2, True), "INVALID_FIELD"),
    (envelope("mini-invalid", 2, "NO_SUCH_EVENT"), "UNKNOWN_TYPE"),
    (transfer("mini-invalid", 2, 1), "UNKNOWN_SESSION"),
], ids=["malformed-json", "missing-field", "invalid-field", "unknown-type", "unknown-session"])
async def test_official_invalid_request_errors(judge, event, error):
    await judge.expect(event, {"error": error}, status=400)


async def test_unknown_accounts_leave_sequence_available_for_correction(judge):
    sid = "mini-account"
    await judge.expect(start(sid), ACK)
    for invalid in (
        transfer(sid, 2, 100, source=9),
        transfer(sid, 2, 100, payee="A-9", rail="INTERNAL"),
    ):
        await judge.expect(invalid, {"error": "UNKNOWN_ACCOUNT"}, status=400)
    await judge.expect(transfer(sid, 2, 100), money("APPROVE", 9900, facts={}))


async def test_compilation_error_consumes_sequence_and_preserves_old_rules(judge):
    sid = "mini-compilation"
    await judge.expect(start(sid), ACK)
    broken_rules = ruleset(
        "R-BAD", rule_id="R-BAD", text="This sentence specifies neither a condition nor a decision.",
    )
    broken_rules["default"]["decision"] = "DECLINE"
    update = envelope(sid, 2, "RULES_UPDATE", rules=broken_rules)
    error = {"error": "COMPILATION_FAILED"}
    first = await judge.expect(update, error, status=422)
    assert await judge.expect(update, error, status=422) == first
    await judge.expect(transfer(sid, 3, 1500), money("APPROVE", 8500, facts={}))


async def test_pending_duplicates_conflicts_and_stale_sequence(judge):
    sid = "mini-delivery"
    await judge.expect(start(sid), ACK)
    later = transfer(sid, 3, 300)
    expected = money("APPROVE", 9600, facts={})
    async with asyncio.TaskGroup() as tasks:
        first = tasks.create_task(judge.expect(later, expected))
        duplicate = tasks.create_task(judge.expect(dict(reversed(list(later.items()))), expected))
        await asyncio.sleep(0.02)
        assert not first.done() and not duplicate.done()
        await judge.expect({**later, "amount": 301}, {"error": "PAYLOAD_MISMATCH"}, status=409)
        await judge.expect(transfer(sid, 2, 100), money("APPROVE", 9900, facts={}))
    assert first.result() == duplicate.result()
    assert await judge.expect(later, expected) == first.result()
    await judge.expect({**later, "amount": 301}, {"error": "PAYLOAD_MISMATCH"}, status=409)
    began = perf_counter()
    await judge.expect(transfer(sid, 5, 100), money("APPROVE", 9500, facts={}))
    assert perf_counter() - began >= 1.49
    await judge.expect(transfer(sid, 4, 100), {"error": "STALE_SEQ"}, status=409)
