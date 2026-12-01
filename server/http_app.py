"""Plain-HTTP routes served next to Socket.IO on the same ASGI app.

GET  /health      -> {"ok": true}             (Render health check)
POST /dev/token   -> {token, user}            (only when ALLOW_DEV_LOGIN=1; stand-in for the REST
                                                API's /api/auth/login until Role D ships it)

CORS is open (`*`), as in the spec: auth uses bearer tokens, not cookies, and Capacitor
(https://localhost) and Electron (file://) need it.
"""

from __future__ import annotations

import json
from typing import Any, Awaitable, Callable

from .auth import User, dev_user_id, mint_token, validate_username
from .config import Config

Scope = dict[str, Any]
Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]

MAX_BODY_BYTES = 4096
CORS_HEADERS = [
    (b"access-control-allow-origin", b"*"),
    (b"access-control-allow-methods", b"GET, POST, OPTIONS"),
    (b"access-control-allow-headers", b"content-type, authorization"),
    (b"access-control-max-age", b"600"),
]


class BodyTooLarge(Exception):
    """The request body is bigger than MAX_BODY_BYTES."""


async def _send_json(send: Send, status: int, body: Any, head_only: bool = False) -> None:
    payload = json.dumps(body).encode("utf-8")
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(payload)).encode()),
        *CORS_HEADERS,
    ]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    # HEAD gets the same headers (content-length included) but no body.
    await send({"type": "http.response.body", "body": b"" if head_only else payload})


async def _read_body(receive: Receive) -> bytes:
    chunks: list[bytes] = []
    size = 0
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            break
        chunk = message.get("body", b"")
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            raise BodyTooLarge()
        chunks.append(chunk)
        if not message.get("more_body", False):
            break
    return b"".join(chunks)


def create_http_app(config: Config) -> Callable[[Scope, Receive, Send], Awaitable[None]]:
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif message["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        if scope["type"] != "http":
            return

        method, path = scope["method"], scope["path"].rstrip("/") or "/"

        if method == "OPTIONS":
            await send({"type": "http.response.start", "status": 204, "headers": CORS_HEADERS})
            await send({"type": "http.response.body", "body": b""})
            return

        if path == "/health" and method in ("GET", "HEAD"):
            await _send_json(send, 200, {"ok": True}, head_only=method == "HEAD")
            return

        if path == "/dev/token" and config.allow_dev_login:
            if method != "POST":
                await _send_json(send, 405, {"error": "Use POST."})
                return
            await _dev_token(config, receive, send)
            return

        await _send_json(send, 404, {"error": "Not found."})

    return app


async def _dev_token(config: Config, receive: Receive, send: Send) -> None:
    try:
        raw = await _read_body(receive)
    except BodyTooLarge:
        await _send_json(send, 413, {"error": f"Body must be at most {MAX_BODY_BYTES} bytes."})
        return
    try:
        body = json.loads(raw or b"{}")
    except (ValueError, UnicodeDecodeError):
        await _send_json(send, 400, {"error": "Body must be JSON."})
        return
    username = body.get("username") if isinstance(body, dict) else None
    if isinstance(username, str):
        username = username.strip()
    problem = validate_username(username)
    if problem:
        await _send_json(send, 400, {"error": problem})
        return
    assert isinstance(username, str)
    user = User(user_id=dev_user_id(username), username=username)
    token = mint_token(user, config.jwt_secret)
    # Same shape as AuthResponse in packages/shared/src/types.ts.
    await _send_json(
        send, 200, {"token": token, "user": {"userId": user.user_id, "username": user.username}}
    )
