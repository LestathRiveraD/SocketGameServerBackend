# Sketchmon backend

Two services in one repo (spec: `docs/SPEC.md` in the sketchmon repo; decisions of Dec 1 in the Claude project's `aws-rest-decisions.md`):

- **Game server** (`server/`, Python): Socket.IO, runs live matches in memory, stores drawings in S3 and saves finished matches to DynamoDB.
- **REST API** (`db/`, Node/Express): accounts (`/api/auth/*`, `/api/me`) and the creature gallery (`/api/gallery`).

Both read the same `.env` (repo root) and sign/verify the same JWTs.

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
  images.py          drawing checks; in-memory store (dev) and S3ImageStore
  match_store.py     finished match -> DynamoDB (BatchWriteItem)
  aws.py             builds the AWS stores from the config (only when configured)
  game/
    rules.py         constants loaded from contract/rules.json
    room.py          Room, Player, Creature
    room_manager.py  create / join / leave / start, disconnects, empty-room cleanup
    flow.py          match state machine: prompt, draw, battle, results, forfeits
    battle.py        pure turn resolver (port of packages/shared/src/battle.ts)
    view.py          build_room_state(room, user_id) -> RoomState JSON
contract/rules.json  generated, do not edit (see below)
scripts/mint_token.py
tests/
db/                  REST API (Node 22.9+, Express 5)
  index.js           wiring (AWS clients)
  src/               config, app, routes, repositories, storage
  scripts/           db:create-tables, db:check
  test/              node --test
render.yaml          Render Blueprint for both services
legacy/              the old TCP chat server, kept for reference only (not run, not tested)
```

## Configuration

One `.env` at the repo root (copy `.env.example`); on Render the `sketchmon-shared` env group in `render.yaml`.

| Variable | Game server | REST API | Value |
| --- | --- | --- | --- |
| `JWT_SECRET` | ✅ | ✅ | same 64 random chars on both |
| `AWS_REGION` | ✅ | ✅ | `us-west-2` |
| `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` / `AWS_SESSION_TOKEN` | ✅ | ✅ | Learner Lab credentials (*AWS Details*); expire after each lab session |
| `DDB_USERS_TABLE` | — | ✅ | `sketchmon-users` |
| `DDB_CREATURES_TABLE` | ✅ | ✅ | `sketchmon-creatures` |
| `DDB_MATCHES_TABLE` | ✅ | ✅ | `sketchmon-matches` |
| `S3_BUCKET` | ✅ | ✅ | `sketchmon-drawings-heterogeneas` |
| `PORT` | 5000 | 3000 | Render sets it; leave it out of the shared `.env` |
| `ALLOW_DEV_LOGIN` | ✅ | — | `0` on Render |
| `PUBLIC_URL` | optional | — | only for the in-memory image store |
| `IMAGE_URL_TTL_S` | optional | optional | presigned URL lifetime, default 3600 |
| `ADMIN_TOKEN` | optional | optional | 32+ random chars; turns on `/admin/aws-credentials` (swap the AWS keys without a redeploy) |
| `ADMIN_URLS` | — | — | only for `npm run aws:keys` on your machine: the two service URLs, comma-separated |

Without `S3_BUCKET` the game server keeps drawings in memory, and without the `DDB_*` tables it doesn't save matches: CI and offline dev need no AWS. JWTs are HS256 `{ sub: userId, username }`, 7 days.

## AWS setup (once)

The team uses an **AWS Academy Learner Lab** account, region **us-west-2** (the lab only allows us-east-1 and us-west-2).

- Credentials: Learner Lab → *Start Lab* → *AWS Details* → *AWS CLI: Show*. They expire when the lab session ends (about 4 h). After each *Start Lab*, run `npm run aws:keys` in `db/` (see [New lab keys without a redeploy](#new-lab-keys-without-a-redeploy)): it writes them into `.env` and hands them to the running Render services.
- The lab blocks creating IAM users, so there is no `sketchmon-server` user: both services use the lab credentials.
- Tables and the bucket stay between lab sessions.

```bash
cd db && npm install
npm run db:create-tables   # creates sketchmon-users, sketchmon-creatures, sketchmon-matches if missing
npm run s3:cors            # GET/HEAD CORS on the bucket (battle sprite cut-outs, web Share)
npm run db:check           # can we reach the tables and the bucket?
```

The bucket itself (`sketchmon-drawings-heterogeneas`, us-west-2, Block Public Access on) is created once in the S3 console. Every script prints which credentials and region it uses, and a `hint:` line when AWS refuses.

## New lab keys without a redeploy

Changing the AWS keys in Render's env group redeploys both services. Instead, both services accept new keys at runtime on `POST /admin/aws-credentials` (Bearer `ADMIN_TOKEN`), check them against AWS first (the game server with STS `GetCallerIdentity`, the REST API with a `GetItem` on the users table), and only then swap their S3/DynamoDB clients. Keys AWS rejects change nothing.

Once: put the same `ADMIN_TOKEN` in the Render env group and in your `.env` (`python -c "import secrets; print(secrets.token_urlsafe(48))"`), plus `ADMIN_URLS=https://sketchmon-game.onrender.com,https://sketchmon-api.onrender.com` in your `.env` (use the real URLs).

After each *Start Lab*:

```bash
cd db
npm run aws:keys                  # paste the "AWS CLI: Show" block (or: -- --clipboard)
npm run aws:keys -- --status      # which keys each service uses now
npm run aws:keys -- --watch       # during a demo: keeps the free tier awake, resends after a restart
```

It updates the three `AWS_*` lines in `.env` (encoding and line endings kept), wakes each service, sends the keys, and prints one `OK`/`FAIL` line per service with the reason. The keys live in memory only: a deploy or a restart (also the free tier waking up) goes back to the env group's values. `--status` shows that (`from its Render env vars`), and `--watch` fixes it by itself. When you redeploy anyway, also paste the current keys into the env group.

## REST API (db/)

| Method + path | Auth | Returns |
| --- | --- | --- |
| `GET /health` | no | `{ ok: true }` |
| `POST /api/auth/register { username, password }` | no | 201 `{ token, user: { userId, username } }`; 400; 409 taken |
| `POST /api/auth/login { username, password }` | no | `{ token, user }`; 401 |
| `GET /api/me` | Bearer | `{ userId, username }` |
| `GET /api/gallery?type=rock\|paper\|scissors` | Bearer | `{ creatures: GalleryCreature[] }`, newest first, presigned `imageUrl` |
| `GET /api/gallery/stats` | Bearer | `{ matches, wins, creatures }` |
| `GET` / `POST /admin/aws-credentials` | Bearer `ADMIN_TOKEN` | keys in use (masked) / swap them (only when `ADMIN_TOKEN` is set; same route on the game server) |

Errors are `{ error: "<message>" }`. Run it: `cd db && npm install && npm start` (port 3000), tests: `npm test`. Node 20+; the service and its scripts load `../.env` and `db/.env` themselves, and AWS failures print a `hint:` line saying what to fix (missing/expired/invalid keys, denied region, unreachable AWS).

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

1. `.env` at the repo root filled in (see Configuration; AWS keys included).
2. Game server: `python -m server` (port 5000). REST API: `cd db && npm start` (port 3000).
3. Web (sketchmon repo): `npm run dev:web` (defaults: REST on :3000, sockets on :5000).
4. Open 4 tabs (tokens are per tab), register `test1`–`test4`, create a room in one and join from the others, start.
5. After Results, each player's Gallery shows their 3 new creatures, loaded from S3.
6. Other devices on your network: start the game server with `--host 0.0.0.0` and use your machine's LAN IP in the web app's `VITE_SERVER_URL` / `VITE_SOCKET_URL`.

Shared AWS resources: test matches show up in the demo gallery, so test with throwaway accounts.

## Keeping rules in sync

`contract/rules.json` is generated in the sketchmon repo:

```bash
npm run export:rules -w @sketchmon/shared      # writes packages/shared/contract/rules.json
```

Copy that file here whenever `rules.ts` changes. `tests/test_rooms.py` checks the constants the server relies on.

## CI

`.github/workflows/tests.yml` runs `pytest` (Python 3.12) and the REST API's `npm test` (Node 22) for every PR and push to `master`. Neither touches AWS (Stubber / in-memory fakes).

## Deploy (Render)

`render.yaml` describes both services (`sketchmon-game`, `sketchmon-api`) and the shared env group: Render dashboard → New → Blueprint → this repo, then fill in `JWT_SECRET` (a fresh one), `ADMIN_TOKEN` (another fresh one) and the AWS keys. Render sets `PORT`; the game server then binds `0.0.0.0`. `ALLOW_DEV_LOGIN` stays `0`. The free tier sleeps when idle: open both `/health` URLs a few minutes before a demo.
