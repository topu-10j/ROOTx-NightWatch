"""Ledger initialization and public accessors owned by Yasin."""

from .contracts import LedgerState, SessionConfig


def init_ledger(config: SessionConfig) -> LedgerState:
    """Create a session's ledger with its opening balances."""
    raise NotImplementedError


def available_balance(ledger: LedgerState, account_id: str) -> int:
    """Return the account's balance available to spend."""
    raise NotImplementedError


def is_confirmed_fraud(ledger: LedgerState, payee_id: str) -> bool:
    """Read whether a prior verdict has confirmed this transfer payee as fraud."""
    raise NotImplementedError
