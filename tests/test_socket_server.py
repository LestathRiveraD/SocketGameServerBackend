"""End-to-end: a real uvicorn server and real socketio.AsyncClient players (#7 and #8 acceptance).

Needs requirements-dev.txt (python-socketio[asyncio_client], aiohttp, pytest-asyncio).
"""

from __future__ import annotations

import asyncio
import socket as stdlib_socket
from dataclasses import replace
from typing import Any, Callable, Optional

import pytest

socketio = pytest.importorskip("socketio")
aiohttp = pytest.importorskip("aiohttp")
uvicorn = pytest.importorskip("uvicorn")
pytest.importorskip("pytest_asyncio")

from server.app import create_app  # noqa: E402
from server.auth import User, dev_user_id, mint_token  # noqa: E402
from server.game.room_manager import RoomManager  # noqa: E402
from tests.conftest import SECRET  # noqa: E402

TIMEOUT = 3
GRACE_S = 1.0  # lobby reconnect grace in these tests (15 s in production)


def free_port() -> int:
    with stdlib_socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
async def server(config):
    cfg = replace(config, port=free_port(), room_empty_ttl_s=0.3)
    manager = RoomManager(empty_room_ttl_s=cfg.room_empty_ttl_s, reconnect_grace_s=GRACE_S)
    app, game = create_app(cfg, manager)
    uv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=cfg.port, log_level="warning", lifespan="off"))
    task = asyncio.create_task(uv.serve())
    for _ in range(200):
        if uv.started:
            break
        await asyncio.sleep(0.02)
    url = f"http://127.0.0.1:{cfg.port}"
    yield url, game
    uv.should_exit = True
    await asyncio.wait_for(task, 5)


def token_for(username: str, secret: str = SECRET) -> str:
    return mint_token(User(dev_user_id(username), username), secret)


class Client:
    def __init__(self, url: str, username: str) -> None:
        self.url = url
        self.username = username
        self.user_id = dev_user_id(username)
        self.sio = socketio.AsyncClient(reconnection=False)
        self.states: list[dict[str, Any]] = []
        self.connect_errors: list[Any] = []
        self._changed = asyncio.Event()

        @self.sio.on("room:state")
        async def _on_state(state):
            self.states.append(state)
            self._changed.set()

        @self.sio.event
        async def connect_error(data):
            self.connect_errors.append(data)

    async def connect(self, token: Optional[str] = None) -> None:
        await self.sio.connect(self.url, auth={"token": token or token_for(self.username)},
                               transports=["websocket"], wait_timeout=TIMEOUT)

    async def call(self, event: str, payload: Any = None) -> dict[str, Any]:
        return await self.sio.call(event, {} if payload is None else payload, timeout=TIMEOUT)

    @property
    def state(self) -> Optional[dict[str, Any]]:
        return self.states[-1] if self.states else None

    async def wait_for(self, pred: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
        async def loop():
            while not (self.state and pred(self.state)):
                self._changed.clear()
                await self._changed.wait()
            return self.state

        return await asyncio.wait_for(loop(), TIMEOUT)

    async def close(self) -> None:
        if self.sio.connected:
            await self.sio.disconnect()


@pytest.fixture
async def clients(server):
    url, _ = server
    made: list[Client] = []

    async def make(username: str, connect: bool = True) -> Client:
        c = Client(url, username)
        made.append(c)
        if connect:
            await c.connect()
        return c

    yield make
    for c in made:
        await c.close()


# ---- #7: transport, health, auth ----------------------------------------------------------


async def test_health(server):
    url, _ = server
    async with aiohttp.ClientSession() as http:
        async with http.get(f"{url}/health") as res:
            assert res.status == 200 and await res.json() == {"ok": True}


async def test_dev_token_connects(server, clients):
    url, _ = server
    async with aiohttp.ClientSession() as http:
        async with http.post(f"{url}/dev/token", json={"username": "test1"}) as res:
            body = await res.json()
    c = await clients("test1", connect=False)
    await c.connect(body["token"])
    assert c.sio.connected


@pytest.mark.parametrize("kind", ["missing", "expired", "wrong-secret", "garbage"])
async def test_bad_tokens_are_refused(server, kind):
    url, _ = server
    tokens = {
        "missing": None,
        "expired": mint_token(User("u_x", "x"), SECRET, now=0),
        "wrong-secret": token_for("test1", secret="another-secret-" + "y" * 40),
        "garbage": "mock-1700000000000",
    }
    c = Client(url, "test1")
    with pytest.raises(socketio.exceptions.ConnectionError):
        auth = {} if tokens[kind] is None else {"token": tokens[kind]}
        await c.sio.connect(url, auth=auth, transports=["websocket"], wait_timeout=TIMEOUT)
    assert c.connect_errors and "UNAUTHORIZED" in str(c.connect_errors[0])
    await c.close()


async def test_four_clients_at_once(server, clients):
    _, game = server
    players = await asyncio.gather(*(clients(f"test{i}") for i in range(1, 5)))
    assert all(p.sio.connected for p in players) and len(game.sessions) == 4


async def test_reconnect_replaces_old_socket(server, clients):
    _, game = server
    first = await clients("test1")
    second = await clients("test1")
    for _ in range(100):
        if not first.sio.connected:
            break
        await asyncio.sleep(0.02)
    assert not first.sio.connected and second.sio.connected
    assert len(game.sessions) == 1
    assert (await second.call("room:create"))["ok"] is True


async def test_ping_ack_envelope(server, clients):
    c = await clients("test1")
    assert await c.call("ping", {"n": 7}) == {"ok": True, "pong": 7}
    bad = await c.call("ping", {"n": "seven"})
    assert bad["ok"] is False and bad["error"]["code"] == "INVALID_PAYLOAD"


# ---- #8: rooms ----------------------------------------------------------------------------


async def test_full_lobby_flow(server, clients):
    p1, p2, p3, p4, p5 = [await clients(f"test{i}") for i in range(1, 6)]

    created = await p1.call("room:create")
    code = created["code"]
    assert created["ok"] and len(code) == 4 and not set(code) & {"I", "O"}
    assert (await p1.wait_for(lambda s: s["code"] == code))["players"][0]["isHost"]

    for p in (p2, p3, p4):
        assert await p.call("room:join", {"code": code.lower()}) == {"ok": True}

    final = [await p.wait_for(lambda s: len(s["players"]) == 4) for p in (p1, p2, p3, p4)]
    for p, state in zip((p1, p2, p3, p4), final):
        assert state["me"] == {"userId": p.user_id}  # each player gets their own view
        assert [pl["seat"] for pl in state["players"]] == [0, 1, 2, 3]
        assert [pl["userId"] for pl in state["players"]] == [f"u_test{i}" for i in range(1, 5)]

    assert (await p5.call("room:join", {"code": code}))["error"]["code"] == "ROOM_FULL"
    assert (await p5.call("room:join", {"code": "ZZZZ"}))["error"]["code"] == "ROOM_NOT_FOUND"
    assert (await p2.call("game:start"))["error"]["code"] == "NOT_HOST"

    assert await p1.call("game:start") == {"ok": True}
    for p in (p1, p2, p3, p4):
        state = await p.wait_for(lambda s: s["phase"] == "prompt")
        assert isinstance(state["phaseEndsAt"], int)
    assert (await p5.call("room:join", {"code": code}))["error"]["code"] == "IN_PROGRESS"


async def test_start_needs_four(server, clients):
    p1, p2, p3 = [await clients(f"test{i}") for i in range(1, 4)]
    code = (await p1.call("room:create"))["code"]
    for p in (p2, p3):
        await p.call("room:join", {"code": code})
    assert (await p1.call("game:start"))["error"]["code"] == "NOT_ENOUGH_PLAYERS"


async def test_host_leaving_passes_host(server, clients):
    p1, p2, p3 = [await clients(f"test{i}") for i in range(1, 4)]
    code = (await p1.call("room:create"))["code"]
    for p in (p2, p3):
        await p.call("room:join", {"code": code})
    assert await p1.call("room:leave") == {"ok": True}
    for p in (p2, p3):
        state = await p.wait_for(lambda s: len(s["players"]) == 2)
        hosts = [pl["username"] for pl in state["players"] if pl["isHost"]]
        assert hosts == ["test2"]


async def test_disconnect_flags_player_and_rejoin_restores(server, clients):
    url, _ = server
    p1, p2 = await clients("test1"), await clients("test2")
    code = (await p1.call("room:create"))["code"]
    await p2.call("room:join", {"code": code})
    await p2.sio.disconnect()
    await p1.wait_for(lambda s: not s["players"][1]["connected"])

    back = await clients("test2")  # reconnects with a new socket, within the grace
    await p1.wait_for(lambda s: s["players"][1]["connected"])
    # The server re-sends state on reconnect, without waiting for room:join (spec 5).
    state = await back.wait_for(lambda s: s["code"] == code)
    assert state["players"][1]["userId"] == "u_test2" and state["me"] == {"userId": "u_test2"}
    assert await back.call("room:join", {"code": code}) == {"ok": True}  # still idempotent


async def test_lobby_disconnect_past_the_grace_frees_the_seat(server, clients):
    p1, p2 = await clients("test1"), await clients("test2")
    code = (await p1.call("room:create"))["code"]
    await p2.call("room:join", {"code": code})
    await p2.wait_for(lambda s: len(s["players"]) == 2)
    await p1.sio.disconnect()  # the host drops and does not come back
    state = await p2.wait_for(lambda s: len(s["players"]) == 1)
    assert state["players"][0]["userId"] == "u_test2" and state["players"][0]["isHost"]


async def test_start_needs_everyone_connected(server, clients):
    players = [await clients(f"test{i}") for i in range(1, 5)]
    code = (await players[0].call("room:create"))["code"]
    for p in players[1:]:
        await p.call("room:join", {"code": code})
    await players[3].sio.disconnect()
    await players[0].wait_for(lambda s: not s["players"][3]["connected"])
    assert (await players[0].call("game:start"))["error"]["code"] == "NOT_ENOUGH_PLAYERS"


async def test_empty_room_is_deleted(server, clients):
    _, game = server
    p1 = await clients("test1")
    code = (await p1.call("room:create"))["code"]
    await p1.call("room:leave")
    assert code in game.rooms.rooms
    await asyncio.sleep(0.6)  # TTL is 0.3 s in this fixture
    assert code not in game.rooms.rooms


async def test_bad_payloads_get_invalid_payload(server, clients):
    p1 = await clients("test1")
    res = await p1.call("room:join", {"code": 1234})
    assert res["ok"] is False and res["error"]["code"] == "INVALID_PAYLOAD"
    res = await p1.call("room:join", "KXRT")
    assert res["error"]["code"] == "INVALID_PAYLOAD"
    res = await p1.call("room:join", {"code": "x" * 40})  # malformed but a string: not found
    assert res["error"]["code"] == "ROOM_NOT_FOUND"
