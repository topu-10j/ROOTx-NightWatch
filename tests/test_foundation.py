import asyncio
from importlib import import_module
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest

from app import __main__ as launcher
from app.contracts import LedgerState
from app.main import app
from app.sequencer import Sequencer


@pytest.mark.parametrize(
    "module",
    (
        "__main__", "aggregations", "ast_validator", "builtin_facts", "compiler",
        "contracts", "feature_registry", "features", "history", "holds", "ledger",
        "main", "operators", "pipeline", "rule_engine", "sequencer", "session",
        "validation",
    ),
)
def test_module_imports(module):
    assert import_module(f"app.{module}").__name__ == f"app.{module}"


def test_health():
    async def get_health():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.get("/health")

    response = asyncio.run(get_health())
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize(("env_port", "expected_port"), [(None, 8000), ("14537", 14537)])
def test_launcher_port_and_worker_count(monkeypatch, env_port, expected_port):
    if env_port is None:
        monkeypatch.delenv("PORT", raising=False)
    else:
        monkeypatch.setenv("PORT", env_port)

    run = Mock()
    monkeypatch.setattr(launcher.uvicorn, "run", run)
    launcher.main()

    run.assert_called_once_with("app.main:app", host="0.0.0.0", port=expected_port, workers=1)


def test_state_defaults_are_isolated():
    first, second = LedgerState(), LedgerState()
    first.balances["A-1"] = 10
    first.frozen_accounts.add("A-1")
    assert second.balances == {}
    assert second.frozen_accounts == set()

    first_sequence, second_sequence = Sequencer(), Sequencer()
    assert first_sequence.pending is not second_sequence.pending
    assert first_sequence.responses is not second_sequence.responses


def test_night_zero_fixture_matches_reference():
    root = Path(__file__).resolve().parents[1]
    fixture = root / "fixtures" / "night_0.json"
    reference = root / "problem_set" / "Night_Watch_Night_0.json"
    assert fixture.read_bytes() == reference.read_bytes()
