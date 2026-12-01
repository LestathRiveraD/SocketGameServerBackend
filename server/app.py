"""Builds the ASGI app: Socket.IO (live game) + plain HTTP routes (health, dev login).

Event names, payloads and acks follow packages/shared/src/events.ts. After every change the server
sends each affected player their own `room:state` (spec section 5): the client renders whatever the
last state says.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Literal, Optional, Union

from pydantic import Field

import socketio

from .acks import Ack, EmptyPayload, GameError, Payload, handler, ok
from .auth import AuthError, User, token_from_auth, verify_token
from .config import Config
from .game.room import Room
from .game.room_manager import RoomManager
from .game.view import build_room_state
from .http_app import create_http_app
from .images import UploadError
from .sessions import Sessions

log = logging.getLogger("sketchmon")

MAX_HTTP_BUFFER_SIZE = 1_000_000  # 1 MB, so drawing uploads (<= 400 KB as a data URL) fit


class JoinPayload(Payload):
    # Any string is accepted: a malformed code is answered with ROOM_NOT_FOUND, like an unknown one.
    code: str


class PromptPayload(Payload):
    text: str


class RollPayload(Payload):
    round: int


class DrawingPayload(Payload):
    round: int
    name: str
    type: Literal["rock", "paper", "scissors"]
    image: str


class AttackAction(Payload):
    kind: Literal["attack"]
    targetPlayerId: str


class SwitchAction(Payload):
    kind: Literal["switch"]
    creatureId: str


class BattleActionPayload(Payload):
    turn: int
    action: Annotated[Union[AttackAction, SwitchAction], Field(discriminator="kind")]


class PingPayload(Payload):
    n: int


class GameServer:
    """Owns the Socket.IO server, the socket <-> user map and the rooms."""

    def __init__(self, config: Config, manager: Optional[RoomManager] = None) -> None:
        self.config = config
        self.sessions = Sessions()
        self.rooms = manager or RoomManager(empty_room_ttl_s=config.room_empty_ttl_s)
        self.rooms.on_change = self._on_timed_change
        self._base_urls: dict[str, str] = {}  # user_id -> base URL from their latest handshake
        self.rooms.flow.base_url_for = self.base_url_for
        self.sio = socketio.AsyncServer(
            async_mode="asgi",
            cors_allowed_origins="*",
            max_http_buffer_size=MAX_HTTP_BUFFER_SIZE,
            logger=False,
            engineio_logger=False,
        )
        self._register()

    # ---- state out -------------------------------------------------------------------------

    async def send_state(self, room: Room, user_id: str) -> None:
        sid = self.sessions.sid_for(user_id)
        if sid is not None:
            state = build_room_state(room, user_id, self.rooms.flow.assignment)
            await self.sio.emit("room:state", state, to=sid)

    async def broadcast(self, *rooms: Optional[Room]) -> None:
        """Sends each seated, connected player of each room their personalised room:state."""
        seen: set[str] = set()
        for room in rooms:
            if room is None or room.code in seen:
                continue
            seen.add(room.code)
            # Room-wide events first (battle:turn must arrive right before its room:state).
            outbox, room.outbox = room.outbox, []
            for event, data in outbox:
                await self.sio.emit(event, data, to=room.code)
            for player in room.seated():
                await self.send_state(room, player.user_id)

    def _on_timed_change(self, room: Room) -> None:
        """A timer changed a room (e.g. a disconnected player was dropped from the lobby)."""
        self.sio.start_background_task(self.broadcast, room)

    def base_url_for(self, user_id: str) -> str:
        """Where clients load drawings from: PUBLIC_URL, else the URL this user connected to."""
        if self.config.public_url:
            return self.config.public_url
        return self._base_urls.get(user_id) or next(iter(self._base_urls.values()), "")

    @staticmethod
    def _base_url_from(environ: dict[str, Any]) -> str:
        host = environ.get("HTTP_X_FORWARDED_HOST") or environ.get("HTTP_HOST") or ""
        if not host:
            return ""
        proto = (environ.get("HTTP_X_FORWARDED_PROTO") or environ.get("wsgi.url_scheme") or "http")
        proto = proto.split(",")[0].strip()
        proto = {"wss": "https", "ws": "http"}.get(proto, proto)
        return f"{proto}://{host.split(',')[0].strip()}"

    def _user(self, sid: str) -> User:
        user = self.sessions.user_for(sid)
        if user is None:  # should not happen: connect refuses sockets without a valid token
            raise GameError("UNAUTHORIZED", "Not logged in.")
        return user

    async def _move_socket(self, sid: str, old: Optional[Room], new: Optional[Room]) -> None:
        if old is not None and old is not new:
            await self.sio.leave_room(sid, old.code)
        if new is not None:
            await self.sio.enter_room(sid, new.code)

    # ---- handlers --------------------------------------------------------------------------

    def _register(self) -> None:
        sio = self.sio

        @sio.event
        async def connect(sid: str, environ: dict[str, Any], auth: Any = None) -> None:
            try:
                user = verify_token(token_from_auth(auth), self.config.jwt_secret)
            except AuthError as exc:
                # socket.io-client sees err.message === "UNAUTHORIZED" and err.data = {code, message}.
                raise socketio.exceptions.ConnectionRefusedError(
                    "UNAUTHORIZED", {"code": "UNAUTHORIZED", "message": str(exc)}
                ) from exc

            previous = self.sessions.attach(sid, user)
            base = self._base_url_from(environ)
            if base:
                self._base_urls[user.user_id] = base
            if previous is not None:
                log.info("%s reconnected; dropping old socket %s", user.username, previous)
                await sio.disconnect(previous)

            room = self.rooms.room_of(user.user_id)
            if room is not None:
                # Back in their room (spec 5): re-attach and re-send state right away. Events sent
                # before the connect handler returns reach the client before its "connect" event;
                # socket.io-client buffers them and delivers them once connected.
                await sio.enter_room(sid, room.code)
                changed = self.rooms.reconnect(user.user_id) is not None
                await self.send_state(room, user.user_id)
                if changed:
                    for p in room.seated():
                        if p.user_id != user.user_id:
                            await self.send_state(room, p.user_id)

        @sio.event
        async def disconnect(sid: str, *_reason: Any) -> None:
            user, was_current = self.sessions.detach(sid)
            if user is None or not was_current:
                return  # unknown socket, or one that a newer connection replaced
            # Flag it; in the lobby the player is dropped after the 15 s grace (see RoomManager).
            await self.broadcast(self.rooms.disconnect(user.user_id))

        @sio.on("room:create")
        @handler(EmptyPayload)
        async def room_create(sid: str, _payload: EmptyPayload) -> Ack:
            user = self._user(sid)
            old = self.rooms.room_of(user.user_id)
            room, changed = self.rooms.create(user.user_id, user.username)
            await self._move_socket(sid, old, room)
            # State goes out before the ack, so the room is already in the client's store when the
            # ack makes it navigate to #/room/CODE.
            await self.broadcast(room, *changed)
            return ok(code=room.code)

        @sio.on("room:join")
        @handler(JoinPayload)
        async def room_join(sid: str, payload: JoinPayload) -> Ack:
            user = self._user(sid)
            old = self.rooms.room_of(user.user_id)
            room, changed = self.rooms.join(user.user_id, user.username, payload.code)
            await self._move_socket(sid, old, room)
            await self.broadcast(room, *changed)
            return ok()

        @sio.on("room:leave")
        @handler(EmptyPayload)
        async def room_leave(sid: str, _payload: EmptyPayload) -> Ack:
            user = self._user(sid)
            room = self.rooms.leave(user.user_id)
            if room is not None:
                await sio.leave_room(sid, room.code)
                await self.broadcast(room)
            return ok()

        @sio.on("game:start")
        @handler(EmptyPayload)
        async def game_start(sid: str, _payload: EmptyPayload) -> Ack:
            user = self._user(sid)
            room = self.rooms.start(user.user_id)
            await self.broadcast(room)
            return ok()

        @sio.on("prompt:submit")
        @handler(PromptPayload)
        async def prompt_submit(sid: str, payload: PromptPayload) -> Ack:
            user = self._user(sid)
            await self.broadcast(self.rooms.submit_prompt(user.user_id, payload.text))
            return ok()

        @sio.on("creature:roll")
        @handler(RollPayload)
        async def creature_roll(sid: str, payload: RollPayload) -> Ack:
            user = self._user(sid)
            room, stats = self.rooms.roll(user.user_id, payload.round)
            await self.send_state(room, user.user_id)  # me.assignment.rolled
            return ok(**stats)

        @sio.on("drawing:submit")
        @handler(DrawingPayload)
        async def drawing_submit(sid: str, payload: DrawingPayload) -> Ack:
            user = self._user(sid)
            prepared = self.rooms.prepare_drawing(
                user.user_id, payload.round, payload.name, payload.type, payload.image
            )
            try:
                await self.rooms.flow.images.upload(prepared.key, prepared.data, prepared.ext)
            except UploadError as exc:
                raise GameError("INTERNAL", "Couldn't save your drawing, try again.") from exc
            room = self.rooms.commit_drawing(user.user_id, prepared)
            await self.broadcast(room)
            return ok()

        @sio.on("battle:action")
        @handler(BattleActionPayload)
        async def battle_action(sid: str, payload: BattleActionPayload) -> Ack:
            user = self._user(sid)
            action = payload.action.model_dump()
            await self.broadcast(self.rooms.act(user.user_id, payload.turn, action))
            return ok()

        @sio.on("game:playAgain")
        @handler(EmptyPayload)
        async def game_play_again(sid: str, _payload: EmptyPayload) -> Ack:
            user = self._user(sid)
            await self.broadcast(self.rooms.play_again(user.user_id))
            return ok()

        if self.config.allow_dev_login:

            @sio.on("ping")
            @handler(PingPayload)
            async def ping(sid: str, payload: PingPayload) -> Ack:
                """Debug only: shows the ack envelope for valid and invalid payloads."""
                return ok(pong=payload.n)


def create_app(
    config: Config, manager: Optional[RoomManager] = None, aws_session: Any = None
) -> tuple[Any, GameServer]:
    game = GameServer(config, manager)
    runtime = None
    if config.aws_enabled:
        from .aws import build_aws
        from .aws_credentials import AwsRuntime

        images, matches = build_aws(config, aws_session)
        flow = game.rooms.flow
        if images is not None:
            flow.images = images  # S3: uploads + presigned URLs; /images/... then answers 404
        if matches is not None:
            flow.on_match_end = lambda room: matches.save_room(room, flow.now_ms())
        # Lets POST /admin/aws-credentials swap the keys of these two stores without a redeploy.
        runtime = AwsRuntime(config, images, matches)
    http = create_http_app(config, images=game.rooms.flow.images, aws=runtime)
    asgi = socketio.ASGIApp(game.sio, other_asgi_app=http)
    return asgi, game
