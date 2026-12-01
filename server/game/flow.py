"""The match state machine (spec sections 2 and 6): prompt -> draw 1..3 -> battle -> results.

Pure game logic, no sockets. Client actions call the public methods and get GameError for refusals;
the socket layer then broadcasts `room:state`. Timer callbacks change the room on their own, so
they report it through `notify(room)` and the socket layer broadcasts from there.

Every phase change goes through `_enter_phase`, which clears the phase timers and bumps
`room.phase_seq`; a timer that fires for an older phase sees a different seq and does nothing.
The clock, RNG and scheduler are injected so tests can play a whole match instantly.
"""

from __future__ import annotations

import random
import time
from typing import Callable, Optional

from ..acks import GameError
from . import rules
from .room import Room

Scheduler = Callable[[float, Callable[[], None]], object]
Clock = Callable[[], int]


def wall_clock_ms() -> int:
    return int(time.time() * 1000)


class MatchFlow:
    def __init__(
        self,
        scheduler: Scheduler,
        clock: Clock = wall_clock_ms,
        rng: Optional[random.Random] = None,
        notify: Optional[Callable[[Room], None]] = None,
    ) -> None:
        self._schedule = scheduler
        self.now_ms = clock
        self.rng = rng or random.SystemRandom()
        self.notify = notify or (lambda _room: None)

    # ---- helpers ---------------------------------------------------------------------------

    def _enter_phase(self, room: Room, phase: str, round_: int, duration_ms: Optional[int]) -> None:
        room.cancel_phase_timers()
        room.phase_seq += 1
        room.phase = phase  # type: ignore[assignment]
        room.round = round_
        room.phase_ends_at = self.now_ms() + duration_ms if duration_ms is not None else None
        for p in room.players.values():
            p.done = False

    def _after(self, room: Room, delay_ms: float, fn: Callable[[Room], None]) -> object:
        """Runs fn(room) after delay_ms, unless the phase changed meanwhile; then notifies."""
        seq = room.phase_seq

        def fire() -> None:
            if room.phase_seq != seq:
                return
            fn(room)
            self.notify(room)

        return self._schedule(delay_ms / 1000, fire)

    @staticmethod
    def require_phase(room: Room, phase: str) -> None:
        if room.phase != phase:
            raise GameError("WRONG_PHASE", f"That only works during the {phase} phase.")

    @staticmethod
    def require_player(room: Room, user_id: str):
        player = room.player(user_id)
        if player is None:
            raise GameError("ROOM_NOT_FOUND", "You are not in this room.")
        return player

    # ---- prompt ----------------------------------------------------------------------------

    def start_prompt(self, room: Room) -> None:
        room.prompts = {}
        room.creatures = []
        for p in room.players.values():
            p.eliminated = False
        self._enter_phase(room, "prompt", 0, rules.TIMERS_MS["prompt"])
        room.phase_timer = self._after(room, rules.TIMERS_MS["prompt"], self._end_prompt)

    def submit_prompt(self, room: Room, user_id: str, text: str) -> None:
        self.require_phase(room, "prompt")
        player = self.require_player(room, user_id)
        text = text.strip()
        lo, hi = rules.LIMITS["promptMin"], rules.LIMITS["promptMax"]
        if not lo <= len(text) <= hi:
            raise GameError("INVALID_PAYLOAD", f"Prompts are {lo}-{hi} characters.")
        if player.done:
            raise GameError("ALREADY_SUBMITTED", "You already sent a prompt.")
        room.prompts[user_id] = text
        player.done = True
        if all(p.done for p in room.in_match()):
            self._end_prompt(room)

    def _end_prompt(self, room: Room) -> None:
        if room.phase != "prompt":
            return
        for p in room.seated():
            if p.user_id not in room.prompts:
                room.prompts[p.user_id] = self.rng.choice(rules.FALLBACK_PROMPTS)
        self.start_draw(room, 1)

    # ---- draw (issue 03) -------------------------------------------------------------------

    def start_draw(self, room: Room, round_: int) -> None:
        self._enter_phase(room, "draw", round_, rules.TIMERS_MS["drawRound"])
