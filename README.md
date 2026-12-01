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

## Socket events

Every C→S event acks `{ ok: true, ... }` or `{ ok: false, error: { code, message } }`; `room:state` goes to each player, personalised, after every change and **before** the ack.

| Event | Payload | Ack / errors |
| --- | --- | --- |
| `room:create` | `{}` | `{ ok, code }`; creator is host in seat 0; leaves any current room |
| `room:join` | `{ code }` | `ROOM_NOT_FOUND`, `ROOM_FULL`, `IN_PROGRESS`; re-joining your own room just re-sends state (reconnect path) |
| `room:leave` | `{}` | always `ok`; lobby/results: frees the seat; mid-match: forfeit |
| `game:start` | `{}` | `WRONG_PHASE`, `NOT_HOST`, `NOT_ENOUGH_PLAYERS` (4 seated and connected) → prompt (3:00) |
| `prompt:submit` | `{ text }` | 1–80 chars; `ALREADY_SUBMITTED`; all in → draw round 1, timeout → fallback prompts |
| `creature:roll` | `{ round }` | `{ ok, hp, str, spd }`; same stats if rolled again; wrong round → `WRONG_PHASE` |
| `drawing:submit` | `{ round, name, type, image }` | `NOT_ROLLED`, `ALREADY_SUBMITTED`, `IMAGE_TOO_LARGE` (> 400 KB), `INVALID_PAYLOAD` |
| `battle:action` | `{ turn, action }` | stale turn / spectator → `WRONG_PHASE`; `ALREADY_SUBMITTED`; bad target/switch → `INVALID_PAYLOAD` |
| `game:playAgain` | `{}` | host, results only; 4 connected players → prompt, otherwise → lobby |
| `room:state` (S→C) | `RoomState` | personalised (assignment, visibility) |
| `battle:turn` (S→C) | `{ turn, events }` | sent to the room right before the `room:state` of that turn |

Rules live in `server/game/flow.py` (state machine, timers) and `server/game/battle.py` (pure turn resolver, a port of `packages/shared/src/battle.ts`). The next battle turn's 30 s starts after the client's playback of the last turn (800 ms per event + 400 ms).

Disconnects: 15 s to reconnect. After that the player is treated as having left: their seat is freed in the lobby/results; mid-match they forfeit (listed as eliminated, prompt still drawn, unsubmitted drawings skipped, out of the battle; last player in wins).

Drawings are kept **in memory** and served at `GET /images/{matchId}/{creatureId}.{webp|png}` until the S3 issue lands. `imageUrl` is absolute: `PUBLIC_URL` if set, else the URL the drawer's socket connected to.

## Dev test: a full 4-player match

1. Server: `.env` with a `JWT_SECRET` and `ALLOW_DEV_LOGIN=1`, then `python -m server` (port 5000).
2. Web (sketchmon repo): `apps/web/.env.local` with `VITE_USE_MOCK=false` and `VITE_SOCKET_URL=http://localhost:5000`, then `npm run dev:web`.
3. Open 4 tabs (tokens are per tab), log in as `test1`–`test4`, create a room in one and join from the others, start.
4. Testing from other devices on your network: use your machine's LAN IP in `VITE_SOCKET_URL` (and `PUBLIC_URL` if images don't load).

Matches are not saved yet (no DynamoDB/S3); the gallery stays empty.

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
