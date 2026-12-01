"""Drawing storage.

Dev stand-in for S3 (spec section 6 "Drawing upload path"): `drawing:submit` images are decoded,
checked and kept in memory, and served at GET /images/{matchId}/{creatureId}.{ext}. Clients get an
absolute URL, so `room:state` stays small (12 inlined 400 KB data URLs would not). The S3 issue
swaps this class for one that uploads to the bucket and hands out presigned URLs.
"""

from __future__ import annotations

import base64
import binascii
import re
import struct
import zlib
from typing import Optional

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


class ImageStore:
    def __init__(self) -> None:
        self._images: dict[str, tuple[bytes, str]] = {}  # key -> (bytes, content type)

    @staticmethod
    def key(match_id: str, creature_id: str, ext: str) -> str:
        return f"{match_id}/{creature_id}.{ext}"

    def put(self, key: str, data: bytes, ext: str) -> None:
        self._images[key] = (data, CONTENT_TYPES[ext])

    def get(self, key: str) -> Optional[tuple[bytes, str]]:
        return self._images.get(key)

    def drop_match(self, match_id: str) -> None:
        prefix = f"{match_id}/"
        for key in [k for k in self._images if k.startswith(prefix)]:
            del self._images[key]

    def __len__(self) -> int:
        return len(self._images)
