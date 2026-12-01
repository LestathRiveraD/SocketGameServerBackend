"""Ack envelope + plain-HTTP routes. Uses asyncio.run, so no socket library is needed."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace

import pytest
from pydantic import Field

from server.acks import ERROR_CODES, EmptyPayload, GameError, Payload, fail, handler, ok
from server.auth import verify_token
from server.http_app import create_http_app
from tests.conftest import SECRET

# ---- ack envelope -------------------------------------------------------------------------


def test_ok_and_fail_shapes():
    assert ok() == {"ok": True}
    assert ok(code="KXRT") == {"ok": True, "code": "KXRT"}
    assert fail("ROOM_FULL", "full") == {"ok": False, "error": {"code": "ROOM_FULL", "message": "full"}}


def test_fail_rejects_unknown_codes():
    with pytest.raises(ValueError):
        fail("NOPE", "x")  # type: ignore[arg-type]


def test_error_codes_match_events_ts():
    # packages/shared/src/events.ts, ErrorCode (same order).
    assert ERROR_CODES == (
        "UNAUTHORIZED", "ROOM_NOT_FOUND", "ROOM_FULL", "IN_PROGRESS", "NOT_HOST",
        "NOT_ENOUGH_PLAYERS", "WRONG_PHASE", "INVALID_PAYLOAD", "ALREADY_SUBMITTED",
        "NOT_ROLLED", "IMAGE_TOO_LARGE", "INTERNAL",
    )


class Code(Payload):
    code: str = Field(max_length=16)


@handler(Code)
async def echo(sid, payload: Code):
    if payload.code == "BOOM":
        raise RuntimeError("unexpected")
    if payload.code == "FULL":
        raise GameError("ROOM_FULL", "That room is full.")
    return ok(code=payload.code)


@handler(EmptyPayload)
async def empty(sid, payload):
    return ok()


def run(coro):
    return asyncio.run(coro)


def test_handler_valid_payload_and_whitespace_strip():
    assert run(echo("sid", {"code": "  KXRT "})) == {"ok": True, "code": "KXRT"}


@pytest.mark.parametrize("bad", [None, {}, {"code": 5}, "KXRT", [1], {"code": "x" * 17}])
def test_handler_invalid_payload_never_raises(bad):
    res = run(echo("sid", bad))
    assert res["ok"] is False and res["error"]["code"] == "INVALID_PAYLOAD"


def test_handler_maps_game_error_and_unexpected_errors():
    assert run(echo("sid", {"code": "FULL"}))["error"]["code"] == "ROOM_FULL"
    assert run(echo("sid", {"code": "BOOM"}))["error"]["code"] == "INTERNAL"


def test_empty_payload_accepts_missing_and_extra_keys():
    assert run(empty("sid")) == {"ok": True}
    assert run(empty("sid", {})) == {"ok": True}
    assert run(empty("sid", {"extra": 1})) == {"ok": True}


# ---- HTTP: /health and /dev/token ---------------------------------------------------------


async def call(app, method, path, body: bytes = b""):
    sent: list[dict] = []
    messages = [{"type": "http.request", "body": body, "more_body": False}]

    async def receive():
        return messages.pop(0) if messages else {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    await app({"type": "http", "method": method, "path": path, "headers": []}, receive, send)
    start = sent[0]
    raw = sent[1]["body"] if len(sent) > 1 else b""
    headers = dict(start["headers"])
    return start["status"], (json.loads(raw) if raw else None), headers


def test_health(config):
    status, body, headers = run(call(create_http_app(config), "GET", "/health"))
    assert (status, body) == (200, {"ok": True})
    assert headers[b"access-control-allow-origin"] == b"*"


def test_health_head_has_no_body(config):
    status, body, headers = run(call(create_http_app(config), "HEAD", "/health"))
    assert (status, body) == (200, None)
    assert headers[b"content-length"] == b"12"  # same headers as GET: {"ok": true}


def test_dev_token_body_too_large_is_413(config):
    big = b'{"username": "' + b"a" * 5000 + b'"}'
    status, body, _ = run(call(create_http_app(config), "POST", "/dev/token", big))
    assert status == 413 and "error" in body


def test_cors_preflight(config):
    status, _, headers = run(call(create_http_app(config), "OPTIONS", "/dev/token"))
    assert status == 204
    assert b"content-type" in headers[b"access-control-allow-headers"]


def test_dev_token_issues_a_valid_jwt(config):
    status, body, _ = run(call(create_http_app(config), "POST", "/dev/token", b'{"username": " test1 "}'))
    assert status == 200
    assert body["user"] == {"userId": "u_test1", "username": "test1"}
    user = verify_token(body["token"], SECRET)
    assert (user.user_id, user.username) == ("u_test1", "test1")


@pytest.mark.parametrize("payload", [b"", b"not json", b'{"username": "x"}', b'{"username": "bad name"}', b"[]"])
def test_dev_token_rejects_bad_input(config, payload):
    status, body, _ = run(call(create_http_app(config), "POST", "/dev/token", payload))
    assert status == 400 and "error" in body


def test_dev_token_is_off_unless_enabled(config):
    app = create_http_app(replace(config, allow_dev_login=False))
    status, _, _ = run(call(app, "POST", "/dev/token", b'{"username": "test1"}'))
    assert status == 404


def test_unknown_path_is_404(config):
    assert run(call(create_http_app(config), "GET", "/nope"))[0] == 404
