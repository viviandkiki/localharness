from .session import validate_session


def check_session(expires_at, now):
    return validate_session(expires_at, now)
