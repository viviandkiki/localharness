from datetime import datetime


class SessionExpired(Exception):
    pass


def validate_session(expires_at: datetime, now: datetime) -> bool:
    """Return whether a session remains valid."""
    if expires_at <= now:
        raise SessionExpired("session expired")
    return True
