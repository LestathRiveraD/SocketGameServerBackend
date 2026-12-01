"""The ack envelope (spec section 5) and payload validation.

Every client -> server handler returns `ok(...)` or `fail(code, message)`; python-socketio sends the
returned dict as the acknowledgement, which the client reads with `emitWithAck`. Handlers never raise
into the socket layer: bad payloads become INVALID_PAYLOAD, GameError becomes its own code and anything
unexpected becomes INTERNAL (and is logged).
"""

from __future__ import annotations

import functools
import logging
from typing import Any, Awaitable, Callable, Literal, Optional, TypeVar, get_args

from pydantic import BaseModel, ConfigDict, ValidationError

log = logging.getLogger("sketchmon.acks")

# Same strings, same order as ErrorCode in packages/shared/src/events.ts.
ErrorCode = Literal[
    "UNAUTHORIZED",
    "ROOM_NOT_FOUND",
    "ROOM_FULL",
    "IN_PROGRESS",
    "NOT_HOST",
    "NOT_ENOUGH_PLAYERS",
    "WRONG_PHASE",
    "INVALID_PAYLOAD",
    "ALREADY_SUBMITTED",
    "NOT_ROLLED",
    "IMAGE_TOO_LARGE",
    "INTERNAL",
]
ERROR_CODES: tuple[str, ...] = get_args(ErrorCode)

Ack = dict[str, Any]


def ok(**data: Any) -> Ack:
    return {"ok": True, **data}


def fail(code: ErrorCode, message: str) -> Ack:
    if code not in ERROR_CODES:  # a typo here would silently break the client's error handling
        raise ValueError(f"Unknown error code {code!r}")
    return {"ok": False, "error": {"code": code, "message": message}}


class GameError(Exception):
    """Raised by game logic for an expected refusal (wrong phase, room full...)."""

    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class Payload(BaseModel):
    """Base for every C -> S payload. Unknown keys are dropped (like zod's default)."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True, frozen=True)


class EmptyPayload(Payload):
    pass


def _validation_message(exc: ValidationError) -> str:
    first = exc.errors()[0]
    where = ".".join(str(p) for p in first.get("loc", ())) or "payload"
    return f"Invalid {where}: {first.get('msg', 'bad value')}."


P = TypeVar("P", bound=Payload)
Handler = Callable[[str, P], Awaitable[Ack]]


def handler(model: type[P]) -> Callable[[Handler[P]], Callable[..., Awaitable[Ack]]]:
    """Wraps `async def h(sid, payload: Model) -> Ack` into a python-socketio event handler."""

    def decorate(fn: Handler[P]) -> Callable[..., Awaitable[Ack]]:
        @functools.wraps(fn)
        async def wrapper(sid: str, data: Optional[Any] = None, *_extra: Any) -> Ack:
            try:
                payload = model.model_validate({} if data is None else data)
            except ValidationError as exc:
                return fail("INVALID_PAYLOAD", _validation_message(exc))
            try:
                result = await fn(sid, payload)
            except GameError as exc:
                return fail(exc.code, exc.message)
            except Exception:  # noqa: BLE001 - the client must always get an ack
                log.exception("Handler %s failed", fn.__name__)
                return fail("INTERNAL", "Something went wrong on the server.")
            return result

        return wrapper

    return decorate
