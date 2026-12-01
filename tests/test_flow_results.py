"""Results and Play again."""

from __future__ import annotations

import pytest

from server.acks import GameError
from server.game import rules
from server.game.view import build_room_state
from tests.conftest import FakeTime
from tests.helpers import USERS, finish_prompts, make_manager, to_battle

IDS = [uid for uid, _ in USERS]


@pytest.fixture
def t() -> FakeTime:
    return FakeTime()


@pytest.fixture
def mgr(t):
    return make_manager(t)


def at_results(mgr, t):
    room = to_battle(mgr)
    t.advance(rules.TIMERS_MS["battleTotal"])
    assert room.phase == "results"
    return room


def test_results_state(mgr, t):
    room = at_results(mgr, t)
    state = build_room_state(room, "u_test2", mgr.flow.assignment)
    assert state["results"]["endedBy"] in ("knockout", "timer")
    assert state["results"]["winnerIds"]
    assert len(state["creatures"]) == 12
    assert state["phaseEndsAt"] is None


def test_match_end_hook_called_once_and_errors_are_swallowed(mgr, t):
    calls = []

    def boom(room):
        calls.append(room.match_id)
        raise RuntimeError("dynamo down")

    mgr.flow.on_match_end = boom
    room = at_results(mgr, t)
    assert calls == [room.match_id]
    assert room.phase == "results"


def test_play_again_host_only(mgr, t):
    at_results(mgr, t)
    with pytest.raises(GameError) as err:
        mgr.play_again("u_test2")
    assert err.value.code == "NOT_HOST"


def test_play_again_with_four_goes_to_prompt_fresh(mgr, t):
    room = at_results(mgr, t)
    old_match = room.match_id
    mgr.play_again("u_test1")
    assert room.phase == "prompt" and room.round == 0
    assert room.match_id != old_match
    assert room.creatures == [] and room.prompts == {} and room.battle is None and room.results is None
    assert not any(p.eliminated or p.done for p in room.seated())
    assert len(mgr.flow.images) == 0
    state = build_room_state(room, "u_test1")
    assert "results" not in state and "battle" not in state
    # And a second match plays through.
    finish_prompts(mgr, room)
    assert room.phase == "draw"


def test_play_again_twice_in_a_row(mgr, t):
    room = at_results(mgr, t)
    for _ in range(2):
        mgr.play_again("u_test1")
        t.advance(rules.TIMERS_MS["prompt"] + 3 * rules.TIMERS_MS["drawRound"] + rules.TIMERS_MS["battleTotal"])
        assert room.phase == "results"


def test_leaving_during_results_frees_the_seat_and_play_again_goes_to_lobby(mgr, t):
    room = at_results(mgr, t)
    mgr.leave("u_test1")  # the host leaves
    assert room.player("u_test1") is None
    assert room.player("u_test2").is_host
    mgr.play_again("u_test2")
    assert room.phase == "lobby"
    assert room.creatures == [] and room.results is None
    # The lobby works again: someone new joins, then the match starts.
    mgr.join("u_new", "newbie", room.code)
    mgr.start("u_test2")
    assert room.phase == "prompt"


def test_disconnect_during_results_drops_after_grace(mgr, t):
    room = at_results(mgr, t)
    mgr.disconnect("u_test3")
    t.advance(rules.TIMERS_MS["reconnectGrace"])
    assert room.player("u_test3") is None


def test_play_again_with_a_disconnected_player_goes_to_lobby(mgr, t):
    room = at_results(mgr, t)
    mgr.disconnect("u_test3")
    mgr.play_again("u_test1")
    assert room.phase == "lobby"
    t.advance(rules.TIMERS_MS["reconnectGrace"])
    assert room.player("u_test3") is None
