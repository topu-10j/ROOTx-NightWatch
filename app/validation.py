"""Request validation boundary owned by Topu."""

import json
import math
import re
from datetime import date, datetime
from types import NoneType
from typing import Literal, NotRequired, TypeAliasType, get_args, get_origin, is_typeddict

from .contracts import (
    MONEY_IN, MONEY_OUT, Event, SessionConfig, ValidatedDelivery,
    ValidationError, WireEvent,
)

_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\+06:00")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_TIME_FIELDS = {"ts", "received_at", "night_start", "night_end"}
_POSITIVE = {"seq", "ref_seq", "amount", "gap_timeout_ms"}
_NONNEGATIVE = {
    "balance", "avg_monthly_out", "last_active_days", "account_age_days",
    "hold_capacity_per_hour",
}
_EVENT_TYPES = {
    get_args(model.__annotations__["type"])[0]: model
    for model in get_args(WireEvent.__value__)
}


def _json_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON member")
    return result


def _json_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON number")
    return value


def _validate_value(value, model, field: str):
    if isinstance(model, TypeAliasType):
        model = model.__value__
    kind = get_origin(model)
    options = get_args(model)
    if kind is NotRequired:
        return _validate_value(value, options[0], field)
    if NoneType in options:
        if value is None:
            return None
        model = options[0]
        kind = get_origin(model)
    if value is None:
        raise ValidationError("MISSING_FIELD")
    if is_typeddict(model):
        return _validate_object(value, model)
    if kind is list:
        if type(value) is not list:
            raise ValidationError("INVALID_FIELD")
        return [_validate_value(item, options[0], field) for item in value]
    if kind is Literal:
        if type(value) is not str or value not in options:
            raise ValidationError("INVALID_FIELD")
        return value
    if type(value) is not model:
        raise ValidationError("INVALID_FIELD")
    if (field in _POSITIVE and value <= 0) or (field in _NONNEGATIVE and value < 0):
        raise ValidationError("INVALID_FIELD")
    if (field == "id" or field.endswith("_id")) and not value:
        raise ValidationError("INVALID_FIELD")
    try:
        if field in _TIME_FIELDS:
            if not _TIMESTAMP.fullmatch(value):
                raise ValueError
            datetime.fromisoformat(value)
        elif field == "first_seen":
            if not _DATE.fullmatch(value):
                raise ValueError
            date.fromisoformat(value)
    except ValueError as error:
        raise ValidationError("INVALID_FIELD") from error
    return value


def _validate_object(value, model) -> dict:
    if type(value) is not dict:
        raise ValidationError("INVALID_FIELD")
    if not model.__required_keys__ <= value.keys():
        raise ValidationError("MISSING_FIELD")
    return {
        key: _validate_value(value[key], field_type, key)
        for key, field_type in model.__annotations__.items()
        if key in value
    }


def parse_event(body: bytes) -> ValidatedDelivery:
    """Parse one JSON object and validate it before session lookup."""
    try:
        payload = json.loads(
            body.decode("utf-8"), object_pairs_hook=_json_object,
            parse_float=_json_float, parse_constant=_json_float,
        )
        # Escaped lone surrogates parse successfully but cannot be sent as UTF-8.
        json.dumps(payload, ensure_ascii=False).encode("utf-8")
    except (ValueError, RecursionError) as error:
        raise ValidationError("MALFORMED_JSON") from error
    if not isinstance(payload, dict):
        raise ValidationError("MALFORMED_JSON")
    event_type = payload.get("type")
    if event_type is None:
        raise ValidationError("MISSING_FIELD")
    if type(event_type) is not str:
        raise ValidationError("INVALID_FIELD")
    if event_type not in _EVENT_TYPES:
        raise ValidationError("UNKNOWN_TYPE")
    event = _validate_object(payload, _EVENT_TYPES[event_type])
    if event["received_at"] < event["ts"]:
        raise ValidationError("INVALID_FIELD")
    if event_type == "SESSION_START":
        config = event["config"]
        accounts = config["accounts"]
        if (event["seq"] != 1 or config["night_start"] >= config["night_end"]
                or len({a["account_id"] for a in accounts}) != len(accounts)
                or len({a["customer_id"] for a in accounts}) != len(accounts)):
            raise ValidationError("INVALID_FIELD")
    return ValidatedDelivery(payload, event)


def validate_accounts(event: Event, config: SessionConfig) -> None:
    """Validate source money accounts and INTERNAL targets against the session."""
    if event["type"] not in MONEY_IN and event["type"] not in MONEY_OUT:
        return
    accounts = {account["account_id"]: account["customer_id"] for account in config["accounts"]}
    account_id = event["account_id"]
    if account_id not in accounts or (
        event.get("rail") == "INTERNAL" and event["counterparty"]["account_id"] not in accounts
    ):
        raise ValidationError("UNKNOWN_ACCOUNT")
    if accounts[account_id] != event["customer"]["id"]:
        raise ValidationError("INVALID_FIELD")
