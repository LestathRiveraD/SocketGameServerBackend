"""Sockets are mapped to users, not the other way round (spec section 5, "Connection and auth").

One live socket per user: a new connection for the same user replaces the old one. Everything here
runs on the single asyncio event loop, so plain dicts are safe without locks.
"""

from __future__ import annotations

from typing import Optional

from .auth import User


class Sessions:
    def __init__(self) -> None:
        self._sid_to_user: dict[str, User] = {}
        self._user_to_sid: dict[str, str] = {}

    def attach(self, sid: str, user: User) -> Optional[str]:
        """Maps sid to user. Returns the user's previous sid if it is being replaced."""
        previous = self._user_to_sid.get(user.user_id)
        self._sid_to_user[sid] = user
        self._user_to_sid[user.user_id] = sid
        if previous is not None and previous != sid:
            return previous
        return None

    def detach(self, sid: str) -> tuple[Optional[User], bool]:
        """Forgets sid. Returns (user, was_current): was_current is False for a replaced socket,
        whose late disconnect must not mark the user as gone."""
        user = self._sid_to_user.pop(sid, None)
        if user is None:
            return None, False
        if self._user_to_sid.get(user.user_id) == sid:
            del self._user_to_sid[user.user_id]
            return user, True
        return user, False

    def user_for(self, sid: str) -> Optional[User]:
        return self._sid_to_user.get(sid)

    def sid_for(self, user_id: str) -> Optional[str]:
        return self._user_to_sid.get(user_id)

    def is_online(self, user_id: str) -> bool:
        return user_id in self._user_to_sid

    def __len__(self) -> int:
        return len(self._user_to_sid)
