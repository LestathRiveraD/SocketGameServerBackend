"""The Room model: seats, phase data and timer handles. Phase logic lives in game/flow.py."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Optional

from . import rules
from .rules import Phase

PHASE_TIMERS: tuple[str, ...] = ("phase_timer", "turn_timer", "battle_timer")


@dataclass
class Player:
    user_id: str
    username: str
    seat: int
    is_host: bool = False
    connected: bool = True
    eliminated: bool = False  # battle only
    done: bool = False  # submitted in the current phase/round
    forfeited: bool = False  # left mid-match: keeps the seat (for Results) but is out of play


@dataclass
class Creature:
    """Same fields as `Creature` in packages/shared/src/types.ts (filled in by the draw issue)."""

    id: str
    owner_id: str
    prompt_author_id: str
    prompt: str
    round: int
    name: str
    type: str
    max_hp: int
    hp: int
    str: int
    spd: int
    image_url: str
    image_key: str = ""  # where the drawing is stored (S3 key, or the in-memory store's key)
    created_at: int = 0  # epoch ms, when it was submitted


@dataclass
class BattleRuntime:
    """Live battle bookkeeping. Creature HP lives on Room.creatures (the resolver works on copies
    and the flow writes the HP back after each turn)."""

    turn: int
    turn_ends_at: int  # epoch ms
    battle_ends_at: int  # epoch ms
    active: dict[str, str]  # player_id -> creature id
    alive: list[str]  # player ids still in the battle
    actions: dict[str, dict[str, Any]] = field(default_factory=dict)  # this turn
    last_events: list[dict[str, Any]] = field(default_factory=list)
    over: bool = False  # knockout decided; results show after the last playback


@dataclass
class Room:
    code: str
    phase: Phase = "lobby"
    round: int = 0
    phase_ends_at: Optional[int] = None  # epoch ms
    players: dict[int, Player] = field(default_factory=dict)  # seat -> player
    creatures: list[Creature] = field(default_factory=list)
    prompts: dict[str, str] = field(default_factory=dict)  # author user_id -> prompt text
    started_at: int = 0  # epoch ms the current match started (prompt phase)
    match_id: str = ""  # new for every match (Play again too); prefixes the drawing keys
    rolled: dict[str, dict[str, int]] = field(default_factory=dict)  # this round, by drawer
    battle: Optional[BattleRuntime] = None
    results: Optional[dict[str, Any]] = None  # {"winnerIds": [...], "endedBy": ...}
    # Room-wide events (e.g. battle:turn) to emit before the next room:state broadcast.
    outbox: list[tuple[str, Any]] = field(default_factory=list)
    # Bumped on every phase change; a timer scheduled for an older phase does nothing.
    phase_seq: int = 0
    # Timer handles. Every one is cancelled on each phase change and when the room closes.
    phase_timer: Optional[asyncio.TimerHandle] = None
    turn_timer: Optional[asyncio.TimerHandle] = None
    battle_timer: Optional[asyncio.TimerHandle] = None
    cleanup_timer: Optional[asyncio.TimerHandle] = None

    # ---- seats -----------------------------------------------------------------------------

    def player(self, user_id: str) -> Optional[Player]:
        return next((p for p in self.players.values() if p.user_id == user_id), None)

    def seated(self) -> list[Player]:
        return [self.players[s] for s in sorted(self.players)]

    def in_match(self) -> list[Player]:
        """Seated players still playing this match (not forfeited)."""
        return [p for p in self.seated() if not p.forfeited]

    def is_full(self) -> bool:
        return len(self.players) >= rules.PLAYERS_PER_MATCH

    def is_empty(self) -> bool:
        return not self.players

    def lowest_free_seat(self) -> Optional[int]:
        return next((s for s in range(rules.PLAYERS_PER_MATCH) if s not in self.players), None)

    def host(self) -> Optional[Player]:
        return next((p for p in self.players.values() if p.is_host), None)

    def seat_player(self, user_id: str, username: str) -> Player:
        seat = self.lowest_free_seat()
        if seat is None:
            raise RuntimeError("seat_player called on a full room")
        player = Player(user_id=user_id, username=username, seat=seat, is_host=not self.players)
        self.players[seat] = player
        return player

    def remove_player(self, user_id: str) -> Optional[Player]:
        """Frees the seat. If the host left, host passes to the lowest occupied seat (spec 2)."""
        player = self.player(user_id)
        if player is None:
            return None
        del self.players[player.seat]
        if player.is_host:
            self._pass_host()
        player.is_host = False
        return player

    def drop_forfeited(self) -> None:
        """Frees the seats of players who forfeited (before Play again)."""
        for p in [p for p in self.seated() if p.forfeited]:
            self.remove_player(p.user_id)

    def forfeit(self, user_id: str) -> Optional[Player]:
        """Marks a mid-match leaver as out (spec 2 "Disconnects and host"). They stay seated so
        Results can still show them, flagged eliminated and disconnected. The phase consequences
        (fallback prompt, skipped drawing, leaving the battle, last player wins) are applied by
        MatchFlow.forfeit."""
        player = self.player(user_id)
        if player is None or player.forfeited:
            return player
        player.forfeited = True
        player.eliminated = True
        player.connected = False
        if player.is_host:
            player.is_host = False
            self._pass_host()
        return player

    def _pass_host(self) -> None:
        """Host goes to the lowest seat still in the match, else the lowest occupied seat."""
        for p in self.players.values():
            p.is_host = False
        candidates = self.in_match() or self.seated()
        if candidates:
            candidates[0].is_host = True

    # ---- timers ----------------------------------------------------------------------------

    def cancel_phase_timers(self) -> None:
        """Clears the timers that belong to the current phase (not the empty-room cleanup)."""
        for name in PHASE_TIMERS:
            handle = getattr(self, name)
            if handle is not None:
                handle.cancel()
                setattr(self, name, None)

    def cancel_timers(self) -> None:
        self.cancel_phase_timers()
        for name in ("cleanup_timer",):
            handle = getattr(self, name)
            if handle is not None:
                handle.cancel()
                setattr(self, name, None)
