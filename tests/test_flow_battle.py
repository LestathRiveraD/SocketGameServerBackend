"""The battle loop: actions, turn/battle timers, playback delay, battle:turn, knockout, timer."""

from __future__ import annotations

import pytest

from server.acks import GameError
from server.game import rules
from server.game.flow import playback_ms
from server.game.view import build_room_state
from tests.conftest import FakeTime
from tests.helpers import USERS, make_manager, to_battle

TURN_MS = rules.TIMERS_MS["battleTurn"]
IDS = [uid for uid, _ in USERS]


@pytest.fixture
def t() -> FakeTime:
    return FakeTime()


@pytest.fixture
def mgr(t):
    return make_manager(t)


@pytest.fixture
def room(mgr):
    return to_battle(mgr)


def code(exc) -> str:
    return exc.value.code


def attack(mgr, room, uid, target):
    mgr.act(uid, room.battle.turn, {"kind": "attack", "targetPlayerId": target})


def test_battle_starts_with_round_one_creatures(mgr, room, t):
    b = room.battle
    assert room.phase == "battle" and b.turn == 1
    for uid in IDS:
        assert b.active[uid] == mgr.flow.roster(room, uid)[0].id
        assert [c.round for c in mgr.flow.roster(room, uid)] == [1, 2, 3]
    assert b.turn_ends_at == t.now + TURN_MS
    assert b.battle_ends_at == t.now + rules.TIMERS_MS["battleTotal"]
    state = build_room_state(room, "u_test1", mgr.flow.assignment)
    assert len(state["creatures"]) == 12  # everyone sees every creature from battle on
    assert state["battle"]["waitingOn"] == IDS
    assert "assignment" not in state["me"]


def test_turn_resolves_when_everyone_acted(mgr, room, t):
    for i, uid in enumerate(IDS):
        attack(mgr, room, uid, IDS[(i + 1) % 4])
    b = room.battle
    assert b.turn == 2
    event, payload = room.outbox[-1]
    assert event == "battle:turn" and payload["turn"] == 1 and payload["events"] == b.last_events
    # The next 30 s start after the clients' playback of the last turn.
    assert b.turn_ends_at == t.now + playback_ms(len(b.last_events)) + TURN_MS
    assert all(not p.done for p in room.seated())


def test_partial_actions_then_timeout_auto_attacks(mgr, room, t):
    attack(mgr, room, "u_test1", "u_test2")
    assert room.player("u_test1").done and room.battle.turn == 1
    state = build_room_state(room, "u_test2", mgr.flow.assignment)
    assert state["battle"]["waitingOn"] == IDS[1:]
    t.advance(TURN_MS)
    assert room.battle.turn == 2
    attackers = {e["attackerId"] for e in room.battle.last_events if e["kind"] in ("attack", "fizzle")}
    assert len(attackers) >= 3  # the three who timed out attacked anyway
    assert mgr.notified[-1] is room


@pytest.mark.parametrize(
    "turn_delta,action,expected",
    [
        (1, {"kind": "attack", "targetPlayerId": "u_test2"}, "WRONG_PHASE"),
        (0, {"kind": "attack", "targetPlayerId": "u_test1"}, "INVALID_PAYLOAD"),
        (0, {"kind": "attack", "targetPlayerId": "ghost"}, "INVALID_PAYLOAD"),
        (0, {"kind": "switch", "creatureId": "nope"}, "INVALID_PAYLOAD"),
    ],
)
def test_action_validation(mgr, room, turn_delta, action, expected):
    with pytest.raises(GameError) as err:
        mgr.act("u_test1", room.battle.turn + turn_delta, action)
    assert code(err) == expected


def test_switch_to_active_refused_and_bench_ok(mgr, room):
    roster = mgr.flow.roster(room, "u_test1")
    with pytest.raises(GameError):
        mgr.act("u_test1", 1, {"kind": "switch", "creatureId": roster[0].id})
    mgr.act("u_test1", 1, {"kind": "switch", "creatureId": roster[2].id})
    with pytest.raises(GameError) as err:
        mgr.act("u_test1", 1, {"kind": "switch", "creatureId": roster[1].id})
    assert code(err) == "ALREADY_SUBMITTED"


def test_action_outside_battle(mgr, t):
    from tests.helpers import start_match
    start_match(mgr)
    with pytest.raises(GameError) as err:
        mgr.act("u_test1", 1, {"kind": "attack", "targetPlayerId": "u_test2"})
    assert code(err) == "WRONG_PHASE"


def test_battle_runs_to_a_knockout_with_nobody_acting(mgr, room, t):
    turns = 0
    while room.phase == "battle" and turns < 500:
        t.advance(TURN_MS + 20_000)
        turns += 1
    assert room.phase == "results"
    assert room.results["endedBy"] in ("knockout", "timer")
    if room.results["endedBy"] == "knockout":
        assert len(room.results["winnerIds"]) == 1
        winner = room.results["winnerIds"][0]
        assert [p.user_id for p in room.seated() if not p.eliminated] == [winner]


def test_spectators_cannot_act(mgr, room, t):
    roster = mgr.flow.roster(room, "u_test4")
    for c in roster:
        c.hp = 0
    roster[0].hp = 1  # one hit away from elimination
    for uid in IDS[:3]:
        attack(mgr, room, uid, "u_test4")
    mgr.act("u_test4", 1, {"kind": "attack", "targetPlayerId": "u_test1"})
    assert room.battle.turn == 2
    assert {"kind": "eliminated", "playerId": "u_test4"} in room.battle.last_events
    assert room.player("u_test4").eliminated and "u_test4" not in room.battle.alive
    with pytest.raises(GameError) as err:
        attack(mgr, room, "u_test4", "u_test1")
    assert code(err) == "WRONG_PHASE"
    # The turn now only waits for the three still in.
    for uid in IDS[:3]:
        attack(mgr, room, uid, IDS[(IDS.index(uid) + 1) % 3])
    assert room.battle.turn == 3


def test_knockout_waits_for_playback_before_results(mgr, room, t):
    # Everyone but u_test1 is down to one creature on 1 HP; u_test1's creature can't be KO'd.
    for uid in IDS[1:]:
        for c in mgr.flow.roster(room, uid):
            c.hp = 0
        mgr.flow.roster(room, uid)[0].hp = 1
        mgr.flow.roster(room, uid)[0].str = 1
    for c in mgr.flow.roster(room, "u_test1"):
        c.hp = 50
    for _ in range(3):  # u_test1 KOs one opponent per turn; the others hit u_test1 for little
        target = next(x for x in room.battle.alive if x != "u_test1")
        for uid in list(room.battle.alive):
            mgr.act(uid, room.battle.turn, {"kind": "attack", "targetPlayerId": target if uid == "u_test1" else "u_test1"})
        if room.battle.over:
            break
    assert room.phase == "battle" and room.battle.over
    assert build_room_state(room, "u_test1")["battle"]["waitingOn"] == []
    with pytest.raises(GameError):
        attack(mgr, room, "u_test1", "u_test2")
    t.advance(playback_ms(len(room.battle.last_events)) - 1)
    assert room.phase == "battle"
    t.advance(1)
    assert room.phase == "results"
    assert room.results == {"winnerIds": ["u_test1"], "endedBy": "knockout"}


def test_battle_timer_uses_tiebreaks(mgr, room, t):
    for c in room.creatures:
        c.str = 1  # nobody can KO anyone in time
        c.hp = c.max_hp = 50
    t.advance(rules.TIMERS_MS["battleTotal"])
    assert room.phase == "results"
    assert room.results["endedBy"] == "timer"
    assert room.results["winnerIds"]
    state = build_room_state(room, "u_test1")
    assert state["phase"] == "results" and "battle" in state
