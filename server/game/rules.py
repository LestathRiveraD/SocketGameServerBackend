"""Game constants, loaded from contract/rules.json.

That file is generated from packages/shared/src/rules.ts in the sketchmon repo
(`npm run export:rules -w @sketchmon/shared`), so the client and this server always use the same
numbers. Never hard-code a game constant anywhere else in the server: import it from here.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

RULES_PATH = Path(__file__).resolve().parents[2] / "contract" / "rules.json"

CreatureType = Literal["rock", "paper", "scissors"]
Phase = Literal["lobby", "prompt", "draw", "battle", "results"]


def _load(path: Path = RULES_PATH) -> dict[str, Any]:
    with path.open(encoding="utf-8") as f:
        return json.load(f)


RAW: dict[str, Any] = _load()

PLAYERS_PER_MATCH: int = RAW["PLAYERS_PER_MATCH"]
ROOM_CODE_LENGTH: int = RAW["ROOM_CODE_LENGTH"]
ROOM_CODE_ALPHABET: str = RAW["ROOM_CODE_ALPHABET"]
TIMERS_MS: dict[str, int] = RAW["TIMERS_MS"]
LIMITS: dict[str, Any] = RAW["LIMITS"]
DRAW_ROUNDS: int = RAW["DRAW_ROUNDS"]
STATS: dict[str, int] = RAW["STATS"]
DAMAGE: dict[str, float] = RAW["DAMAGE"]
BEATS: dict[str, str] = RAW["BEATS"]
FALLBACK_PROMPTS: tuple[str, ...] = tuple(RAW["FALLBACK_PROMPTS"])


def type_multiplier(attacker: str, defender: str) -> float:
    """2.0 strong, 0.5 weak, 1.0 otherwise (Rock > Scissors > Paper > Rock)."""
    if BEATS[attacker] == defender:
        return 2
    if BEATS[defender] == attacker:
        return 0.5
    return 1


def prompt_seat_for(seat: int, round_: int) -> int:
    """In draw round r (1-3), the player in seat i draws the prompt written by seat (i + r) mod 4."""
    return (seat + round_) % PLAYERS_PER_MATCH
