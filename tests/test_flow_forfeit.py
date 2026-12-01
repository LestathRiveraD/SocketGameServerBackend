"""Mid-match disconnects and forfeits (spec section 2 "Disconnects and host")."""

from __future__ import annotations

import pytest

from server.acks import GameError
from server.game import rules
from server.game.view import build_room_state
from tests.conftest import FakeTime
from tests.helpers import PNG_URL, USERS, draw_round, finish_prompts, make_manager, start_match, to_battle

IDS = [uid for uid, _ in USERS]
GRACE = rules.TIMERS_MS["reconnectGrace"]


@pytest.fixture
def t() -> FakeTime:
    return FakeTime()


@pytest.fixture
def mgr(t):
    return make_manager(t)


def test_reconnect_within_grace_resumes(mgr, t):
    room = start_match(mgr)
    mgr.disconnect("u_test2")
    assert not room.player("u_test2").connected
    t.advance(GRACE - 1)
    mgr.reconnect("u_test2")
    t.advance(GRACE)
    p = room.player("u_test2")
    assert p.connected and not p.forfeited
    mgr.submit_prompt("u_test2", "still here")


def test_grace_expiry_forfeits_and_notifies(mgr, t):
    room = start_match(mgr)
    mgr.disconnect("u_test2")
    t.advance(GRACE)
    p = room.player("u_test2")
    assert p.forfeited and p.eliminated and not p.connected
    assert mgr.room_of("u_test2") is None
    assert mgr.notified[-1] is room
    state = build_room_state(room, "u_test1")
    assert [pl["userId"] for pl in state["players"]] == IDS  # still listed


def test_forfeited_player_cannot_rejoin_but_can_play_elsewhere(mgr, t):
    room = start_match(mgr)
    mgr.leave("u_test2")
    with pytest.raises(GameError) as err:
        mgr.join("u_test2", "test2", room.code)
    assert err.value.code == "IN_PROGRESS"
    other, _ = mgr.create("u_test2", "test2")
    assert mgr.room_of("u_test2") is other


def test_forfeit_in_prompt_still_gets_a_prompt_drawn(mgr):
    room = start_match(mgr)
    for uid in IDS[:3]:
        mgr.submit_prompt(uid, f"prompt by {uid}")
    mgr.leave("u_test4")  # the last one missing: the phase ends right away
    assert room.phase == "draw"
    assert room.prompts["u_test4"] in rules.FALLBACK_PROMPTS
    assert mgr.flow.assignment(room, "u_test4") is None
    drawers_of_4 = [uid for uid in IDS[:3] if mgr.flow.prompt_author(room, uid).user_id == "u_test4"]
    assert len(drawers_of_4) == 1  # someone still draws their prompt


def test_forfeit_in_draw_skips_their_work(mgr, t):
    room = start_match(mgr)
    finish_prompts(mgr, room)
    for uid in IDS[:3]:
        mgr.roll(uid, 1)
        mgr.submit_drawing(uid, 1, "x", "rock", PNG_URL)
    mgr.leave("u_test4")
    assert room.round == 2  # didn't wait for the timer
    assert len(room.creatures) == 3
    with pytest.raises(GameError):
        mgr.roll("u_test4", 2)
    draw_round(mgr, room)
    draw_round(mgr, room)
    assert room.phase == "battle"
    assert len(room.creatures) == 9
    assert "u_test4" not in room.battle.alive and "u_test4" not in room.battle.active


def test_forfeit_in_battle_leaves_the_battle(mgr, t):
    room = to_battle(mgr)
    for uid, target in (("u_test1", "u_test2"), ("u_test2", "u_test3"), ("u_test3", "u_test1")):
        mgr.act(uid, 1, {"kind": "attack", "targetPlayerId": target})
    mgr.leave("u_test4")  # everyone left has acted: the turn resolves now
    assert room.battle.turn == 2
    assert "u_test4" not in room.battle.alive
    assert room.player("u_test4").eliminated
    with pytest.raises(GameError):
        mgr.act("u_test1", 2, {"kind": "attack", "targetPlayerId": "u_test4"})


def test_last_player_standing_wins_by_forfeit(mgr, t):
    room = to_battle(mgr)
    mgr.leave("u_test2")
    mgr.leave("u_test3")
    assert room.phase == "battle"
    mgr.disconnect("u_test4")
    t.advance(GRACE)
    assert room.phase == "results"
    assert room.results == {"winnerIds": ["u_test1"], "endedBy": "forfeit"}
    assert len(build_room_state(room, "u_test1")["creatures"]) == 12  # their creatures still shown


def test_forfeit_down_to_one_in_draw_ends_the_match(mgr):
    room = start_match(mgr)
    finish_prompts(mgr, room)
    for uid in IDS[1:]:
        mgr.leave(uid)
    assert room.phase == "results"
    assert room.results == {"winnerIds": ["u_test1"], "endedBy": "forfeit"}


def test_host_forfeit_passes_host_to_lowest_seat_still_in(mgr):
    room = start_match(mgr)
    mgr.leave("u_test2")
    mgr.leave("u_test1")
    assert room.player("u_test3").is_host
    assert not room.player("u_test1").is_host


def test_play_again_after_forfeit_goes_to_lobby_without_them(mgr, t):
    room = to_battle(mgr)
    mgr.leave("u_test4")
    t.advance(rules.TIMERS_MS["battleTotal"])
    assert room.phase == "results"
    mgr.play_again("u_test1")
    assert room.phase == "lobby"
    assert room.player("u_test4") is None and len(room.players) == 3
    mgr.join("u_test4", "test4", room.code)  # they (or anyone) can take the seat again
    mgr.start("u_test1")
    assert room.phase == "prompt"


def test_everyone_gone_mid_match_cleans_up(mgr, t):
    room = to_battle(mgr)
    for uid in IDS:
        mgr.disconnect(uid)
    t.advance(GRACE)
    t.advance(rules.TIMERS_MS["emptyRoomCleanup"])
    assert room.code not in mgr.rooms
    assert len(mgr.flow.images) == 0
