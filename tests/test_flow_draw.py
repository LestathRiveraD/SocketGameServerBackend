"""Draw rounds: assignments, creature:roll, drawing:submit, timeouts, image route."""

from __future__ import annotations

import asyncio
import base64

import pytest

from server.acks import GameError
from server.game import rules
from server.game.view import build_room_state
from server.http_app import create_http_app
from server.images import BLANK_PNG, decode_drawing
from tests.conftest import FakeTime
from tests.helpers import PNG_URL, USERS, WEBP_URL, draw_round, finish_prompts, make_manager, start_match

DRAW_MS = rules.TIMERS_MS["drawRound"]


@pytest.fixture
def t() -> FakeTime:
    return FakeTime()


@pytest.fixture
def mgr(t):
    return make_manager(t)


@pytest.fixture
def room(mgr):
    r = start_match(mgr)
    finish_prompts(mgr, r)
    return r


def code(exc: pytest.ExceptionInfo) -> str:
    return exc.value.code


def test_rotation_over_three_rounds(mgr, room):
    drawn: dict[str, set[str]] = {uid: set() for uid, _ in USERS}
    for r in (1, 2, 3):
        assert room.phase == "draw" and room.round == r
        for uid, _ in USERS:
            a = mgr.flow.assignment(room, uid)
            assert a["round"] == r
            author = mgr.flow.prompt_author(room, uid)
            assert a["prompt"] == f"prompt by {author.user_id}"
            drawn[uid].add(author.user_id)
        draw_round(mgr, room)
    for uid, _ in USERS:
        assert drawn[uid] == {u for u, _ in USERS} - {uid}  # everyone else's prompt, once each
    assert room.phase == "battle"
    assert len(room.creatures) == 12


def test_roll_is_once_per_round_and_in_range(mgr, room):
    _, first = mgr.roll("u_test1", 1)
    _, again = mgr.roll("u_test1", 1)
    assert first == again
    assert 20 <= first["hp"] <= 50 and 1 <= first["str"] <= 20 and 1 <= first["spd"] <= 20
    assert mgr.flow.assignment(room, "u_test1")["rolled"] == first
    assert "rolled" not in mgr.flow.assignment(room, "u_test2")


def test_roll_wrong_round(mgr, room):
    with pytest.raises(GameError) as err:
        mgr.roll("u_test1", 2)
    assert code(err) == "WRONG_PHASE"


def test_submit_requires_roll(mgr, room):
    with pytest.raises(GameError) as err:
        mgr.submit_drawing("u_test1", 1, "Rocky", "rock", PNG_URL)
    assert code(err) == "NOT_ROLLED"


def test_submit_creates_creature_with_rolled_stats(mgr, room):
    _, stats = mgr.roll("u_test1", 1)
    mgr.submit_drawing("u_test1", 1, "  Rocky  ", "rock", WEBP_URL)
    c = room.creatures[0]
    assert (c.name, c.type, c.round, c.owner_id) == ("Rocky", "rock", 1, "u_test1")
    assert (c.max_hp, c.hp, c.str, c.spd) == (stats["hp"], stats["hp"], stats["str"], stats["spd"])
    assert c.prompt_author_id == mgr.flow.prompt_author(room, "u_test1").user_id
    assert c.image_url == f"http://test/images/{room.match_id}/{c.id}.webp"
    assert room.player("u_test1").done
    with pytest.raises(GameError) as err:
        mgr.submit_drawing("u_test1", 1, "Again", "rock", WEBP_URL)
    assert code(err) == "ALREADY_SUBMITTED"


@pytest.mark.parametrize(
    "name,type_,image,expected",
    [
        ("", "rock", PNG_URL, "INVALID_PAYLOAD"),
        ("x" * 25, "rock", PNG_URL, "INVALID_PAYLOAD"),
        ("Ok", "lizard", PNG_URL, "INVALID_PAYLOAD"),
        ("Ok", "rock", "data:image/gif;base64,R0lGOD", "INVALID_PAYLOAD"),
        ("Ok", "rock", "data:image/png;base64,!!!!", "INVALID_PAYLOAD"),
        ("Ok", "rock", WEBP_URL.replace("image/webp", "image/png"), "INVALID_PAYLOAD"),
        ("Ok", "rock", "data:image/png;base64," + "A" * 600_000, "IMAGE_TOO_LARGE"),
    ],
)
def test_submit_validation(mgr, room, name, type_, image, expected):
    mgr.roll("u_test1", 1)
    with pytest.raises(GameError) as err:
        mgr.submit_drawing("u_test1", 1, name, type_, image)
    assert code(err) == expected
    assert room.creatures == []


def test_image_limit_is_on_decoded_bytes():
    big = BLANK_PNG + b"\x00" * (rules.LIMITS["imageMaxBytes"] - len(BLANK_PNG) + 1)
    with pytest.raises(GameError) as err:
        decode_drawing("data:image/png;base64," + base64.b64encode(big).decode())
    assert code(err) == "IMAGE_TOO_LARGE"
    ok_size = big[:-1]
    assert decode_drawing("data:image/png;base64," + base64.b64encode(ok_size).decode())[1] == "png"


def test_timeout_auto_submits_missing_players(mgr, room, t):
    mgr.roll("u_test2", 1)
    _, stats2 = mgr.roll("u_test2", 1)
    mgr.roll("u_test1", 1)
    mgr.submit_drawing("u_test1", 1, "Rocky", "rock", PNG_URL)
    t.advance(DRAW_MS)
    assert room.round == 2
    assert len(room.creatures) == 4
    auto = [c for c in room.creatures if c.owner_id != "u_test1"]
    assert all(c.name == "Unnamed #1" and c.type in ("rock", "paper", "scissors") for c in auto)
    assert next(c for c in auto if c.owner_id == "u_test2").max_hp == stats2["hp"]  # kept its roll
    assert all(c.image_url.endswith(".png") for c in auto)
    assert mgr.notified[-1] is room


def test_full_timeout_reaches_battle(mgr, room, t):
    t.advance(DRAW_MS * 3)
    assert room.phase == "battle"
    assert len(room.creatures) == 12


def test_view_shows_assignment_and_own_creatures_only(mgr, room):
    mgr.roll("u_test1", 1)
    mgr.submit_drawing("u_test1", 1, "Rocky", "rock", PNG_URL)
    mine = build_room_state(room, "u_test1", mgr.flow.assignment)
    other = build_room_state(room, "u_test2", mgr.flow.assignment)
    assert mine["me"]["assignment"]["round"] == 1 and "rolled" in mine["me"]["assignment"]
    assert "rolled" not in other["me"]["assignment"]
    assert [c["name"] for c in mine["creatures"]] == ["Rocky"]
    assert other["creatures"] == []
    assert mine["players"][0]["done"] is True


def test_images_dropped_on_play_again_or_delete(mgr, room):
    draw_round(mgr, room)
    assert len(mgr.flow.images) == 4
    old = room.match_id
    mgr.flow.start_prompt(room)
    assert room.match_id != old and len(mgr.flow.images) == 0


def _get(app, path: str) -> tuple[int, dict, bytes]:
    sent: list[dict] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg):
        sent.append(msg)

    asyncio.run(app({"type": "http", "method": "GET", "path": path, "headers": []}, receive, send))
    headers = dict(sent[0].get("headers", []))
    return sent[0]["status"], headers, sent[1]["body"]


def test_image_route_serves_stored_drawings(mgr, room, config):
    mgr.roll("u_test1", 1)
    mgr.submit_drawing("u_test1", 1, "Rocky", "rock", PNG_URL)
    app = create_http_app(config, images=mgr.flow.images)
    path = room.creatures[0].image_url.removeprefix("http://test")
    status, headers, body = _get(app, path)
    assert status == 200 and headers[b"content-type"] == b"image/png" and body == BLANK_PNG
    assert _get(app, f"/images/{room.match_id}/nope.png")[0] == 404
    assert _get(app, "/images/../etc/passwd")[0] == 404
