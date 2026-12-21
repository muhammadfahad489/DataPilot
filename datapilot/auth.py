"""Signed login tokens (JWT, HS256)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import jwt

from .store import User

ALGORITHM = "HS256"
ISSUER = "datapilot"


class AuthError(Exception):
    """The token is missing, invalid or expired."""


def create_token(user: User, secret: str, minutes: int) -> str:
    now = datetime.now(UTC)
    payload = {"sub": user.username, "role": user.role, "iss": ISSUER,
               "iat": now, "exp": now + timedelta(minutes=minutes)}
    return jwt.encode(payload, secret, algorithm=ALGORITHM)


def read_token(token: str, secret: str) -> dict:
    try:
        return jwt.decode(token, secret, algorithms=[ALGORITHM], issuer=ISSUER,
                          options={"require": ["sub", "exp", "iat", "iss"]})
    except jwt.ExpiredSignatureError:
        raise AuthError("Your session has expired. Please log in again.") from None
    except jwt.PyJWTError:
        raise AuthError("Invalid login token.") from None
