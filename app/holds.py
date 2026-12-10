"""Reservation and resolution boundary owned by Yasin."""

from .contracts import Hold, LedgerState, Verdict


def reserve_hold(ledger: LedgerState, seq: int, hold: Hold) -> None:
    """Reserve the sender's funds for a qualifying final HOLD."""
    raise NotImplementedError


def resolve_hold(ledger: LedgerState, ref_seq: int, verdict: Verdict) -> None:
    """Apply the money effect of a verdict to an open reservation."""
    raise NotImplementedError
