"""Reads and validates environment variables (spec section 10).

A `.env` file in the repo root is read too, if present, so local setup works the same on Windows,
macOS and Linux. Real environment variables win over the file.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional

from .game import rules

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 5000
MIN_SECRET_LENGTH = 32
MIN_ADMIN_TOKEN_LENGTH = 32


class ConfigError(Exception):
    """Raised when a required setting is missing or invalid."""


@dataclass(frozen=True)
class Config:
    host: str
    port: int
    jwt_secret: str
    allow_dev_login: bool
    room_empty_ttl_s: float
    # Base URL clients load drawings from (GET /images/...). Empty = taken from each socket's
    # handshake (scheme + Host), which works locally and behind Render's proxy.
    public_url: str = ""
    # AWS (issue "Shared env and JWT contract"). Empty = that part runs without AWS:
    # no S3_BUCKET -> drawings in memory; no DDB_* tables -> finished matches aren't saved.
    aws_region: str = "us-west-2"
    aws_access_key_id: str = field(default="", repr=False)
    aws_secret_access_key: str = field(default="", repr=False)
    # Temporary credentials (key ids starting ASIA, e.g. AWS Academy / SSO) also need this.
    aws_session_token: str = field(default="", repr=False)
    s3_bucket: str = ""
    creatures_table: str = ""
    matches_table: str = ""
    image_url_ttl_s: int = 3600
    # Bearer token for /admin/aws-credentials (swap the AWS keys without a redeploy).
    # Empty = the admin routes don't exist.
    admin_token: str = field(default="", repr=False)

    @property
    def aws_enabled(self) -> bool:
        return bool(self.s3_bucket or (self.creatures_table and self.matches_table))


def _truthy(value: Optional[str]) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def _read_text_any(path: Path) -> str:
    """Windows editors and PowerShell often write a BOM (UTF-8) or UTF-16; a UTF-8 BOM would
    otherwise end up glued to the first key ("\ufeffJWT_SECRET")."""
    data = path.read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    return data.decode("utf-8-sig")


def read_dotenv(path: Path) -> dict[str, str]:
    """Minimal KEY=VALUE parser: comments, blank lines and surrounding quotes are handled."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in _read_text_any(path).splitlines():
        line = raw.strip()
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def _warn_overrides(from_file: Mapping[str, str], shell: Mapping[str, str]) -> None:
    """A shell variable silently beating .env (e.g. a leftover AWS_REGION) is hard to spot."""
    keys = [k for k, v in from_file.items() if v and k in shell and shell[k] != v]
    if not keys:
        return
    shown = [
        f"AWS_REGION (shell: {shell[k]}, .env: {from_file[k]})" if k == "AWS_REGION" else k for k in keys
    ]
    print(
        "warning: these variables are set in your shell and override .env: " + ", ".join(shown)
        + ".\n         PowerShell: Remove-Item Env:NAME  (macOS/Linux: unset NAME) to use the .env values.",
        file=sys.stderr,
    )


def _int_setting(values: Mapping[str, str], name: str, default: int) -> int:
    raw = values.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a whole number, got {raw!r}.") from exc
    if value <= 0:
        raise ConfigError(f"{name} must be positive, got {value}.")
    return value


def load_config(
    env: Optional[Mapping[str, str]] = None,
    cli_host: Optional[str] = None,
    cli_port: Optional[int] = None,
    dotenv_path: Optional[Path] = None,
) -> Config:
    """Builds the Config. PORT from the environment wins over --port (Render sets PORT)."""
    path = dotenv_path or ROOT / ".env"
    if env is None:
        # Real environment variables win over the file, but an empty one (e.g. after
        # `$env:JWT_SECRET=""` in PowerShell) must not hide the value in .env.
        from_file = read_dotenv(path)
        shell = {k: v for k, v in os.environ.items() if v.strip()}
        merged = {**from_file, **shell}
        _warn_overrides(from_file, shell)
    else:
        merged = dict(env)

    secret = merged.get("JWT_SECRET", "").strip()
    if not secret:
        where = (
            f"{path} exists but has no JWT_SECRET value"
            if path.is_file()
            else f"no .env file at {path}"
        )
        raise ConfigError(
            f"JWT_SECRET is not set ({where}). Copy .env.example to .env in the repo root "
            "and fill in JWT_SECRET, or set it in the environment "
            "(it must match the secret of whatever issues the tokens)."
        )
    if len(secret) < MIN_SECRET_LENGTH:
        print(
            f"warning: JWT_SECRET is shorter than {MIN_SECRET_LENGTH} characters; "
            "use 64 random characters in production.",
            file=sys.stderr,
        )

    env_port = merged.get("PORT", "").strip()
    if env_port:
        try:
            port = int(env_port)
        except ValueError as exc:
            raise ConfigError(f"PORT must be a number, got {env_port!r}.") from exc
        # On a host like Render the server must listen on every interface.
        host = cli_host or "0.0.0.0"
    else:
        port = cli_port if cli_port is not None else DEFAULT_PORT
        host = cli_host or DEFAULT_HOST
    if not 0 < port < 65536:
        raise ConfigError(f"PORT must be between 1 and 65535, got {port}.")

    ttl_raw = merged.get("ROOM_EMPTY_TTL_S", "").strip()
    try:
        ttl = float(ttl_raw) if ttl_raw else rules.TIMERS_MS["emptyRoomCleanup"] / 1000
    except ValueError as exc:
        raise ConfigError(f"ROOM_EMPTY_TTL_S must be a number, got {ttl_raw!r}.") from exc

    allow_dev_login = _truthy(merged.get("ALLOW_DEV_LOGIN"))
    if allow_dev_login and env_port:
        # PORT is set by hosts like Render, so this is most likely a deployed server.
        print(
            "warning: ALLOW_DEV_LOGIN is on and PORT is set. /dev/token gives a valid token to "
            "anyone; turn it off on any public server.",
            file=sys.stderr,
        )

    admin_token = merged.get("ADMIN_TOKEN", "").strip()
    if admin_token and len(admin_token) < MIN_ADMIN_TOKEN_LENGTH:
        raise ConfigError(
            f"ADMIN_TOKEN must be at least {MIN_ADMIN_TOKEN_LENGTH} characters (it guards the AWS keys). "
            'Generate one with:  python -c "import secrets; print(secrets.token_urlsafe(48))"'
        )

    return Config(
        host=host,
        port=port,
        jwt_secret=secret,
        allow_dev_login=allow_dev_login,
        room_empty_ttl_s=ttl,
        public_url=merged.get("PUBLIC_URL", "").strip().rstrip("/"),
        aws_region=merged.get("AWS_REGION", "").strip() or "us-west-2",
        aws_access_key_id=merged.get("AWS_ACCESS_KEY_ID", "").strip(),
        aws_secret_access_key=merged.get("AWS_SECRET_ACCESS_KEY", "").strip(),
        aws_session_token=merged.get("AWS_SESSION_TOKEN", "").strip(),
        s3_bucket=merged.get("S3_BUCKET", "").strip(),
        creatures_table=merged.get("DDB_CREATURES_TABLE", "").strip(),
        matches_table=merged.get("DDB_MATCHES_TABLE", "").strip(),
        image_url_ttl_s=_int_setting(merged, "IMAGE_URL_TTL_S", 3600),
        admin_token=admin_token,
    )
