# Sketchmon game server

Python Socket.IO server for Sketchmon (spec: `docs/SPEC.md` in the sketchmon repo, sections 2, 5 and 6).
It runs live matches in memory; accounts and the gallery live behind the REST API (Role D).

- Transport: `python-socketio` (ASGI) served by `uvicorn`. Clients use `socket.io-client` 4.x.
- Auth: every socket connects with `io(SOCKET_URL, { auth: { token } })`; the JWT (HS256, `JWT_SECRET`, payload `{ sub, username }`) is checked on connect. Bad tokens are refused with `UNAUTHORIZED`.
- Contract: event names and payloads follow `packages/shared/src/events.ts`; every ack is `{ ok: true, ... }` or `{ ok: false, error: { code, message } }`. Game constants come from `contract/rules.json`, generated from `packages/shared/src/rules.ts`.

## Layout

```
server/
  __main__.py        python -m server [--host H] [--port P]
  config.py          env vars (+ optional .env), PORT wins over --port
  app.py             Socket.IO server + event handlers
  http_app.py        GET /health, POST /dev/token (dev only), CORS
  auth.py            JWT verify / mint
  sessions.py        socket <-> user map (one live socket per user)
  acks.py            ok() / fail(), ErrorCode, @handler(Model) validation
  game/
    rules.py         constants loaded from contract/rules.json
    room.py          Room, Player, Creature
    room_manager.py  create / join / leave / start, empty-room cleanup
    view.py          build_room_state(room, user_id) -> RoomState JSON
contract/rules.json  generated, do not edit (see below)
scripts/mint_token.py
tests/
legacy/              the old TCP chat server, kept for reference only (not run, not tested)
db/                  Node DynamoDB connection check (Role D)
```

## Run it locally

Python 3.11+.

```powershell
python -m venv .venv
.venv\Scripts\activate            # macOS/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
copy .env.example .env            # macOS/Linux: cp .env.example .env
# put a JWT_SECRET in .env:  python -c "import secrets; print(secrets.token_urlsafe(48))"
# and ALLOW_DEV_LOGIN=1 if the web app should log in through /dev/token
python -m server                  # http://127.0.0.1:5000/health
pytest
```

`ALLOW_DEV_LOGIN` is off by default. With `ALLOW_DEV_LOGIN=1` the server also serves `POST /dev/token {"username": "test1"}`, which returns `{ token, user }` (the same shape as the REST API's login). The web app's login uses it until `/api/auth/*` exists. **Never enable it in production** (the server prints a warning if it is on while `PORT` is set). For curl/tests: `python scripts/mint_token.py test1`.

## Socket events (so far)

| Event | Payload | Ack / errors |
| --- | --- | --- |
| `room:create` | `{}` | `{ ok, code }`; creator is host in seat 0; leaves any current room |
| `room:join` | `{ code }` | `ROOM_NOT_FOUND` (unknown or malformed code), `ROOM_FULL`, `IN_PROGRESS`; code is trimmed + uppercased; re-joining your own room just re-sends state |
| `room:leave` | `{}` | always `ok`; host passes to the lowest occupied seat |
| `game:start` | `{}` | `WRONG_PHASE`, `NOT_HOST`, `NOT_ENOUGH_PLAYERS` (needs exactly 4, all connected); moves to `prompt` (timers come later) |
| `ping` | `{ n }` | dev only: `{ ok, pong }` |
| `room:state` (S→C) | `RoomState` | sent to each player, personalised, after every change and **before** the ack |

A socket that connects with the same user replaces the old one. On reconnect the server puts the socket back in the user's room and re-sends `room:state` right away.

A disconnected player is shown with `connected: false`:

- **Lobby:** after 15 s (`reconnectGrace`) without reconnecting they are removed as if they had sent `room:leave`, and the host passes to the lowest occupied seat.
- **Mid-match:** they keep their seat (the forfeit rules are a later issue).
- A room where nobody is connected is deleted after 5 minutes (`emptyRoomCleanup`, or `ROOM_EMPTY_TTL_S`); a join or reconnect cancels that.

## Keeping rules in sync

`contract/rules.json` is generated in the sketchmon repo:

```bash
npm run export:rules -w @sketchmon/shared      # writes packages/shared/contract/rules.json
```

Copy that file here whenever `rules.ts` changes. `tests/test_rooms.py` checks the constants the server relies on.

## CI

`.github/workflows/tests.yml` runs `pytest` on Python 3.12 for every PR and push to `master`.

## Deploy (Render)

Start command `python -m server`, health check path `/health`, env vars `JWT_SECRET` (same as the REST API) and nothing else; Render sets `PORT` and the server then binds `0.0.0.0`.
