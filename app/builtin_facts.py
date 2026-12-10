"""Event-field and built-in fact resolution owned by Topu."""

from datetime import date, datetime, timedelta

from . import features, ledger
from .contracts import MONEY_OUT, Event, Facts, SessionState
from .history import get_path

_EVENT_FIELDS = frozenset("""
type amount account_id customer.id customer.segment customer.age_band
customer.account_age_days customer.last_active_days customer.avg_monthly_out
customer.home_geo geo device_id rail memo counterparty.account_id counterparty.bank
counterparty.name counterparty.first_seen agent_id card_id merchant.id merchant.category
merchant.country entry_mode biller_category source source_country success old_device_id
new_device_id method beneficiary.account_id beneficiary.bank beneficiary.name ref_seq verdict
""".split())


def resolve_facts(event: Event, state: SessionState, names: set[str]) -> Facts:
    """Resolve enabled rule references against pre-event state."""
    facts: Facts = {}
    for name in sorted(names):
        if name.startswith("event."):
            path = name.removeprefix("event.")
            facts[name] = get_path(event, path) if path in _EVENT_FIELDS else None
        elif name.startswith("f."):
            facts[name] = features.compute_feature(name, event, state.history)
        else:
            facts[name] = _builtin(name, event, state)
    return facts


def _builtin(name: str, event: Event, state: SessionState):
    if event["type"] not in MONEY_OUT:
        return None
    if name == "account.balance":
        return ledger.available_balance(state.ledger, event["account_id"])
    if name == "txn.hour":
        return datetime.fromisoformat(event["ts"]).hour
    if name == "txn.geo_is_home":
        return event["geo"] == event["customer"]["home_geo"] if "geo" in event else None
    if name == "txn.amount_pct_of_monthly_avg":
        return event["amount"] * 100 // max(1, event["customer"]["avg_monthly_out"])
    if event["type"] != "TRANSFER":
        return None
    counterparty = event["counterparty"]
    first_seen = counterparty["first_seen"]
    if name == "counterparty.is_new":
        return first_seen is None
    if name == "counterparty.first_seen_days":
        if first_seen is not None:
            return (datetime.fromisoformat(event["ts"]).date() - date.fromisoformat(first_seen)).days
    if name == "counterparty.confirmed_fraud":
        return ledger.is_confirmed_fraud(state.ledger, counterparty["account_id"])
    if name == "counterparty.mins_since_beneficiary_add":
        timestamp = datetime.fromisoformat(event["ts"])
        additions = state.history.query(
            key="customer.id", value=event["customer"]["id"],
            types={"BENEFICIARY_ADD"}, until=timestamp,
        )
        for previous in reversed(additions):
            if previous["beneficiary"]["account_id"] == counterparty["account_id"]:
                return (timestamp - datetime.fromisoformat(previous["ts"])) // timedelta(minutes=1)
    return None
