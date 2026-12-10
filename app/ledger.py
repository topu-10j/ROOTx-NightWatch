"""Ledger initialization and public accessors owned by Yasin."""

from .contracts import DecideRules, DecisionBody, Event, LedgerState, SessionConfig, SessionState


class LedgerError(Exception):
    """A broken ledger or collaborator contract."""


def init_ledger(config: SessionConfig) -> LedgerState:
    """Create a session's ledger with its opening balances."""
    accounts = config.get("accounts")
    if not isinstance(accounts, list):
        raise LedgerError("session config accounts must be a list")
    balances: dict[str, int] = {}
    for account in accounts:
        if not isinstance(account, dict):
            raise LedgerError("account config must be an object")
        account_id = account.get("account_id")
        balance = account.get("balance")
        if not isinstance(account_id, str):
            raise LedgerError("account_id must be a string")
        if not isinstance(balance, int) or isinstance(balance, bool) or balance < 0:
            raise LedgerError("account balance must be a non-negative integer")
        if account_id in balances:
            raise LedgerError("duplicate account_id")
        balances[account_id] = balance
    return LedgerState(balances=balances)


def available_balance(ledger: LedgerState, account_id: str) -> int:
    """Return the account's balance available to spend."""
    return ledger.balances.get(account_id, 0)


def is_confirmed_fraud(ledger: LedgerState, payee_id: str) -> bool:
    """Read whether a prior verdict has confirmed this transfer payee as fraud."""
    return payee_id in ledger.confirmed_fraud_payees


def credit(ledger: LedgerState, account_id: str, amount: int) -> bool:
    """Credit an existing account and return whether it changed state."""
    if not isinstance(account_id, str):
        raise LedgerError("credit account_id must be a string")
    if not isinstance(amount, int) or isinstance(amount, bool) or amount < 0:
        raise LedgerError("credit amount must be a non-negative integer")
    if account_id not in ledger.balances:
        return False
    ledger.balances[account_id] += amount
    return True


def debit(ledger: LedgerState, account_id: str, amount: int) -> bool:
    """Debit an existing account without allowing a negative balance."""
    if not isinstance(account_id, str):
        raise LedgerError("debit account_id must be a string")
    if not isinstance(amount, int) or isinstance(amount, bool) or amount < 0:
        raise LedgerError("debit amount must be a non-negative integer")
    if account_id not in ledger.balances or ledger.balances[account_id] < amount:
        return False
    ledger.balances[account_id] -= amount
    return True


def process_event(event: Event, state: SessionState, decide_rules: DecideRules) -> DecisionBody:
    """Re-export the pipeline entry point for convenient public imports."""
    from app.pipeline import process_event as pipeline_process_event

    return pipeline_process_event(event, state, decide_rules)
