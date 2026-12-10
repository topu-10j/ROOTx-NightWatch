"""Concurrent service checks against independently computed balances."""

import asyncio
from time import perf_counter

import pytest

from test_integration import ACK, anyio_backend, judge, money, start, transfer

pytestmark = [pytest.mark.integration, pytest.mark.anyio]


async def test_three_isolated_sessions_with_30_out_of_order_payments_each(judge):
    # Identical account and customer IDs across nights must keep distinct balances.
    opening = {"mini-rush-1": 1000, "mini-rush-2": 1700, "mini-rush-3": 150}
    async with asyncio.TaskGroup() as tasks:
        for sid, balance in opening.items():
            tasks.create_task(judge.expect(start(sid, balance=balance), ACK))

    began = perf_counter()
    async with asyncio.TaskGroup() as tasks:
        for seq in range(31, 1, -1):
            for sid, balance in opening.items():
                paid = min(seq - 1, balance // 100)
                remaining = balance - paid * 100
                if seq - 1 <= balance // 100:
                    expected = money("APPROVE", remaining, facts={})
                else:
                    expected = money("DECLINE", remaining, reason="INSUFFICIENT_FUNDS")
                tasks.create_task(judge.expect(transfer(sid, seq, 100), expected))
    elapsed = perf_counter() - began
    assert elapsed < 8, f"90-request burst took {elapsed:.3f}s"
