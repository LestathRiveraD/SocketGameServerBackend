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
import uuid
from typing import Any, Callable, Optional

from ..acks import GameError
from . import rules
from ..images import BLANK_PNG, ImageStore, decode_drawing
from .room import Creature, Room

TYPES: tuple[str, ...] = ("rock", "paper", "scissors")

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
        images: Optional[ImageStore] = None,
    ) -> None:
        self._schedule = scheduler
        self.now_ms = clock
        self.rng = rng or random.SystemRandom()
        self.notify = notify or (lambda _room: None)
        self.images = images or ImageStore()
        # Absolute base URL for a user's drawings (set by the socket layer); "" = relative URLs.
        self.base_url_for: Callable[[str], str] = lambda _user_id: ""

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
        if room.match_id:
            self.images.drop_match(room.match_id)
        room.match_id = uuid.uuid4().hex
        room.prompts = {}
        room.rolled = {}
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

    # ---- draw ------------------------------------------------------------------------------

    def start_draw(self, room: Room, round_: int) -> None:
        room.rolled = {}
        self._enter_phase(room, "draw", round_, rules.TIMERS_MS["drawRound"])
        room.phase_timer = self._after(room, rules.TIMERS_MS["drawRound"], self._end_draw_round)

    @staticmethod
    def prompt_author(room: Room, user_id: str):
        """The player whose prompt `user_id` draws this round: seat (i + r) mod 4."""
        drawer = room.player(user_id)
        if drawer is None or room.phase != "draw":
            return None
        return room.players.get(rules.prompt_seat_for(drawer.seat, room.round))

    def assignment(self, room: Room, user_id: str) -> Optional[dict[str, Any]]:
        """`me.assignment` for room:state: only during draw, for players still in the match."""
        if room.phase != "draw" or room.player(user_id) not in room.in_match():
            return None
        author = self.prompt_author(room, user_id)
        out: dict[str, Any] = {
            "round": room.round,
            "prompt": room.prompts.get(author.user_id, "") if author else "",
        }
        if user_id in room.rolled:
            out["rolled"] = dict(room.rolled[user_id])
        return out

    def _roll_stats(self) -> dict[str, int]:
        # Dice (spec 6): HP = 19 + d31, STR = d20, SPD = d20.
        d = lambda sides: self.rng.randint(1, sides)  # noqa: E731
        return {
            "hp": rules.STATS["hpBase"] + d(rules.STATS["hpDie"]),
            "str": d(rules.STATS["strDie"]),
            "spd": d(rules.STATS["spdDie"]),
        }

    def _require_draw_round(self, room: Room, user_id: str, round_: int):
        self.require_phase(room, "draw")
        if round_ != room.round:
            raise GameError("WRONG_PHASE", "That round is over.")
        player = self.require_player(room, user_id)
        if player not in room.in_match():
            raise GameError("WRONG_PHASE", "You are no longer in this match.")
        return player

    def roll(self, room: Room, user_id: str, round_: int) -> dict[str, int]:
        """Once per round: rolling again returns the same stats."""
        self._require_draw_round(room, user_id, round_)
        if user_id not in room.rolled:
            room.rolled[user_id] = self._roll_stats()
        return dict(room.rolled[user_id])

    def submit_drawing(
        self, room: Room, user_id: str, round_: int, name: str, type_: str, image: str
    ) -> Creature:
        player = self._require_draw_round(room, user_id, round_)
        if player.done:
            raise GameError("ALREADY_SUBMITTED", "You already submitted this round.")
        if user_id not in room.rolled:
            raise GameError("NOT_ROLLED", "Roll your stats first.")
        name = name.strip()
        lo, hi = rules.LIMITS["nameMin"], rules.LIMITS["nameMax"]
        if not lo <= len(name) <= hi:
            raise GameError("INVALID_PAYLOAD", f"Names are {lo}-{hi} characters.")
        if type_ not in TYPES:
            raise GameError("INVALID_PAYLOAD", "Pick rock, paper or scissors.")
        data, ext = decode_drawing(image)
        creature = self._add_creature(room, user_id, name, type_, data, ext)
        if all(p.done for p in room.in_match()):
            self._end_draw_round(room)
        return creature

    def _add_creature(
        self, room: Room, user_id: str, name: str, type_: str, data: bytes, ext: str
    ) -> Creature:
        author = self.prompt_author(room, user_id)
        stats = room.rolled.setdefault(user_id, self._roll_stats())
        creature_id = uuid.uuid4().hex
        key = self.images.key(room.match_id, creature_id, ext)
        self.images.put(key, data, ext)
        creature = Creature(
            id=creature_id,
            owner_id=user_id,
            prompt_author_id=author.user_id if author else "",
            prompt=room.prompts.get(author.user_id, "") if author else "",
            round=room.round,
            name=name,
            type=type_,
            max_hp=stats["hp"],
            hp=stats["hp"],
            str=stats["str"],
            spd=stats["spd"],
            image_url=f"{self.base_url_for(user_id)}/images/{key}",
        )
        room.creatures.append(creature)
        player = room.player(user_id)
        if player is not None:
            player.done = True
        return creature

    def _end_draw_round(self, room: Room) -> None:
        if room.phase != "draw":
            return
        # Timeout (spec 2.4): blank canvas, "Unnamed #n", random type, auto-roll.
        for p in room.in_match():
            if not p.done:
                self._add_creature(
                    room, p.user_id, f"Unnamed #{room.round}", self.rng.choice(TYPES), BLANK_PNG, "png"
                )
        if room.round < rules.DRAW_ROUNDS:
            self.start_draw(room, room.round + 1)
        else:
            self.start_battle(room)

    # ---- battle (issue 04) -----------------------------------------------------------------

    def start_battle(self, room: Room) -> None:
        self._enter_phase(room, "battle", room.round, None)
