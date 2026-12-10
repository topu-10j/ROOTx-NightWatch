"""Request validation boundary owned by Topu."""

from .contracts import Event, SessionConfig, ValidatedDelivery


def parse_event(body: bytes) -> ValidatedDelivery:
    """Parse one JSON object and validate it before session lookup."""
    raise NotImplementedError


def validate_accounts(event: Event, config: SessionConfig) -> None:
    """Validate source money accounts and INTERNAL targets against the session."""
    raise NotImplementedError
