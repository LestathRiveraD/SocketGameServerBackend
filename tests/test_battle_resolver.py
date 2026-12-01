"""The pure turn resolver (server/game/battle.py), spec section 2 "Battle turn resolution"."""

from __future__ import annotations

import random
from itertools import cycle

import pytest

from server.game.battle import BattleSnapshot, resolve_turn, roll_damage, timer_winners
from server.game.room import Creature


def mk(cid: str, owner: str, type_="rock", hp=30, str_=10, spd=10, rnd=1) -> Creature:
    return Creature(cid, owner, "x", "p", rnd, cid, type_, hp, hp, str_, spd, "")


def fixed(*values: float):
    it = cycle(values)
    return lambda: next(it)


def snap(**rosters) -> BattleSnapshot:
    return BattleSnapshot(
        rosters={pid: cs for pid, cs in rosters.items()},
        active={pid: cs[0].id for pid, cs in rosters.items()},
        alive_players=list(rosters),
    )


MID = fixed(0.5)  # spread = 1.0, picks the middle


def test_type_multiplier_in_damage():
    a = mk("a", "A", "rock", str_=10)
    assert roll_damage(a, mk("b", "B", "scissors"), MID) == (20, 2)
    assert roll_damage(a, mk("b", "B", "paper"), MID) == (5, 0.5)
    assert roll_damage(a, mk("b", "B", "rock"), MID) == (10, 1)


def test_damage_bounds_and_minimum_one():
    weak = mk("a", "A", "rock", str_=1)
    assert roll_damage(weak, mk("b", "B", "paper"), fixed(0.0))[0] == 1  # 1*0.5*0.8 -> max(1, 0)
    strong = mk("s", "A", "rock", str_=20)
    lo = roll_damage(strong, mk("b", "B", "rock"), fixed(0.0))[0]
    hi = roll_damage(strong, mk("b", "B", "rock"), fixed(0.999999))[0]
    assert (lo, hi) == (16, 24)


def test_round_half_up_like_js():
    a = mk("a", "A", "rock", str_=5)  # 5 * 0.5 * 1.0 = 2.5 -> 3 (Math.round), not 2
    assert roll_damage(a, mk("b", "B", "paper"), MID)[0] == 3


def test_speed_order_highest_first():
    s = snap(
        A=[mk("a1", "A", spd=5, str_=1)],
        B=[mk("b1", "B", spd=15, str_=1)],
    )
    res = resolve_turn(s, {"A": {"kind": "attack", "targetPlayerId": "B"},
                           "B": {"kind": "attack", "targetPlayerId": "A"}}, MID)
    assert [e["attackerId"] for e in res.events if e["kind"] == "attack"] == ["b1", "a1"]


def test_speed_ties_are_random():
    firsts = set()
    for seed in range(40):
        s = snap(A=[mk("a1", "A", str_=1)], B=[mk("b1", "B", str_=1)])
        res = resolve_turn(s, {}, random.Random(seed).random)
        firsts.add(next(e["attackerId"] for e in res.events if e["kind"] == "attack"))
    assert firsts == {"a1", "b1"}


def test_switch_resolves_before_attacks_and_uses_the_turn():
    s = snap(
        A=[mk("a1", "A", spd=1), mk("a2", "A", "paper", hp=40)],
        B=[mk("b1", "B", "rock", spd=20, str_=10)],
    )
    res = resolve_turn(s, {"A": {"kind": "switch", "creatureId": "a2"},
                           "B": {"kind": "attack", "targetPlayerId": "A"}}, MID)
    assert res.events[0] == {"kind": "switch", "playerId": "A", "fromId": "a1", "toId": "a2"}
    hit = res.events[1]
    assert hit["targetId"] == "a2" and hit["multiplier"] == 0.5  # rock vs the new paper creature
    assert len([e for e in res.events if e["kind"] == "attack"]) == 1  # A did not attack


def test_invalid_switch_becomes_auto_attack():
    s = snap(A=[mk("a1", "A")], B=[mk("b1", "B")])
    res = resolve_turn(s, {"A": {"kind": "switch", "creatureId": "nope"}}, MID)
    assert any(e["kind"] == "attack" and e["attackerId"] == "a1" for e in res.events)


def test_ko_d_attacker_does_nothing_and_attack_on_ko_d_target_fizzles():
    # B (fast) KOs A's active; A's slower attack then does nothing. C attacks A after the KO: fizzle.
    s = snap(
        A=[mk("a1", "A", hp=5, spd=5), mk("a2", "A")],
        B=[mk("b1", "B", str_=20, spd=20)],
        C=[mk("c1", "C", spd=1)],
    )
    res = resolve_turn(s, {"A": {"kind": "attack", "targetPlayerId": "B"},
                           "B": {"kind": "attack", "targetPlayerId": "A"},
                           "C": {"kind": "attack", "targetPlayerId": "A"}}, MID)
    kinds = [(e["kind"], e.get("attackerId")) for e in res.events]
    assert ("attack", "b1") in kinds
    assert ("attack", "a1") not in kinds
    assert ("fizzle", "c1") in kinds
    assert res.events[-1] == {"kind": "autoSend", "playerId": "A", "creatureId": "a2"}
    assert res.snapshot.active["A"] == "a2"


def test_elimination_and_winner():
    s = snap(A=[mk("a1", "A", hp=1, spd=1)], B=[mk("b1", "B", spd=20)])
    res = resolve_turn(s, {}, MID)
    assert {"kind": "eliminated", "playerId": "A"} in res.events
    assert res.snapshot.alive_players == ["B"]
    assert res.winner_ids == ["B"]


def test_no_winner_while_two_remain_and_input_untouched():
    s = snap(A=[mk("a1", "A")], B=[mk("b1", "B")], C=[mk("c1", "C")])
    res = resolve_turn(s, {}, MID)
    assert res.winner_ids is None
    assert all(c.hp == 30 for cs in s.rosters.values() for c in cs)  # pure: input not mutated


def test_cannot_target_self_or_eliminated():
    s = snap(A=[mk("a1", "A")], B=[mk("b1", "B")], C=[mk("c1", "C")])
    s.alive_players = ["A", "B"]
    res = resolve_turn(s, {"A": {"kind": "attack", "targetPlayerId": "C"},
                           "B": {"kind": "attack", "targetPlayerId": "B"}}, MID)
    targets = {e["targetId"] for e in res.events if e["kind"] == "attack"}
    assert targets <= {"a1", "b1"} and "c1" not in targets


def test_timer_winners_tiebreaks():
    a = [mk("a1", "A", hp=10), mk("a2", "A", hp=10)]
    b = [mk("b1", "B", hp=50), mk("b2", "B", hp=0)]
    c = [mk("c1", "C", hp=5), mk("c2", "C", hp=15)]
    s = BattleSnapshot({"A": a, "B": b, "C": c}, {}, ["A", "B", "C"])
    assert timer_winners(s) == ["C"] or timer_winners(s) == ["A", "C"]
    # A and C both have 2 alive and 20 HP: co-winners. B has more HP but fewer creatures.
    assert sorted(timer_winners(s)) == ["A", "C"]
    c[1].hp = 16
    assert timer_winners(s) == ["C"]


def test_forfeited_player_leaves_the_battle():
    # A forfeit = not in alive_players: attacks aimed at them fizzle, and they don't act.
    s = snap(A=[mk("a1", "A")], B=[mk("b1", "B", spd=20)], C=[mk("c1", "C")])
    s.alive_players = ["B", "C"]
    res = resolve_turn(s, {"B": {"kind": "attack", "targetPlayerId": "A"}}, MID)
    assert all(e.get("attackerId") != "a1" for e in res.events)
    assert all(e.get("targetId") != "a1" for e in res.events)
