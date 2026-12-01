"""Saves finished matches to DynamoDB (spec section 7, issue "save the match at Results").

At Results the game server writes one item per creature to the creatures table (the gallery
reads them: partition key ownerId, sort key sk = "{createdAt}#{creatureId}") and one item to the
matches table, in a single BatchWriteItem (13 items <= 25), retrying unprocessed items once.
The write runs in a worker thread in the background; a failure is logged and never reaches
players: Results shows either way.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Optional

from .game.room import Room

log = logging.getLogger("sketchmon")
BATCH_LIMIT = 25


def iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


def build_match_items(room: Room, ended_at_ms: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """(creature items, match item) as plain dicts, from a room in the results phase."""
    results = room.results or {"winnerIds": [], "endedBy": "forfeit"}
    winners = set(results["winnerIds"])
    names = {p.user_id: p.username for p in room.players.values()}
    creatures = []
    for c in room.creatures:
        created = iso(c.created_at or ended_at_ms)
        creatures.append(
            {
                "ownerId": c.owner_id,
                "sk": f"{created}#{c.id}",
                "creatureId": c.id,
                "name": c.name,
                "type": c.type,
                "maxHp": c.max_hp,
                "str": c.str,
                "spd": c.spd,
                "prompt": c.prompt,
                "promptAuthor": names.get(c.prompt_author_id, ""),  # a username, like GalleryCreature
                "imageKey": c.image_key,
                "matchId": room.match_id,
                "ownerWon": c.owner_id in winners,
                "createdAt": created,
            }
        )
    match = {
        "matchId": room.match_id,
        "players": [{"userId": p.user_id, "username": p.username} for p in room.seated()],
        "winnerIds": list(results["winnerIds"]),
        "endedBy": results["endedBy"],
        "startedAt": iso(room.started_at or ended_at_ms),
        "endedAt": iso(ended_at_ms),
    }
    return creatures, match


class DynamoMatchStore:
    def __init__(self, client: Any, creatures_table: str, matches_table: str) -> None:
        self.client = client
        self.creatures_table = creatures_table
        self.matches_table = matches_table
        self._background: set[asyncio.Task] = set()
        from boto3.dynamodb.types import TypeSerializer  # boto3 is only needed with AWS on

        self._serializer = TypeSerializer()

    def _put(self, table: str, item: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        return table, {"PutRequest": {"Item": {k: self._serializer.serialize(v) for k, v in item.items()}}}

    def write(self, creatures: list[dict[str, Any]], match: dict[str, Any]) -> None:
        """Blocking BatchWriteItem (run it off the event loop); retries unprocessed items once."""
        requests = [self._put(self.creatures_table, c) for c in creatures]
        requests.append(self._put(self.matches_table, match))
        for start in range(0, len(requests), BATCH_LIMIT):
            batch: dict[str, list[dict[str, Any]]] = {}
            for table, request in requests[start : start + BATCH_LIMIT]:
                batch.setdefault(table, []).append(request)
            unprocessed = self.client.batch_write_item(RequestItems=batch).get("UnprocessedItems") or {}
            if unprocessed:
                unprocessed = self.client.batch_write_item(RequestItems=unprocessed).get("UnprocessedItems") or {}
            if unprocessed:
                left = sum(len(v) for v in unprocessed.values())
                raise RuntimeError(f"{left} items still unprocessed after one retry")

    def save_room(self, room: Room, ended_at_ms: int) -> Optional[asyncio.Task]:
        """MatchFlow.on_match_end: snapshot the items now, write them in the background."""
        creatures, match = build_match_items(room, ended_at_ms)

        def run() -> None:
            try:
                self.write(creatures, match)
                log.info("saved match %s (%d creatures)", match["matchId"], len(creatures))
            except Exception:  # noqa: BLE001 - never break Results
                log.exception("saving match %s failed", match["matchId"])

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            run()
            return None
        task = loop.create_task(asyncio.to_thread(run))
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        return task
