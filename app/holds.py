"""Reservation and resolution boundary owned by Yasin.

ASSUMPTIONS: Resolved holds have no further money effect; the pipeline still
confirms a transfer payee when a later FRAUD verdict arrives.
"""

from .contracts import Hold, LedgerState, Verdict
from .ledger import LedgerError, credit, debit


def reserve_hold(ledger: LedgerState, seq: int, hold: Hold) -> None:
    """Reserve the sender's funds for a qualifying final HOLD."""
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
        raise LedgerError("hold sequence must be a positive integer")
    if seq in ledger.open_holds or seq in ledger.verdicts:
        raise LedgerError("sequence already has a hold or verdict")
    if not isinstance(hold.account_id, str):
        raise LedgerError("hold account_id must be a string")
    if not isinstance(hold.amount, int) or isinstance(hold.amount, bool) or hold.amount < 1:
        raise LedgerError("hold amount must be a positive integer")
    if hold.internal_target is not None and not isinstance(hold.internal_target, str):
        raise LedgerError("hold internal_target must be a string or None")
    if not debit(ledger, hold.account_id, hold.amount):
        raise LedgerError("hold cannot reserve unavailable funds")
    ledger.open_holds[seq] = hold


def resolve_hold(ledger: LedgerState, ref_seq: int, verdict: Verdict) -> None:
    """Apply the money effect of a verdict to an open reservation."""
    if not isinstance(ref_seq, int) or isinstance(ref_seq, bool) or ref_seq < 1:
        raise LedgerError("verdict ref_seq must be a positive integer")
    if not isinstance(verdict, str) or verdict not in {"FRAUD", "LEGIT"}:
        raise LedgerError("verdict must be FRAUD or LEGIT")
    if ref_seq in ledger.verdicts:
        return
    hold = ledger.open_holds.get(ref_seq)
    if hold is None:
        return
    if hold.account_id not in ledger.balances:
        raise LedgerError("held account is missing from ledger")
    if not isinstance(hold.amount, int) or isinstance(hold.amount, bool) or hold.amount < 1:
        raise LedgerError("held amount must be a positive integer")

    if verdict == "FRAUD":
        if not credit(ledger, hold.account_id, hold.amount):
            raise LedgerError("held account could not be credited")
    elif hold.internal_target is not None:
        if hold.internal_target not in ledger.balances:
            raise LedgerError("INTERNAL transfer receiver is missing from ledger")
        if not credit(ledger, hold.internal_target, hold.amount):
            raise LedgerError("INTERNAL transfer receiver could not be credited")

    del ledger.open_holds[ref_seq]
    ledger.verdicts[ref_seq] = verdict
