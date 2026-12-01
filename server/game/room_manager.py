"""All rooms, in memory (spec section 6: rooms don't need to survive a restart).

Pure game logic: no sockets here. Methods raise GameError for refusals and return the rooms whose
state changed, so the socket layer (app.py) knows whom to send `room:state` to. Changes that happen
on a timer (a disconnected player dropped from the lobby) are reported through `on_change`.
Everything runs on the single asyncio event loop, so no locks are needed.

Disconnects: a player who stays disconnected for `reconnectGrace` (15 s) is treated as if they
had sent `room:leave`:
- in the lobby and on Results their seat is freed, so a dropped host or ghost players can't block
  the room;
- mid-match they forfeit (MatchFlow.forfeit): they stay listed, flagged eliminated, but are out.
- A room in which nobody is connected any more is deleted after `emptyRoomCleanup` (5 min); a join
  or a reconnect cancels that.
"""

from __future__ import annotations

import asyncio
import random
import secrets
from typing import Callable, Optional

from ..acks import GameError
from . import rules
from .flow import Clock, MatchFlow, PreparedDrawing, wall_clock_ms
from .room import Room

# Outside a match (lobby, results) leaving just frees the seat; mid-match it is a forfeit.
SEAT_FREE_PHASES = ("lobby", "results")

Scheduler = Callable[[float, Callable[[], None]], asyncio.TimerHandle]


def _default_scheduler(delay: float, callback: Callable[[], None]) -> asyncio.TimerHandle:
    return asyncio.get_running_loop().call_later(delay, callback)


def normalize_code(code: str) -> str:
    return code.strip().upper()


def is_valid_code(code: str) -> bool:
    return len(code) == rules.ROOM_CODE_LENGTH and all(ch in rules.ROOM_CODE_ALPHABET for ch in code)


class RoomManager:
    def __init__(
        self,
        empty_room_ttl_s: float = rules.TIMERS_MS["emptyRoomCleanup"] / 1000,
        scheduler: Scheduler = _default_scheduler,
        code_factory: Optional[Callable[[], str]] = None,
        reconnect_grace_s: float = rules.TIMERS_MS["reconnectGrace"] / 1000,
        clock: Clock = wall_clock_ms,
        rng: Optional[random.Random] = None,
    ) -> None:
        self.rooms: dict[str, Room] = {}
        self._user_room: dict[str, str] = {}  # user_id -> room code
        self._grace: dict[str, asyncio.TimerHandle] = {}  # user_id -> lobby drop timer
        self._ttl = empty_room_ttl_s
        self._grace_s = reconnect_grace_s
        self._schedule = scheduler
        self._new_code = code_factory or self._random_code
        # Called with a room whose state changed on a timer, so its players can be re-sent state.
        self.on_change: Optional[Callable[[Room], None]] = None
        self.flow = MatchFlow(scheduler, clock=clock, rng=rng, notify=self._notify)

    # ---- lookups ---------------------------------------------------------------------------

    def room_of(self, user_id: str) -> Optional[Room]:
        code = self._user_room.get(user_id)
        return self.rooms.get(code) if code else None

    def require_room(self, user_id: str) -> Room:
        room = self.room_of(user_id)
        if room is None:
            raise GameError("ROOM_NOT_FOUND", "You are not in a room.")
        return room

    # ---- create / join / leave -------------------------------------------------------------

    def create(self, user_id: str, username: str) -> tuple[Room, list[Room]]:
        """Creator takes seat 0 and becomes host. Returns (new room, other rooms that changed)."""
        changed = self._leave_current(user_id)
        room = Room(code=self._unique_code())
        self.rooms[room.code] = room
        room.seat_player(user_id, username)
        self._user_room[user_id] = room.code
        return room, changed

    def join(self, user_id: str, username: str, raw_code: str) -> tuple[Room, list[Room]]:
        """Seats the user at the lowest free seat. Joining the room you're already in is a no-op
        that just re-sends state (it's also the reconnect path). Returns (room, other changed)."""
        code = normalize_code(raw_code)
        room = self.rooms.get(code) if is_valid_code(code) else None
        if room is None:
            # Only echo the code back when it is well-formed (the payload can be any string).
            where = f"code {code}" if is_valid_code(code) else "that code"
            raise GameError("ROOM_NOT_FOUND", f"No room with {where}.")

        current = room.player(user_id)
        if current is not None and current.forfeited:
            raise GameError("IN_PROGRESS", "You left this match; it continues without you.")
        if current is not None:
            self.reconnect(user_id)
            return room, []

        if room.phase != "lobby":
            raise GameError("IN_PROGRESS", "That match has already started.")
        if room.is_full():
            raise GameError("ROOM_FULL", "That room is full.")

        # Validated: only now leave the old room, so a failed join never kicks you out.
        changed = self._leave_current(user_id)
        room.seat_player(user_id, username)
        self._user_room[user_id] = room.code
        self._cancel_cleanup(room)
        return room, changed

    def leave(self, user_id: str) -> Optional[Room]:
        """Frees the user's seat. Returns the room they left (if any) so it can be re-broadcast."""
        self._cancel_grace(user_id)
        code = self._user_room.pop(user_id, None)
        room = self.rooms.get(code) if code else None
        if room is None:
            return None
        if room.phase in SEAT_FREE_PHASES:
            room.remove_player(user_id)
        else:
            self.flow.forfeit(room, user_id)
        if self._is_abandoned(room):
            self._schedule_cleanup(room)
        return room

    # ---- connection ------------------------------------------------------------------------

    def set_connected(self, user_id: str, connected: bool) -> Optional[Room]:
        """Flips the player's `connected` flag. Returns the room only if the flag changed."""
        room = self.room_of(user_id)
        player = room.player(user_id) if room else None
        if player is None or player.connected == connected:
            return None
        player.connected = connected
        return room

    def disconnect(self, user_id: str) -> Optional[Room]:
        """The user's live socket went away. Returns the room if its state changed."""
        room = self.set_connected(user_id, False)
        if room is None:
            return None
        # 15 s to come back: then the seat is freed (lobby, results) or the player forfeits.
        self._schedule_grace(user_id)
        if self._is_abandoned(room):
            self._schedule_cleanup(room)
        return room

    def reconnect(self, user_id: str) -> Optional[Room]:
        """The user is back. Cancels their lobby drop and the room's cleanup. Returns the room if
        its state changed (they were flagged as disconnected)."""
        self._cancel_grace(user_id)
        room = self.room_of(user_id)
        if room is not None:
            self._cancel_cleanup(room)
        return self.set_connected(user_id, True)

    # ---- start -----------------------------------------------------------------------------

    def start(self, user_id: str) -> Room:
        room = self.require_room(user_id)
        if room.phase != "lobby":
            raise GameError("WRONG_PHASE", "The match has already started.")
        player = room.player(user_id)
        if player is None or not player.is_host:
            raise GameError("NOT_HOST", "Only the host can start.")
        if len(room.players) != rules.PLAYERS_PER_MATCH:
            raise GameError(
                "NOT_ENOUGH_PLAYERS", f"Waiting for {rules.PLAYERS_PER_MATCH} players."
            )
        if not all(p.connected for p in room.players.values()):
            raise GameError("NOT_ENOUGH_PLAYERS", "Waiting for every player to reconnect.")
        self.flow.start_prompt(room)
        return room

    # ---- match actions (rules in game/flow.py) ---------------------------------------------

    def submit_prompt(self, user_id: str, text: str) -> Room:
        room = self.require_room(user_id)
        self.flow.submit_prompt(room, user_id, text)
        return room

    def roll(self, user_id: str, round_: int) -> tuple[Room, dict[str, int]]:
        room = self.require_room(user_id)
        return room, self.flow.roll(room, user_id, round_)

    def play_again(self, user_id: str) -> Room:
        room = self.require_room(user_id)
        self.flow.play_again(room, user_id)
        if room.phase == "lobby":
            # Anyone still disconnected gets the usual lobby grace before their seat is freed.
            for p in room.seated():
                if not p.connected and p.user_id not in self._grace:
                    self._schedule_grace(p.user_id)
        return room

    def act(self, user_id: str, turn: int, action: dict) -> Room:
        room = self.require_room(user_id)
        self.flow.act(room, user_id, turn, action)
        return room

    def prepare_drawing(
        self, user_id: str, round_: int, name: str, type_: str, image: str
    ) -> PreparedDrawing:
        room = self.require_room(user_id)
        return self.flow.prepare_drawing(room, user_id, round_, name, type_, image)

    def commit_drawing(self, user_id: str, prepared: PreparedDrawing) -> Room:
        room = self.require_room(user_id)
        self.flow.commit_drawing(room, user_id, prepared)
        return room

    def submit_drawing(
        self, user_id: str, round_: int, name: str, type_: str, image: str
    ) -> Room:
        room = self.require_room(user_id)
        self.flow.submit_drawing(room, user_id, round_, name, type_, image)
        return room

    # ---- internals -------------------------------------------------------------------------

    def _notify(self, room: Room) -> None:
        if self.on_change is not None and self.rooms.get(room.code) is room:
            self.on_change(room)

    def _leave_current(self, user_id: str) -> list[Room]:
        left = self.leave(user_id)
        return [left] if left is not None and not left.is_empty() else []

    @staticmethod
    def _random_code() -> str:
        return "".join(secrets.choice(rules.ROOM_CODE_ALPHABET) for _ in range(rules.ROOM_CODE_LENGTH))

    def _unique_code(self) -> str:
        for _ in range(1000):
            code = self._new_code()
            if code not in self.rooms:
                return code
        raise RuntimeError("Could not find a free room code")

    @staticmethod
    def _is_abandoned(room: Room) -> bool:
        """True when nobody in the room is connected (an empty room counts too)."""
        return not any(p.connected for p in room.players.values())

    def _schedule_grace(self, user_id: str) -> None:
        self._cancel_grace(user_id)

        def drop_if_still_gone() -> None:
            self._grace.pop(user_id, None)
            room = self.room_of(user_id)
            player = room.player(user_id) if room else None
            if room is None or player is None or player.connected:
                return
            self.leave(user_id)
            if self.on_change is not None and not room.is_empty():
                self.on_change(room)

        self._grace[user_id] = self._schedule(self._grace_s, drop_if_still_gone)

    def _cancel_grace(self, user_id: str) -> None:
        handle = self._grace.pop(user_id, None)
        if handle is not None:
            handle.cancel()

    def _schedule_cleanup(self, room: Room) -> None:
        self._cancel_cleanup(room)
        code = room.code

        def delete_if_still_abandoned() -> None:
            current = self.rooms.get(code)
            if current is room and self._is_abandoned(room):
                self._delete(room)

        room.cleanup_timer = self._schedule(self._ttl, delete_if_still_abandoned)

    def _delete(self, room: Room) -> None:
        room.cancel_timers()
        if room.match_id:
            self.flow.images.drop_match(room.match_id)
        for player in room.seated():
            self._cancel_grace(player.user_id)
            if self._user_room.get(player.user_id) == room.code:
                del self._user_room[player.user_id]
        del self.rooms[room.code]

    @staticmethod
    def _cancel_cleanup(room: Room) -> None:
        if room.cleanup_timer is not None:
            room.cleanup_timer.cancel()
            room.cleanup_timer = None
