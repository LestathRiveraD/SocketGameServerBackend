"""Phase timers and the prompt phase (issue: prompt phase). Pure logic, fake clock."""

from __future__ import annotations

import random

import pytest

from server.acks import GameError
from server.game import rules
from server.game.room_manager import RoomManager
from tests.conftest import FakeTime

USERS = [(f"u_test{i}", f"test{i}") for i in range(1, 5)]
PROMPT_MS = rules.TIMERS_MS["prompt"]


@pytest.fixture
def t() -> FakeTime:
    return FakeTime()


@pytest.fixture
def mgr(t) -> RoomManager:
    m = RoomManager(scheduler=t, clock=t.clock, rng=random.Random(7))
    m.notified = []  # type: ignore[attr-defined]
    m.on_change = m.notified.append  # type: ignore[attr-defined]
    return m


def started(mgr: RoomManager):
    room, _ = mgr.create(*USERS[0])
    for uid, name in USERS[1:]:
        mgr.join(uid, name, room.code)
    mgr.start(USERS[0][0])
    return room


def test_start_enters_prompt_with_deadline(mgr, t):
    room = started(mgr)
    assert room.phase == "prompt"
    assert room.round == 0
    assert room.phase_ends_at == t.now + PROMPT_MS
    assert all(not p.done for p in room.seated())


def test_submit_marks_done_and_trims(mgr):
    room = started(mgr)
    mgr.submit_prompt("u_test1", "  a toaster with wings  ")
    assert room.prompts["u_test1"] == "a toaster with wings"
    assert room.player("u_test1").done
    assert room.phase == "prompt"


@pytest.mark.parametrize("text", ["", "   ", "x" * (rules.LIMITS["promptMax"] + 1)])
def test_submit_validates_length(mgr, text):
    started(mgr)
    with pytest.raises(GameError) as err:
        mgr.submit_prompt("u_test1", text)
    assert err.value.code == "INVALID_PAYLOAD"


def test_submit_twice_is_refused(mgr):
    started(mgr)
    mgr.submit_prompt("u_test1", "one")
    with pytest.raises(GameError) as err:
        mgr.submit_prompt("u_test1", "two")
    assert err.value.code == "ALREADY_SUBMITTED"


def test_submit_outside_prompt_phase(mgr):
    room, _ = mgr.create(*USERS[0])
    with pytest.raises(GameError) as err:
        mgr.submit_prompt("u_test1", "hi")
    assert err.value.code == "WRONG_PHASE"


def test_all_submitted_ends_phase_early(mgr, t):
    room = started(mgr)
    for i, (uid, _) in enumerate(USERS):
        mgr.submit_prompt(uid, f"prompt {i}")
    assert room.phase == "draw"
    assert room.round == 1
    assert room.phase_ends_at == t.now + rules.TIMERS_MS["drawRound"]
    # The old prompt timer is cancelled: only the draw timer moves the room on, one round.
    assert len([h for h in t.handles if not h.cancelled]) == 1
    t.advance(rules.TIMERS_MS["drawRound"])
    assert room.round == 2


def test_timeout_fills_fallback_prompts_and_notifies(mgr, t):
    room = started(mgr)
    mgr.submit_prompt("u_test2", "mine")
    t.advance(PROMPT_MS - 1)
    assert room.phase == "prompt"
    t.advance(1)
    assert room.phase == "draw"
    assert room.prompts["u_test2"] == "mine"
    for uid in ("u_test1", "u_test3", "u_test4"):
        assert room.prompts[uid] in rules.FALLBACK_PROMPTS
    assert mgr.notified[-1] is room
