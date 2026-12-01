"""Plain-HTTP routes served next to Socket.IO on the same ASGI app.

GET  /health      -> {"ok": true}             (Render health check)
GET  /images/{matchId}/{creatureId}.{webp|png}  -> a drawing (in-memory store, see images.py)
POST /dev/token   -> {token, user}            (only when ALLOW_DEV_LOGIN=1; stand-in for the REST
                                                API's /api/auth/login until Role D ships it)
GET  /admin/aws-credentials -> which AWS keys are in use (masked)   } only when ADMIN_TOKEN is set,
POST /admin/aws-credentials -> swap the AWS keys, no redeploy       } with "Authorization: Bearer
                                                                      <ADMIN_TOKEN>" (aws_credentials.py)

CORS is open (`*`), as in the spec: auth uses bearer tokens, not cookies, and Capacitor
(https://localhost) and Electron (file://) need it.
"""

from __future__ import annotations

import hmac
import json
import logging
import re
from typing import Any, Awaitable, Callable, Optional

from .auth import User, dev_user_id, mint_token, validate_username
from .aws_credentials import AwsRuntime, CredentialError, parse_credentials
from .config import Config
from .images import ImageStore

log = logging.getLogger("sketchmon")

_IMAGE_PATH = re.compile(r"^/images/([A-Za-z0-9_-]{1,64}/[A-Za-z0-9_-]{1,64}\.(?:webp|png))$")

Scope = dict[str, Any]
Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]

MAX_BODY_BYTES = 4096
MAX_ADMIN_BODY_BYTES = 16 * 1024  # a Learner Lab session token alone is ~1 KB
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


async def _read_body(receive: Receive, limit: int = MAX_BODY_BYTES) -> bytes:
    chunks: list[bytes] = []
    size = 0
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            break
        chunk = message.get("body", b"")
        size += len(chunk)
        if size > limit:
            raise BodyTooLarge()
        chunks.append(chunk)
        if not message.get("more_body", False):
            break
    return b"".join(chunks)


def create_http_app(
    config: Config, images: Optional[ImageStore] = None, aws: Optional[AwsRuntime] = None
) -> Callable[[Scope, Receive, Send], Awaitable[None]]:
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

        image_match = _IMAGE_PATH.match(path)
        if image_match and images is not None and method in ("GET", "HEAD"):
            found = images.get(image_match.group(1))
            if found is None:
                await _send_json(send, 404, {"error": "No such drawing."})
                return
            data, content_type = found
            headers = [
                (b"content-type", content_type.encode()),
                (b"content-length", str(len(data)).encode()),
                (b"cache-control", b"private, max-age=3600"),
                *CORS_HEADERS,
            ]
            await send({"type": "http.response.start", "status": 200, "headers": headers})
            await send({"type": "http.response.body", "body": b"" if method == "HEAD" else data})
            return

        if path == "/admin/aws-credentials" and config.admin_token:
            await _admin_aws(config, aws, scope, method, receive, send)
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


def _bearer(scope: Scope) -> str:
    for name, value in scope.get("headers", []):
        if name.lower() == b"authorization":
            text = value.decode("latin-1").strip()
            return text[7:].strip() if text.lower().startswith("bearer ") else ""
    return ""


async def _admin_aws(
    config: Config, aws: Optional[AwsRuntime], scope: Scope, method: str, receive: Receive, send: Send
) -> None:
    """GET: which keys are in use. POST {accessKeyId, secretAccessKey, sessionToken}: swap them."""
    if not hmac.compare_digest(_bearer(scope).encode(), config.admin_token.encode()):
        await _send_json(send, 401, {"error": "Wrong or missing admin token."})
        return
    if method not in ("GET", "POST"):
        await _send_json(send, 405, {"error": "Use GET or POST."})
        return
    if aws is None:
        await _send_json(send, 409, {"error": "AWS is off on this server (no S3_BUCKET / DDB_* tables set)."})
        return
    if method == "GET":
        await _send_json(send, 200, aws.status())
        return
    try:
        raw = await _read_body(receive, MAX_ADMIN_BODY_BYTES)
        creds = parse_credentials(json.loads(raw or b"{}"))
    except BodyTooLarge:
        await _send_json(send, 413, {"error": "Body too large."})
        return
    except (ValueError, UnicodeDecodeError):
        await _send_json(send, 400, {"error": "Body must be JSON."})
        return
    except CredentialError as exc:
        await _send_json(send, 400, {"error": str(exc), "hint": exc.hint})
        return
    try:
        result = await aws.rotate(creds)
    except CredentialError as exc:
        log.warning("AWS key rotation refused: %s %s", exc, exc.hint)
        await _send_json(send, 400, {"error": str(exc), "hint": exc.hint})
        return
    log.info("AWS keys rotated through /admin: now %s (account %s)", creds.masked(), result.get("account"))
    await _send_json(send, 200, result)
