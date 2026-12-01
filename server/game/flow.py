"""The match state machine (spec sections 2 and 6): prompt -> draw 1..3 -> battle -> results.

Pure game logic, no sockets. Client actions call the public methods and get GameError for refusals;
the socket layer then broadcasts `room:state`. Timer callbacks change the room on their own, so
they report it through `notify(room)` and the socket layer broadcasts from there.

Every phase change goes through `_enter_phase`, which clears the phase timers and bumps
`room.phase_seq`; a timer that fires for an older phase sees a different seq and does nothing.
The clock, RNG and scheduler are injected so tests can play a whole match instantly.
"""

from __future__ import annotations

import logging
import random
import time
import uuid
from typing import Any, Callable, Optional

from ..acks import GameError
from . import rules
from dataclasses import dataclass

from ..images import BLANK_PNG, ImageStore, decode_drawing
from .battle import BattleSnapshot, resolve_turn, timer_winners
from .room import BattleRuntime, Creature, Room

TYPES: tuple[str, ...] = ("rock", "paper", "scissors")

# How long clients spend animating a resolved turn (apps/web/src/store/useStore.ts: PLAYBACK_MS,
# PLAYBACK_TAIL_MS). The next turn's 30 s only starts after it, so nobody times out mid-animation.
PLAYBACK_MS_PER_EVENT = 800
PLAYBACK_TAIL_MS = 400


@dataclass(frozen=True)
class PreparedDrawing:
    """A checked drawing:submit, before its image is stored (see MatchFlow.prepare_drawing)."""

    round: int
    name: str
    type: str
    data: bytes
    ext: str
    creature_id: str
    key: str


def playback_ms(event_count: int) -> int:
    return event_count * PLAYBACK_MS_PER_EVENT + PLAYBACK_TAIL_MS

log = logging.getLogger("sketchmon")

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
        # Called once when a match reaches results (the AWS save hooks in here). It must not
        # block: errors are logged and the results still show.
        self.on_match_end: Callable[[Room], None] = lambda _room: None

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
        room.started_at = self.now_ms()
        room.prompts = {}
        room.rolled = {}
        room.creatures = []
        room.battle = None
        room.results = None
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

    def prepare_drawing(
        self, room: Room, user_id: str, round_: int, name: str, type_: str, image: str
    ) -> PreparedDrawing:
        """Checks a drawing:submit and decodes its image, without changing the room. The socket
        layer then stores the image (S3 upload, awaited) and calls `commit_drawing`."""
        self._check_can_submit(room, user_id, round_)
        name = name.strip()
        lo, hi = rules.LIMITS["nameMin"], rules.LIMITS["nameMax"]
        if not lo <= len(name) <= hi:
            raise GameError("INVALID_PAYLOAD", f"Names are {lo}-{hi} characters.")
        if type_ not in TYPES:
            raise GameError("INVALID_PAYLOAD", "Pick rock, paper or scissors.")
        data, ext = decode_drawing(image)
        creature_id = uuid.uuid4().hex
        key = self.images.key(room.match_id, creature_id, ext)
        return PreparedDrawing(round_, name, type_, data, ext, creature_id, key)

    def commit_drawing(self, room: Room, user_id: str, prepared: PreparedDrawing) -> Creature:
        """Adds the creature once its image is stored. Checks again: the round may have ended
        (timer, forfeit) while the upload was running."""
        self._check_can_submit(room, user_id, prepared.round)
        creature = self._add_creature(
            room, user_id, prepared.name, prepared.type, prepared.data, prepared.ext,
            creature_id=prepared.creature_id, key=prepared.key, stored=True,
        )
        if all(p.done for p in room.in_match()):
            self._end_draw_round(room)
        return creature

    def submit_drawing(
        self, room: Room, user_id: str, round_: int, name: str, type_: str, image: str
    ) -> Creature:
        """prepare + store synchronously + commit (in-memory store, tests)."""
        prepared = self.prepare_drawing(room, user_id, round_, name, type_, image)
        self.images.put(prepared.key, prepared.data, prepared.ext)
        return self.commit_drawing(room, user_id, prepared)

    def _check_can_submit(self, room: Room, user_id: str, round_: int) -> None:
        player = self._require_draw_round(room, user_id, round_)
        if player.done:
            raise GameError("ALREADY_SUBMITTED", "You already submitted this round.")
        if user_id not in room.rolled:
            raise GameError("NOT_ROLLED", "Roll your stats first.")

    def _add_creature(
        self,
        room: Room,
        user_id: str,
        name: str,
        type_: str,
        data: bytes,
        ext: str,
        creature_id: Optional[str] = None,
        key: Optional[str] = None,
        stored: bool = False,
    ) -> Creature:
        author = self.prompt_author(room, user_id)
        stats = room.rolled.setdefault(user_id, self._roll_stats())
        creature_id = creature_id or uuid.uuid4().hex
        key = key or self.images.key(room.match_id, creature_id, ext)
        if not stored:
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
            image_url=self.images.url(key, self.base_url_for(user_id)),
            image_key=key,
            created_at=self.now_ms(),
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

    # ---- battle ----------------------------------------------------------------------------

    def roster(self, room: Room, user_id: str) -> list[Creature]:
        return sorted((c for c in room.creatures if c.owner_id == user_id), key=lambda c: c.round)

    def snapshot(self, room: Room) -> BattleSnapshot:
        b = room.battle
        assert b is not None
        return BattleSnapshot(
            rosters={p.user_id: self.roster(room, p.user_id) for p in room.seated()},
            active=dict(b.active),
            alive_players=list(b.alive),
        )

    def start_battle(self, room: Room) -> None:
        self._enter_phase(room, "battle", room.round, None)
        now = self.now_ms()
        alive = [p.user_id for p in room.in_match() if self.roster(room, p.user_id)]
        room.battle = BattleRuntime(
            turn=0,
            turn_ends_at=now,
            battle_ends_at=now + rules.TIMERS_MS["battleTotal"],
            active={uid: self.roster(room, uid)[0].id for uid in alive},
            alive=alive,
        )
        for p in room.seated():
            p.eliminated = p.user_id not in alive
        if len(alive) <= 1:
            self.finish(room, alive, "forfeit")
            return
        room.battle_timer = self._after(room, rules.TIMERS_MS["battleTotal"], self._battle_timeout)
        self._next_turn(room, 0)

    def _next_turn(self, room: Room, playback: int) -> None:
        b = room.battle
        assert b is not None
        b.turn += 1
        b.actions = {}
        delay = playback + rules.TIMERS_MS["battleTurn"]
        b.turn_ends_at = self.now_ms() + delay
        for p in room.players.values():
            p.done = False
        turn = b.turn

        def timeout(r: Room) -> None:
            if r.battle is not None and r.battle.turn == turn and not r.battle.over:
                self._resolve(r)  # players who didn't act auto-attack a random opponent

        if room.turn_timer is not None:
            room.turn_timer.cancel()  # type: ignore[union-attr]
        room.turn_timer = self._after(room, delay, timeout)

    def act(self, room: Room, user_id: str, turn: int, action: dict[str, Any]) -> None:
        self.require_phase(room, "battle")
        b = room.battle
        assert b is not None
        player = self.require_player(room, user_id)
        if turn != b.turn or b.over:
            raise GameError("WRONG_PHASE", "That turn is over.")
        if user_id not in b.alive:
            raise GameError("WRONG_PHASE", "You are spectating.")
        if user_id in b.actions:
            raise GameError("ALREADY_SUBMITTED", "You already acted this turn.")
        if action["kind"] == "attack":
            target = action.get("targetPlayerId")
            if target == user_id or target not in b.alive:
                raise GameError("INVALID_PAYLOAD", "Pick an opponent who is still in.")
        else:
            to = next((c for c in self.roster(room, user_id) if c.id == action.get("creatureId")), None)
            if to is None or to.hp <= 0 or to.id == b.active.get(user_id):
                raise GameError("INVALID_PAYLOAD", "You can only switch to an alive bench creature.")
        b.actions[user_id] = dict(action)
        player.done = True
        if all(uid in b.actions for uid in b.alive):
            self._resolve(room)

    def _resolve(self, room: Room) -> None:
        b = room.battle
        if b is None or b.over or room.phase != "battle":
            return
        result = resolve_turn(self.snapshot(room), b.actions, self.rng.random)
        hp = {c.id: c.hp for cs in result.snapshot.rosters.values() for c in cs}
        for c in room.creatures:
            c.hp = hp.get(c.id, c.hp)
        b.active = dict(result.snapshot.active)
        b.alive = list(result.snapshot.alive_players)
        b.last_events = result.events
        for p in room.seated():
            p.eliminated = p.user_id not in b.alive
        # battle:turn goes out right before room:state; it drives the client's animations.
        room.outbox.append(("battle:turn", {"turn": b.turn, "events": result.events}))
        playback = playback_ms(len(result.events))
        if result.winner_ids is not None:
            self._end_by_knockout(room, result.winner_ids, playback)
        else:
            self._next_turn(room, playback)

    def _end_by_knockout(self, room: Room, winner_ids: list[str], playback: int) -> None:
        b = room.battle
        assert b is not None
        b.over = True
        if room.turn_timer is not None:
            room.turn_timer.cancel()  # type: ignore[union-attr]
            room.turn_timer = None
        for p in room.players.values():
            p.done = False
        # Let the final KO play out before Results replaces the battle screen.
        room.phase_timer = self._after(room, playback, lambda r: self.finish(r, winner_ids, "knockout"))

    def _battle_timeout(self, room: Room) -> None:
        if room.battle is None or room.battle.over:
            return
        self.finish(room, timer_winners(self.snapshot(room)), "timer")

    # ---- forfeits ---------------------------------------------------------------------------

    def forfeit(self, room: Room, user_id: str) -> None:
        """A player left mid-match (room:leave, or 15 s without reconnecting)."""
        if room.phase not in ("prompt", "draw", "battle"):
            return
        player = room.forfeit(user_id)
        if player is None:
            return
        if room.phase == "prompt" and user_id not in room.prompts:
            # Their prompt is still drawn (spec), so give them one now.
            room.prompts[user_id] = self.rng.choice(rules.FALLBACK_PROMPTS)
        b = room.battle
        if room.phase == "battle" and b is not None:
            b.alive = [uid for uid in b.alive if uid != user_id]
            b.actions.pop(user_id, None)

        remaining = room.in_match()
        if len(remaining) <= 1:
            if room.phase == "battle" and b is not None and b.over:
                return  # a knockout is already decided; let it finish
            self.finish(room, [p.user_id for p in remaining], "forfeit")
            return
        # Whoever is left may now all be done: move on without waiting for the timer.
        if room.phase == "prompt" and all(p.done for p in remaining):
            self._end_prompt(room)
        elif room.phase == "draw" and all(p.done for p in remaining):
            self._end_draw_round(room)
        elif room.phase == "battle" and b is not None and not b.over:
            if b.alive and all(uid in b.actions for uid in b.alive):
                self._resolve(room)

    # ---- results ---------------------------------------------------------------------------

    def finish(self, room: Room, winner_ids: list[str], ended_by: str) -> None:
        if room.phase not in ("battle", "draw", "prompt"):
            return
        self._enter_phase(room, "results", room.round, None)
        room.results = {"winnerIds": list(winner_ids), "endedBy": ended_by}
        try:
            self.on_match_end(room)
        except Exception:  # noqa: BLE001 - a failed save must never break the results screen
            log.exception("saving match %s failed", room.match_id)

    def play_again(self, room: Room, user_id: str) -> None:
        """Host only, from results: same 4 players -> prompt; fewer than 4 -> lobby (spec 2.6)."""
        self.require_phase(room, "results")
        player = self.require_player(room, user_id)
        if not player.is_host:
            raise GameError("NOT_HOST", "Only the host can start again.")
        room.drop_forfeited()
        everyone_here = len(room.players) == rules.PLAYERS_PER_MATCH and all(
            p.connected for p in room.players.values()
        )
        if everyone_here:
            self.start_prompt(room)
        else:
            self.back_to_lobby(room)

    def back_to_lobby(self, room: Room) -> None:
        if room.match_id:
            self.images.drop_match(room.match_id)
        room.match_id = ""
        room.prompts, room.rolled, room.creatures = {}, {}, []
        room.battle, room.results = None, None
        for p in room.players.values():
            p.eliminated = False
        self._enter_phase(room, "lobby", 0, None)
