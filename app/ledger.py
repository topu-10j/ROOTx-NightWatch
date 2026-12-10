"""Exact-integer banking ledger state and balance operations."""

from dataclasses import dataclass, field
from typing import Dict, Set


@dataclass
class LedgerState:
    """Mutable state owned by the banking ledger pipeline."""

    balances: Dict[str, int] = field(default_factory=dict)
    frozen_accounts: Set[str] = field(default_factory=set)
    reservations: Dict[int, dict] = field(default_factory=dict)
    confirmed_fraudsters: Set[str] = field(default_factory=set)
    hold_usage: Dict[tuple, int] = field(default_factory=dict)
    records: Dict[int, dict] = field(default_factory=dict)
    opening_total: int = 0
    hold_capacity_per_hour: int = 0


def init_ledger(config: dict) -> LedgerState:
    """Initialize ledger balances and limits from a valid session config."""
    balances = {}
    opening_total = 0
    for account in config.get("accounts", []):
        account_id = account.get("account_id")
        balance = account.get("balance")
        if account_id is not None and isinstance(balance, int) and not isinstance(balance, bool):
            balances[account_id] = balance
            opening_total += balance
    return LedgerState(
        balances=balances,
        opening_total=opening_total,
        hold_capacity_per_hour=int(config.get("hold_capacity_per_hour", 0)),
    )


def available_balance(ledger: LedgerState, account_id: str) -> int:
    """Return the account balance that can still be spent."""
    return ledger.balances.get(account_id, 0)


def is_confirmed_fraud(ledger: LedgerState, payee_account_id: str) -> bool:
    """Return whether analysts have confirmed the payee as fraudulent."""
    return payee_account_id in ledger.confirmed_fraudsters


def credit(ledger: LedgerState, account_id: str, amount: int) -> bool:
    """Credit an existing account and return whether it changed state."""
    if account_id not in ledger.balances:
        return False
    if not isinstance(amount, int) or isinstance(amount, bool) or amount < 0:
        return False
    ledger.balances[account_id] += amount
    return True


def debit(ledger: LedgerState, account_id: str, amount: int) -> bool:
    """Debit an existing account without allowing a negative balance."""
    if account_id not in ledger.balances:
        return False
    if not isinstance(amount, int) or isinstance(amount, bool) or amount < 0:
        return False
    if ledger.balances[account_id] < amount:
        return False
    ledger.balances[account_id] -= amount
    return True


def process_event(event: dict, state, decide_rules) -> dict:
    """Re-export the pipeline entry point for convenient public imports."""
    from app.pipeline import process_event as pipeline_process_event

    return pipeline_process_event(event, state, decide_rules)
