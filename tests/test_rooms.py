"""Rules, room manager and the room:state view (#8). Pure logic: no sockets."""

from __future__ import annotations

import json
import string
from pathlib import Path

import pytest

from server.acks import GameError
from server.game import rules
from server.game.room import Creature, Room
from server.game.room_manager import RoomManager, is_valid_code
from server.game.view import build_room_state
from tests.conftest import FakeScheduler

FIXTURES = Path(__file__).parent / "fixtures"
USERS = [(f"u_test{i}", f"test{i}") for i in range(1, 6)]


def code_of(err: pytest.ExceptionInfo) -> str:
    return err.value.code


@pytest.fixture
def sched() -> FakeScheduler:
    return FakeScheduler()


@pytest.fixture
def mgr(sched) -> RoomManager:
    return RoomManager(empty_room_ttl_s=300, scheduler=sched)


def full_room(mgr: RoomManager) -> Room:
    room, _ = mgr.create(*USERS[0])
    for uid, name in USERS[1:4]:
        mgr.join(uid, name, room.code)
    return room


# ---- rules --------------------------------------------------------------------------------


def test_rules_json_has_every_constant():
    for key in ("PLAYERS_PER_MATCH", "ROOM_CODE_LENGTH", "ROOM_CODE_ALPHABET", "TIMERS_MS", "LIMITS",
                "DRAW_ROUNDS", "STATS", "DAMAGE", "BEATS", "FALLBACK_PROMPTS"):
        assert key in rules.RAW
    assert rules.PLAYERS_PER_MATCH == 4
    assert rules.ROOM_CODE_ALPHABET == "".join(ch for ch in string.ascii_uppercase if ch not in "IO")
    assert rules.TIMERS_MS["emptyRoomCleanup"] == 300_000


def test_type_chart_and_prompt_rotation():
    assert rules.type_multiplier("rock", "scissors") == 2
    assert rules.type_multiplier("scissors", "rock") == 0.5
    assert rules.type_multiplier("paper", "paper") == 1
    # Over 3 rounds each seat draws every other seat's prompt exactly once.
    for seat in range(4):
        assert sorted(rules.prompt_seat_for(seat, r) for r in (1, 2, 3)) == sorted(set(range(4)) - {seat})


# ---- codes --------------------------------------------------------------------------------


def test_codes_are_4_letters_without_i_or_o(mgr):
    for _ in range(1000):
        code = mgr._random_code()
        assert len(code) == 4 and is_valid_code(code) and "I" not in code and "O" not in code


def test_code_collision_is_regenerated(sched):
    codes = iter(["AAAA", "AAAA", "BBBB"])
    m = RoomManager(scheduler=sched, code_factory=lambda: next(codes))
    assert m.create(*USERS[0])[0].code == "AAAA"
    assert m.create(*USERS[1])[0].code == "BBBB"


# ---- create / join ------------------------------------------------------------------------


def test_create_gives_seat_0_and_host(mgr):
    room, changed = mgr.create(*USERS[0])
    p = room.player("u_test1")
    assert (p.seat, p.is_host, changed) == (0, True, [])
    assert mgr.room_of("u_test1") is room


def test_four_join_in_order_and_fifth_is_refused(mgr):
    room = full_room(mgr)
    assert [(p.seat, p.user_id) for p in room.seated()] == [(i, f"u_test{i + 1}") for i in range(4)]
    assert [p.is_host for p in room.seated()] == [True, False, False, False]
    with pytest.raises(GameError) as err:
        mgr.join(*USERS[4], room.code)
    assert code_of(err) == "ROOM_FULL"


@pytest.mark.parametrize("bad", ["ZZZZ", "", "AB", "ABCDE", "AIOA", "12!?"])
def test_unknown_or_malformed_code_is_room_not_found(mgr, bad):
    mgr.create(*USERS[0])
    with pytest.raises(GameError) as err:
        mgr.join(*USERS[1], bad)
    assert code_of(err) == "ROOM_NOT_FOUND"


def test_room_not_found_only_echoes_well_formed_codes(mgr):
    with pytest.raises(GameError) as err:
        mgr.join(*USERS[0], "zzzz")
    assert "ZZZZ" in err.value.message
    with pytest.raises(GameError) as err:
        mgr.join(*USERS[0], "x" * 5000)
    assert "x" not in err.value.message


def test_codes_are_normalised(mgr):
    room, _ = mgr.create(*USERS[0])
    joined, _ = mgr.join(*USERS[1], f"  {room.code.lower()} ")
    assert joined is room


def test_join_after_start_is_in_progress(mgr):
    room = full_room(mgr)
    mgr.start("u_test1")
    with pytest.raises(GameError) as err:
        mgr.join(*USERS[4], room.code)
    assert code_of(err) == "IN_PROGRESS"


def test_rejoining_your_own_room_is_idempotent(mgr):
    room = full_room(mgr)
    mgr.start("u_test1")  # even mid-match (reconnect path)
    room.player("u_test2").connected = False
    again, changed = mgr.join(*USERS[1], room.code)
    assert again is room and changed == []
    assert room.player("u_test2").connected and room.player("u_test2").seat == 1


def test_lowest_free_seat_is_reused(mgr):
    room = full_room(mgr)
    mgr.leave("u_test2")  # seat 1 frees up
    mgr.join(*USERS[4], room.code)
    assert room.player("u_test5").seat == 1


def test_one_room_at_a_time(mgr):
    a, _ = mgr.create(*USERS[0])
    mgr.join(*USERS[1], a.code)
    b, changed = mgr.create(*USERS[1])  # test2 creates a new room: leaves a first
    assert a.player("u_test2") is None and changed == [a]
    c, _ = mgr.create(*USERS[2])
    joined, changed = mgr.join(*USERS[0], c.code)  # test1 (host of a) moves to c
    assert joined is c and a.is_empty() and changed == []  # a is empty: nobody to tell
    assert mgr.room_of("u_test1") is c


def test_failed_join_does_not_leave_current_room(mgr):
    a, _ = mgr.create(*USERS[0])
    with pytest.raises(GameError):
        mgr.join(*USERS[0], "ZZZZ")
    assert mgr.room_of("u_test1") is a and a.player("u_test1") is not None


# ---- leave / host / cleanup ---------------------------------------------------------------


def test_host_leaving_passes_host_to_lowest_seat(mgr):
    room = full_room(mgr)
    mgr.leave("u_test3")
    mgr.leave("u_test1")  # host leaves; seats 1 and 3 remain
    assert room.player("u_test2").is_host and not room.player("u_test4").is_host
    assert sum(p.is_host for p in room.seated()) == 1


def test_leave_when_not_in_a_room_is_none(mgr):
    assert mgr.leave("u_nobody") is None


def test_leave_mid_match_is_a_forfeit(mgr):
    room = full_room(mgr)
    mgr.start("u_test1")
    assert mgr.leave("u_test3") is room
    # Out of the room (free to join another), but still listed for Results (test_flow_forfeit.py).
    assert mgr.room_of("u_test3") is None
    assert room.player("u_test3").forfeited and room.player("u_test3").eliminated


def test_empty_room_is_deleted_after_ttl(mgr, sched):
    room, _ = mgr.create(*USERS[0])
    mgr.leave("u_test1")
    assert pending_with(sched, 300) != []
    sched.fire_all()
    assert room.code not in mgr.rooms


def test_cleanup_is_cancelled_when_someone_joins(mgr, sched):
    room, _ = mgr.create(*USERS[0])
    mgr.leave("u_test1")
    mgr.join(*USERS[1], room.code)
    assert sched.pending == []
    sched.fire_all()
    assert room.code in mgr.rooms and room.player("u_test2").is_host


# ---- start --------------------------------------------------------------------------------


def test_start_rules(mgr):
    room, _ = mgr.create(*USERS[0])
    for uid, name in USERS[1:3]:
        mgr.join(uid, name, room.code)
    with pytest.raises(GameError) as err:
        mgr.start("u_test1")  # only 3 seated
    assert code_of(err) == "NOT_ENOUGH_PLAYERS"
    mgr.join(*USERS[3], room.code)
    with pytest.raises(GameError) as err:
        mgr.start("u_test2")
    assert code_of(err) == "NOT_HOST"
    started = mgr.start("u_test1")
    assert (started.phase, started.round) == ("prompt", 0)
    assert started.phase_ends_at is not None  # the prompt countdown (see test_flow_prompt.py)
    with pytest.raises(GameError) as err:
        mgr.start("u_test1")
    assert code_of(err) == "WRONG_PHASE"
    with pytest.raises(GameError) as err:
        mgr.start("u_nobody")
    assert code_of(err) == "ROOM_NOT_FOUND"


def test_start_needs_everyone_connected(mgr):
    room = full_room(mgr)
    mgr.disconnect("u_test3")
    with pytest.raises(GameError) as err:
        mgr.start("u_test1")
    assert code_of(err) == "NOT_ENOUGH_PLAYERS"
    mgr.reconnect("u_test3")
    assert mgr.start("u_test1").phase == "prompt"


def test_set_connected_only_reports_changes(mgr):
    room = full_room(mgr)
    assert mgr.set_connected("u_test2", False) is room
    assert mgr.set_connected("u_test2", False) is None
    assert mgr.set_connected("u_nobody", False) is None


# ---- disconnects (lobby grace, abandoned rooms) -------------------------------------------

GRACE = rules.TIMERS_MS["reconnectGrace"] / 1000


def pending_with(sched: FakeScheduler, delay: float):
    return [h for h in sched.pending if h.delay == delay]


def test_lobby_disconnect_drops_the_player_after_the_grace(mgr, sched):
    room = full_room(mgr)
    changed: list[Room] = []
    mgr.on_change = changed.append
    assert mgr.disconnect("u_test1") is room  # the host
    assert room.player("u_test1").connected is False
    [grace] = pending_with(sched, GRACE)
    grace.callback()
    assert room.player("u_test1") is None and mgr.room_of("u_test1") is None
    assert room.player("u_test2").is_host  # host passes to the lowest occupied seat
    assert changed == [room]  # the others get re-sent state


def test_reconnect_within_the_grace_keeps_the_seat(mgr, sched):
    room = full_room(mgr)
    mgr.disconnect("u_test2")
    assert mgr.reconnect("u_test2") is room
    assert pending_with(sched, GRACE) == []
    sched.fire_all()
    assert room.player("u_test2").seat == 1 and room.player("u_test2").connected


def test_rejoin_by_code_cancels_the_grace(mgr, sched):
    room = full_room(mgr)
    mgr.disconnect("u_test2")
    mgr.join(*USERS[1], room.code)
    assert pending_with(sched, GRACE) == []


def test_last_lobby_player_dropped_leaves_an_empty_room_that_is_deleted(mgr, sched):
    room, _ = mgr.create(*USERS[0])
    changed: list[Room] = []
    mgr.on_change = changed.append
    mgr.disconnect("u_test1")
    pending_with(sched, GRACE)[0].callback()
    assert room.is_empty() and changed == []  # nobody left to tell
    sched.fire_all()
    assert room.code not in mgr.rooms


def test_mid_match_disconnect_keeps_the_seat_during_grace(mgr, sched):
    room = full_room(mgr)
    mgr.start("u_test1")
    mgr.disconnect("u_test2")
    assert len(pending_with(sched, GRACE)) == 1  # forfeits after 15 s (test_flow_forfeit.py)
    assert pending_with(sched, 300) == []  # others are still connected: no cleanup
    assert room.player("u_test2").seat == 1


def test_abandoned_match_is_deleted_after_ttl(mgr, sched):
    room = full_room(mgr)
    mgr.start("u_test1")
    for uid, _ in USERS[:4]:
        mgr.disconnect(uid)
    assert pending_with(sched, 300) != []
    sched.fire_all()  # graces run out: everyone forfeits, which re-arms the cleanup
    sched.fire_all()
    assert room.code not in mgr.rooms
    assert all(mgr.room_of(uid) is None for uid, _ in USERS[:4])
    # They can play again: a new room works normally.
    new, changed = mgr.create(*USERS[0])
    assert mgr.room_of("u_test1") is new and changed == []


def test_reconnecting_cancels_the_abandoned_room_cleanup(mgr, sched):
    room = full_room(mgr)
    mgr.start("u_test1")
    for uid, _ in USERS[:4]:
        mgr.disconnect(uid)
    mgr.reconnect("u_test3")
    assert pending_with(sched, 300) == []
    sched.fire_all()
    assert room.code in mgr.rooms


def test_leaving_while_everyone_else_is_disconnected_schedules_cleanup(mgr, sched):
    room = full_room(mgr)
    mgr.start("u_test1")
    for uid in ("u_test2", "u_test3", "u_test4"):
        mgr.disconnect(uid)
    mgr.leave("u_test1")
    sched.fire_all()
    sched.fire_all()
    assert room.code not in mgr.rooms


# ---- view ---------------------------------------------------------------------------------

# Key sets from packages/shared/src/types.ts. Optional keys (battle, results, me.assignment) are
# omitted when absent, never null.
ROOM_STATE_KEYS = {"code", "phase", "round", "phaseEndsAt", "players", "me", "creatures"}
PLAYER_KEYS = {"userId", "username", "seat", "isHost", "connected", "eliminated", "done"}
CREATURE_KEYS = {"id", "ownerId", "promptAuthorId", "prompt", "round", "name", "type", "maxHp",
                 "hp", "str", "spd", "imageUrl"}


def test_lobby_state_matches_the_fixture(mgr):
    room, _ = RoomManager(code_factory=lambda: "KXRT", scheduler=FakeScheduler()).create(*USERS[0])
    for uid, name in USERS[1:3]:
        room.seat_player(uid, name)
    room.players[2].connected = False
    state = build_room_state(room, "u_test2")
    expected = json.loads((FIXTURES / "room_state_lobby.json").read_text(encoding="utf-8"))
    assert state == expected
    assert set(state) == ROOM_STATE_KEYS
    assert all(set(p) == PLAYER_KEYS for p in state["players"])
    json.dumps(state)  # serialisable as-is


def test_state_is_personalised_and_sorted(mgr):
    room = full_room(mgr)
    mgr.leave("u_test2")
    mgr.join(*USERS[4], room.code)
    for uid, _ in [USERS[0], USERS[2], USERS[3], USERS[4]]:
        state = build_room_state(room, uid)
        assert state["me"] == {"userId": uid}
        assert [p["seat"] for p in state["players"]] == [0, 1, 2, 3]


def make_creature(owner: str, n: int) -> Creature:
    return Creature(id=f"c{n}", owner_id=owner, prompt_author_id="u_x", prompt="a shy volcano", round=1,
                    name=f"Mon {n}", type="rock", max_hp=30, hp=30, str=10, spd=5, image_url="https://x/y.webp")


@pytest.mark.parametrize("phase, visible_to_test1", [("lobby", 0), ("prompt", 0), ("draw", 1), ("battle", 2), ("results", 2)])
def test_creature_visibility(mgr, phase, visible_to_test1):
    room = full_room(mgr)
    room.creatures = [make_creature("u_test1", 1), make_creature("u_test2", 2)]
    room.phase = phase
    creatures = build_room_state(room, "u_test1")["creatures"]
    assert len(creatures) == visible_to_test1
    assert all(set(c) == CREATURE_KEYS for c in creatures)
    if phase == "draw":
        assert creatures[0]["ownerId"] == "u_test1"
