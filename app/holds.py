"""Reservation helpers for banking holds and analyst verdicts."""

from app.ledger import LedgerState, debit, credit


def reserve(ledger: LedgerState, seq: int, event: dict) -> bool:
    """Reserve exact funds and store the open reservation by sequence."""
    account_id = event.get("account_id")
    amount = event.get("amount")
    if not isinstance(amount, int) or isinstance(amount, bool):
        return False
    if not debit(ledger, account_id, amount):
        return False
    counterparty = event.get("counterparty") or {}
    ledger.reservations[seq] = {
        "account_id": account_id,
        "amount": amount,
        "rail": event.get("rail"),
        "counterparty_account_id": (
            counterparty.get("account_id") if event.get("type") == "TRANSFER" else None
        ),
        "open": True,
    }
    return True


def release(ledger: LedgerState, seq: int) -> bool:
    """Release an open reservation and return funds to the sender."""
    hold = ledger.reservations.get(seq)
    if hold is None or not hold.get("open"):
        return False
    hold["open"] = False
    credit(ledger, hold["account_id"], hold["amount"])
    return True


def capture(ledger: LedgerState, seq: int) -> bool:
    """Capture an open reservation as a final debit."""
    hold = ledger.reservations.get(seq)
    if hold is None or not hold.get("open"):
        return False
    hold["open"] = False
    if hold["rail"] == "INTERNAL":
        receiver = hold["counterparty_account_id"]
        credit(ledger, receiver, hold["amount"])
    return True
