"""Replay the official Night 0 delivery order and graded fields."""

import asyncio
import json
from pathlib import Path

import pytest

from test_integration import anyio_backend, judge

pytestmark = [pytest.mark.integration, pytest.mark.anyio]


async def test_official_night_zero(judge):
    path = Path(__file__).resolve().parents[1] / "fixtures" / "night_0.json"
    fixture = json.loads(path.read_text(encoding="utf-8"))
    processed_waves = set()

    async def send(delivery):
        return await judge.expect(delivery["event"], delivery["body"], status=delivery["status"])

    for delivery in fixture["deliveries"]:
        if delivery["wave"] == "seq":
            await send(delivery)
            continue
        block = delivery["block"]
        if block in processed_waves:
            continue
        processed_waves.add(block)
        members = [row for row in fixture["deliveries"] if row.get("block") == block]
        out_of_order = fixture["waves"][block]["kind"] == "ooo"
        if out_of_order:
            by_seq = {row["event"]["seq"]: row for row in members}
            order = fixture["waves"][block]["order"]
            assert sorted(order) == sorted(by_seq)
            members = [by_seq[seq] for seq in order]
        scheduled = []
        async with asyncio.TaskGroup() as tasks:
            for index, member in enumerate(members):
                if index and out_of_order:
                    await asyncio.sleep(0.01)
                    if index == 1 and order[0] > min(order):
                        assert not scheduled[0].done(), "The first delivery should still be waiting for its gap"
                scheduled.append(tasks.create_task(send(member)))
    assert processed_waves == set(range(len(fixture["waves"])))
