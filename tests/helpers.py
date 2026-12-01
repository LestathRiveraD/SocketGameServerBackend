"""Shared helpers for the match-flow tests."""

from __future__ import annotations

import base64
import random

from server.game.room import Room
from server.game.room_manager import RoomManager
from server.images import BLANK_PNG
from tests.conftest import FakeTime

USERS = [(f"u_test{i}", f"test{i}") for i in range(1, 5)]
PNG_URL = "data:image/png;base64," + base64.b64encode(BLANK_PNG).decode()
WEBP_BYTES = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 24
WEBP_URL = "data:image/webp;base64," + base64.b64encode(WEBP_BYTES).decode()


def make_manager(t: FakeTime, seed: int = 7) -> RoomManager:
    m = RoomManager(scheduler=t, clock=t.clock, rng=random.Random(seed))
    m.notified = []  # type: ignore[attr-defined]
    m.on_change = m.notified.append  # type: ignore[attr-defined]
    m.flow.base_url_for = lambda _uid: "http://test"
    return m


def start_match(mgr: RoomManager) -> Room:
    room, _ = mgr.create(*USERS[0])
    for uid, name in USERS[1:]:
        mgr.join(uid, name, room.code)
    mgr.start(USERS[0][0])
    return room


def finish_prompts(mgr: RoomManager, room: Room) -> None:
    for i, (uid, _) in enumerate(USERS):
        if room.player(uid) in room.in_match():
            mgr.submit_prompt(uid, f"prompt by {uid}")


def draw_round(mgr: RoomManager, room: Room, types=("rock", "paper", "scissors", "rock")) -> None:
    r = room.round
    for (uid, _), type_ in zip(USERS, types):
        if room.phase == "draw" and room.round == r and room.player(uid) in room.in_match():
            mgr.roll(uid, r)
            mgr.submit_drawing(uid, r, f"{uid}-r{r}", type_, PNG_URL)


def to_battle(mgr: RoomManager) -> Room:
    room = start_match(mgr)
    finish_prompts(mgr, room)
    for _ in range(3):
        draw_round(mgr, room)
    return room
