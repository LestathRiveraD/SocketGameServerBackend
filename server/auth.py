"""JWT checks (spec section 6): payload { sub: userId, username }, HS256, 7-day expiry.

The REST API (Role D) issues the real tokens. Until it exists, the dev-only /dev/token route
(see http_app.py) and scripts/mint_token.py use `mint_token` with the same secret and shape.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any, Mapping, Optional

import jwt

from .game import rules

ALGORITHM = "HS256"
TOKEN_TTL_S = 7 * 24 * 60 * 60
_USERNAME_RE = re.compile(rules.LIMITS["usernamePattern"])


class AuthError(Exception):
    """The token is missing, malformed, expired or signed with another secret."""


@dataclass(frozen=True)
class User:
    user_id: str
    username: str


def verify_token(token: Any, secret: str) -> User:
    if not isinstance(token, str) or not token:
        raise AuthError("Missing token.")
    try:
        claims = jwt.decode(
            token,
            secret,
            algorithms=[ALGORITHM],
            options={"require": ["sub", "exp"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise AuthError("Token expired.") from exc
    except jwt.PyJWTError as exc:
        raise AuthError("Invalid token.") from exc
    sub, username = claims.get("sub"), claims.get("username")
    if not isinstance(sub, str) or not sub or not isinstance(username, str) or not username:
        raise AuthError("Token is missing sub or username.")
    return User(user_id=sub, username=username)


def token_from_auth(auth: Optional[Mapping[str, Any]]) -> Any:
    """Socket.IO clients send `io(url, { auth: { token } })`; the server gets that dict."""
    return auth.get("token") if isinstance(auth, Mapping) else None


def validate_username(username: Any) -> Optional[str]:
    """Returns an error message, or None when the username is valid (same rules as the client)."""
    lim = rules.LIMITS
    if not isinstance(username, str):
        return "Username is required."
    if not lim["usernameMin"] <= len(username) <= lim["usernameMax"]:
        return f"Username must be {lim['usernameMin']}-{lim['usernameMax']} characters."
    if not _USERNAME_RE.match(username):
        return "Username can only use letters, numbers and _."
    return None


def dev_user_id(username: str) -> str:
    """Stable id per username for dev logins, so a re-login keeps the same seat and gallery."""
    return f"u_{username.lower()}"


def mint_token(user: User, secret: str, ttl_s: int = TOKEN_TTL_S, now: Optional[float] = None) -> str:
    issued = int(now if now is not None else time.time())
    payload = {"sub": user.user_id, "username": user.username, "iat": issued, "exp": issued + ttl_s}
    return jwt.encode(payload, secret, algorithm=ALGORITHM)
