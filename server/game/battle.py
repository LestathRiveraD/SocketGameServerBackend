"""Pure battle turn resolver: a line-for-line port of packages/shared/src/battle.ts.

Spec section 2 "Battle turn resolution" and section 6 "Dice and battle". No timers, no I/O:
`resolve_turn(snapshot, actions, rng)` takes everything it needs, so tests use a seeded RNG.
Events are dicts shaped exactly like `BattleEvent` in packages/shared/src/types.ts.
If you change the rules here, change battle.ts too (and the other way round).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Optional

from . import rules
from .room import Creature

Rng = Callable[[], float]  # a float in [0, 1)
Action = dict[str, Any]  # {"kind": "attack", "targetPlayerId"} | {"kind": "switch", "creatureId"}
Event = dict[str, Any]


@dataclass
class BattleSnapshot:
    rosters: dict[str, list[Creature]]  # player_id -> 3 creatures in roster order (round 1, 2, 3)
    active: dict[str, str]  # player_id -> active creature id
    alive_players: list[str]  # still in the battle (not eliminated, not forfeited)


@dataclass
class TurnResult:
    snapshot: BattleSnapshot
    events: list[Event] = field(default_factory=list)
    winner_ids: Optional[list[str]] = None  # set when one player (or none) is left


def clone_snapshot(s: BattleSnapshot) -> BattleSnapshot:
    return BattleSnapshot(
        rosters={pid: [replace(c) for c in cs] for pid, cs in s.rosters.items()},
        active=dict(s.active),
        alive_players=list(s.alive_players),
    )


def active_creature(s: BattleSnapshot, player_id: str) -> Optional[Creature]:
    return next((c for c in s.rosters.get(player_id, []) if c.id == s.active.get(player_id)), None)


def _pick_random(items: list[str], rng: Rng) -> Optional[str]:
    if not items:
        return None
    return items[min(len(items) - 1, math.floor(rng() * len(items)))]


def _shuffle(items: list[Any], rng: Rng) -> list[Any]:
    out = list(items)
    for i in range(len(out) - 1, 0, -1):
        j = min(i, math.floor(rng() * (i + 1)))
        out[i], out[j] = out[j], out[i]
    return out


def _js_round(x: float) -> int:
    """Math.round: halves go up (Python's round() would round 2.5 to 2)."""
    return math.floor(x + 0.5)


def _clean(m: float) -> float | int:
    return int(m) if float(m).is_integer() else m


def roll_damage(attacker: Creature, defender: Creature, rng: Rng) -> tuple[int, float | int]:
    """Damage = max(1, round(STR x type multiplier x uniform 0.8-1.2))."""
    multiplier = rules.type_multiplier(attacker.type, defender.type)
    spread = rules.DAMAGE["randomMin"] + rng() * (rules.DAMAGE["randomMax"] - rules.DAMAGE["randomMin"])
    damage = max(int(rules.DAMAGE["minimum"]), _js_round(attacker.str * multiplier * spread))
    return damage, _clean(multiplier)


def resolve_turn(snapshot: BattleSnapshot, actions: dict[str, Action], rng: Rng) -> TurnResult:
    """Switches first, then attacks by SPD (desc, random ties), fizzles, KOs, end-of-turn
    auto-send, eliminations. A player with no action or an invalid one auto-attacks a random
    opponent, the same as a turn timeout."""
    s = clone_snapshot(snapshot)
    events: list[Event] = []
    attacks: list[tuple[str, str]] = []  # (player_id, target_player_id)

    for pid in s.alive_players:
        action = actions.get(pid) or {}
        opponents = [p for p in s.alive_players if p != pid]

        if action.get("kind") == "switch":
            current = s.active.get(pid)
            to = next((c for c in s.rosters.get(pid, []) if c.id == action.get("creatureId")), None)
            if to is not None and to.hp > 0 and to.id != current:
                s.active[pid] = to.id
                events.append({"kind": "switch", "playerId": pid, "fromId": current or "", "toId": to.id})
                continue

        target = action.get("targetPlayerId") if action.get("kind") == "attack" else None
        if target not in opponents:
            target = None
        if target is None:
            target = _pick_random(opponents, rng)
        if target is not None:
            attacks.append((pid, target))

    def spd_of(pid: str) -> int:
        c = active_creature(s, pid)
        return c.spd if c else 0

    # Shuffle, then a stable sort by SPD (highest first), so ties are random.
    ordered = sorted(_shuffle(attacks, rng), key=lambda a: -spd_of(a[0]))

    for player_id, target_player_id in ordered:
        attacker = active_creature(s, player_id)
        if attacker is None or attacker.hp <= 0:
            continue  # KO'd earlier this turn: does nothing
        defender = active_creature(s, target_player_id)
        if target_player_id not in s.alive_players or defender is None or defender.hp <= 0:
            events.append({"kind": "fizzle", "attackerId": attacker.id, "targetPlayerId": target_player_id})
            continue
        damage, multiplier = roll_damage(attacker, defender, rng)
        defender.hp = max(0, defender.hp - damage)
        events.append(
            {
                "kind": "attack",
                "attackerId": attacker.id,
                "targetId": defender.id,
                "damage": damage,
                "multiplier": multiplier,
                "ko": defender.hp == 0,
            }
        )

    for pid in list(s.alive_players):
        current = active_creature(s, pid)
        if current is not None and current.hp > 0:
            continue
        nxt = next((c for c in s.rosters.get(pid, []) if c.hp > 0), None)
        if nxt is not None:
            s.active[pid] = nxt.id
            events.append({"kind": "autoSend", "playerId": pid, "creatureId": nxt.id})
        else:
            s.alive_players = [p for p in s.alive_players if p != pid]
            events.append({"kind": "eliminated", "playerId": pid})

    result = TurnResult(snapshot=s, events=events)
    if len(s.alive_players) <= 1:
        result.winner_ids = list(s.alive_players)
    return result


def timer_winners(snapshot: BattleSnapshot) -> list[str]:
    """Battle timer ran out: most alive creatures, then most remaining HP, else co-winners."""
    best: list[str] = []
    best_score = (-1, -1)
    for pid in snapshot.alive_players:
        alive = [c for c in snapshot.rosters.get(pid, []) if c.hp > 0]
        score = (len(alive), sum(c.hp for c in alive))
        if score > best_score:
            best, best_score = [pid], score
        elif score == best_score:
            best.append(pid)
    return best
