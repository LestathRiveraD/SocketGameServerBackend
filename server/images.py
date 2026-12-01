"""Drawing storage (spec section 6 "Drawing upload path").

`drawing:submit` images are decoded and checked here, then stored by one of two stores with the
same interface:
- `ImageStore`: in memory, served at GET /images/{matchId}/{creatureId}.{ext} (offline dev, CI).
- `S3ImageStore` (server/aws.py builds it when S3_BUCKET is set): uploads to the private bucket
  and hands out presigned GET URLs.
Clients always get an absolute URL, so `room:state` stays small.
"""

from __future__ import annotations

import base64
import binascii
import re
import struct
import zlib
import asyncio
import logging
from typing import Any, Optional

from .acks import GameError
from .game import rules

_DATA_URL = re.compile(r"^data:image/(webp|png);base64,([A-Za-z0-9+/=\s]+)$")
CONTENT_TYPES = {"webp": "image/webp", "png": "image/png"}


def decode_drawing(data_url: str) -> tuple[bytes, str]:
    """Returns (bytes, ext) for a WebP or PNG data URL of at most LIMITS.imageMaxBytes."""
    max_bytes = rules.LIMITS["imageMaxBytes"]
    # Cheap size check before decoding: base64 is 4 chars per 3 bytes.
    if len(data_url) > (max_bytes * 4) // 3 + 64:
        raise GameError("IMAGE_TOO_LARGE", f"Drawings must be at most {max_bytes // 1024} KB.")
    match = _DATA_URL.match(data_url)
    if match is None:
        raise GameError("INVALID_PAYLOAD", "The drawing must be a WebP or PNG data URL.")
    ext = match.group(1)
    try:
        raw = base64.b64decode("".join(match.group(2).split()), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise GameError("INVALID_PAYLOAD", "The drawing is not valid base64.") from exc
    if len(raw) > max_bytes:
        raise GameError("IMAGE_TOO_LARGE", f"Drawings must be at most {max_bytes // 1024} KB.")
    is_png = raw.startswith(b"\x89PNG\r\n\x1a\n")
    is_webp = raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
    if not (is_png if ext == "png" else is_webp):
        raise GameError("INVALID_PAYLOAD", "The drawing's bytes don't match its image type.")
    return raw, ext


def _blank_png(size: int = 16) -> bytes:
    """A small all-white PNG, used when a draw round times out with no drawing."""

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    rows = b"".join(b"\x00" + b"\xff\xff\xff" * size for _ in range(size))
    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


BLANK_PNG = _blank_png()


log = logging.getLogger("sketchmon")


class UploadError(Exception):
    """The drawing could not be stored."""


class ImageStore:
    """In-memory store. `put` is synchronous; `upload` is the awaitable used by drawing:submit."""

    def __init__(self) -> None:
        self._images: dict[str, tuple[bytes, str]] = {}  # key -> (bytes, content type)

    @staticmethod
    def key(match_id: str, creature_id: str, ext: str) -> str:
        return f"{match_id}/{creature_id}.{ext}"

    def put(self, key: str, data: bytes, ext: str) -> None:
        self._images[key] = (data, CONTENT_TYPES[ext])

    async def upload(self, key: str, data: bytes, ext: str) -> None:
        self.put(key, data, ext)

    def url(self, key: str, base_url: str) -> str:
        return f"{base_url}/images/{key}"

    def get(self, key: str) -> Optional[tuple[bytes, str]]:
        return self._images.get(key)

    def drop_match(self, match_id: str) -> None:
        prefix = f"{match_id}/"
        for key in [k for k in self._images if k.startswith(prefix)]:
            del self._images[key]

    def __len__(self) -> int:
        return len(self._images)


class S3ImageStore:
    """Drawings in the private S3 bucket: drawings/{matchId}/{creatureId}.{ext}, presigned GETs.

    `upload` (drawing:submit) runs the PutObject in a worker thread so one slow upload never
    stalls the other rooms. `put` (timeout auto-submits, called from a timer) uploads in the
    background. Objects are kept after the match: the gallery shows them.
    """

    def __init__(self, client: Any, bucket: str, url_ttl_s: int = 3600) -> None:
        self.client = client
        self.bucket = bucket
        self.url_ttl_s = url_ttl_s
        self._background: set[asyncio.Task] = set()

    @staticmethod
    def key(match_id: str, creature_id: str, ext: str) -> str:
        return f"drawings/{match_id}/{creature_id}.{ext}"

    def _put_object(self, key: str, data: bytes, ext: str) -> None:
        self.client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=CONTENT_TYPES[ext])

    async def upload(self, key: str, data: bytes, ext: str) -> None:
        try:
            await asyncio.to_thread(self._put_object, key, data, ext)
        except Exception as exc:  # noqa: BLE001 - any AWS/network failure
            log.exception("S3 upload of %s failed", key)
            raise UploadError(str(exc)) from exc

    def put(self, key: str, data: bytes, ext: str) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # no event loop (scripts, tests): upload now
            self._put_logged(key, data, ext)
            return
        task = loop.create_task(asyncio.to_thread(self._put_logged, key, data, ext))
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    def _put_logged(self, key: str, data: bytes, ext: str) -> None:
        try:
            self._put_object(key, data, ext)
        except Exception:  # noqa: BLE001
            log.exception("S3 upload of %s failed", key)

    def url(self, key: str, base_url: str) -> str:  # noqa: ARG002 - same interface as ImageStore
        return self.client.generate_presigned_url(
            "get_object", Params={"Bucket": self.bucket, "Key": key}, ExpiresIn=self.url_ttl_s
        )

    def get(self, key: str) -> None:  # not served over HTTP: clients load from S3
        return None

    def drop_match(self, match_id: str) -> None:
        return None

    def __len__(self) -> int:
        return 0
