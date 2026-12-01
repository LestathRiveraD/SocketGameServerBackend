"""The Room model. Phases and timers arrive in later issues; #8 covers the lobby."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Optional

from . import rules
from .rules import Phase


@dataclass
class Player:
    user_id: str
    username: str
    seat: int
    is_host: bool = False
    connected: bool = True
    eliminated: bool = False  # battle only
    done: bool = False  # submitted in the current phase/round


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


@dataclass
class Room:
    code: str
    phase: Phase = "lobby"
    round: int = 0
    phase_ends_at: Optional[int] = None  # epoch ms
    players: dict[int, Player] = field(default_factory=dict)  # seat -> player
    creatures: list[Creature] = field(default_factory=list)
    # Timer handles. Every one is cancelled on each phase change and when the room closes.
    phase_timer: Optional[asyncio.TimerHandle] = None
    cleanup_timer: Optional[asyncio.TimerHandle] = None

    # ---- seats -----------------------------------------------------------------------------

    def player(self, user_id: str) -> Optional[Player]:
        return next((p for p in self.players.values() if p.user_id == user_id), None)

    def seated(self) -> list[Player]:
        return [self.players[s] for s in sorted(self.players)]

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
        if player.is_host and self.players:
            self.players[min(self.players)].is_host = True
        player.is_host = False
        return player

    def forfeit(self, user_id: str) -> Optional[Player]:
        """Leaving mid-match. STUB for #8: the player is removed and their seat freed so they can
        join other rooms. The full rules (creatures leave the battle, unsubmitted draw work is
        skipped, last player standing wins) come with the forfeit issue."""
        return self.remove_player(user_id)

    # ---- timers ----------------------------------------------------------------------------

    def cancel_timers(self) -> None:
        for name in ("phase_timer", "cleanup_timer"):
            handle = getattr(self, name)
            if handle is not None:
                handle.cancel()
                setattr(self, name, None)
