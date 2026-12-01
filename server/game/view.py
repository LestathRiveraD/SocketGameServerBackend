"""Builds each player's personalised RoomState (spec section 5).

The output must match `RoomState` in packages/shared/src/types.ts key for key:
- camelCase keys;
- deadlines in epoch milliseconds;
- `phaseEndsAt` always present (null when there is no countdown);
- optional fields (`battle`, `results`, `me.assignment`) are OMITTED when absent, never null,
  because the TypeScript types mark them with `?`.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from .room import Creature, Player, Room

AssignmentFn = Callable[[Room, str], Optional[dict[str, Any]]]


def player_public(p: Player) -> dict[str, Any]:
    return {
        "userId": p.user_id,
        "username": p.username,
        "seat": p.seat,
        "isHost": p.is_host,
        "connected": p.connected,
        "eliminated": p.eliminated,
        "done": p.done,
    }


def creature_public(c: Creature) -> dict[str, Any]:
    return {
        "id": c.id,
        "ownerId": c.owner_id,
        "promptAuthorId": c.prompt_author_id,
        "prompt": c.prompt,
        "round": c.round,
        "name": c.name,
        "type": c.type,
        "maxHp": c.max_hp,
        "hp": c.hp,
        "str": c.str,
        "spd": c.spd,
        "imageUrl": c.image_url,
    }


def visible_creatures(room: Room, user_id: str) -> list[Creature]:
    """During draw a player only sees their own creatures; from battle on, everyone sees all."""
    if room.phase in ("battle", "results"):
        return list(room.creatures)
    if room.phase == "draw":
        return [c for c in room.creatures if c.owner_id == user_id]
    return []


def build_room_state(
    room: Room, user_id: str, assignment: Optional[AssignmentFn] = None
) -> dict[str, Any]:
    me: dict[str, Any] = {"userId": user_id}
    mine = assignment(room, user_id) if assignment is not None else None
    if mine is not None:
        me["assignment"] = mine
    state: dict[str, Any] = {
        "code": room.code,
        "phase": room.phase,
        "round": room.round,
        "phaseEndsAt": room.phase_ends_at,
        "players": [player_public(p) for p in room.seated()],
        "me": me,
        "creatures": [creature_public(c) for c in visible_creatures(room, user_id)],
    }
    b = room.battle
    if b is not None and room.phase in ("battle", "results"):
        state["battle"] = {
            "turn": b.turn,
            "turnEndsAt": b.turn_ends_at,
            "battleEndsAt": b.battle_ends_at,
            "active": dict(b.active),
            "waitingOn": [] if b.over else [uid for uid in b.alive if uid not in b.actions],
            "lastTurnEvents": list(b.last_events),
        }
    if room.results is not None and room.phase == "results":
        state["results"] = {
            "winnerIds": list(room.results["winnerIds"]),
            "endedBy": room.results["endedBy"],
        }
    return state
