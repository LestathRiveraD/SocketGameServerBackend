"""Swap the AWS keys of a running server, without a redeploy (POST /admin/aws-credentials).

AWS Academy Learner Lab keys expire with each lab session (~4 h). Changing them in the Render
env group redeploys every linked service, so the rotation script (db/scripts/rotate-aws-keys.js)
sends the fresh keys straight to the running servers instead:

1. `parse_credentials` checks the shape of the request body.
2. `AwsRuntime.check` builds new clients with those keys (in a worker thread) and proves they work
   with STS GetCallerIdentity, which any valid key can call without extra permissions.
3. `AwsRuntime.swap` puts the new clients into the S3 image store and the DynamoDB match store.
   If step 2 fails nothing changes, so a bad paste never breaks a working server.

The keys live in memory only. A restart (a deploy, or Render's free tier waking up after
sleeping) goes back to the keys in the environment; `status()` reports `source` so the script
can notice and send them again.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from .config import Config

_KEY_ID = re.compile(r"^[A-Z0-9]{16,128}$")
MAX_SECRET = 128
MAX_SESSION_TOKEN = 4096


class CredentialError(Exception):
    """The keys in the request are malformed, or AWS rejected them. `hint` says what to do."""

    def __init__(self, message: str, hint: str = "") -> None:
        super().__init__(message)
        self.hint = hint


@dataclass(frozen=True)
class AwsCredentials:
    access_key_id: str
    secret_access_key: str = field(repr=False)
    session_token: str = field(default="", repr=False)

    def masked(self) -> str:
        return masked_key(self.access_key_id)


def masked_key(key_id: str) -> str:
    return f"{key_id[:4]}…{key_id[-4:]}" if key_id else ""


def key_fingerprint(key_id: str) -> str:
    """Lets the rotation script compare keys without either side printing them."""
    return hashlib.sha256(key_id.encode()).hexdigest()[:12] if key_id else ""


def parse_credentials(body: Any) -> AwsCredentials:
    """Body: {"accessKeyId", "secretAccessKey", "sessionToken"?}. Raises CredentialError."""
    if not isinstance(body, dict):
        raise CredentialError("Body must be a JSON object.")
    key_id, secret, token = (body.get(k) for k in ("accessKeyId", "secretAccessKey", "sessionToken"))
    token = "" if token is None else token
    if not all(isinstance(v, str) for v in (key_id, secret, token)):
        raise CredentialError("accessKeyId and secretAccessKey are required strings; sessionToken is a string.")
    key_id, secret, token = key_id.strip(), secret.strip(), token.strip()
    if not _KEY_ID.match(key_id):
        raise CredentialError("accessKeyId doesn't look like an AWS access key id.")
    if not 1 <= len(secret) <= MAX_SECRET or any(c.isspace() for c in secret):
        raise CredentialError("secretAccessKey is empty, too long or contains spaces.")
    if len(token) > MAX_SESSION_TOKEN:
        raise CredentialError("sessionToken is too long.")
    if key_id.startswith("ASIA") and not token:
        raise CredentialError(
            "Temporary keys (ASIA...) need their sessionToken.",
            "Copy all three lines from Learner Lab: AWS Details -> AWS CLI: Show.",
        )
    return AwsCredentials(key_id, secret, token)


def explain(exc: Exception) -> str:
    """One-line hint for the AWS errors people hit with lab keys (mirrors db/src/awsErrors.js)."""
    text = f"{type(exc).__name__} {exc}"
    if "ExpiredToken" in text or "expired" in text.lower():
        return "These keys already expired. Start the lab again and copy the new ones."
    if "InvalidClientTokenId" in text or "UnrecognizedClient" in text or "InvalidAccessKeyId" in text:
        return "AWS doesn't recognise this key. Copy all three lines again from the same lab session."
    if "SignatureDoesNotMatch" in text:
        return "The secret key doesn't match the key id (copy both again, no spaces or quotes)."
    if "Could not connect" in text or "EndpointConnectionError" in text or "timed out" in text.lower():
        return "The server can't reach AWS right now; try again in a minute."
    return ""


@dataclass
class Clients:
    s3: Any = None
    dynamodb: Any = None
    sts: Any = None


ClientFactory = Callable[[Config, AwsCredentials], Clients]


def boto3_clients(config: Config, creds: AwsCredentials) -> Clients:
    """The real factory: one boto3 session with these keys, and the clients this server uses."""
    import boto3
    from botocore.config import Config as BotoConfig

    session = boto3.session.Session(
        region_name=config.aws_region,
        aws_access_key_id=creds.access_key_id,
        aws_secret_access_key=creds.secret_access_key,
        aws_session_token=creds.session_token or None,
    )
    timeouts = BotoConfig(connect_timeout=5, read_timeout=10, retries={"max_attempts": 2})
    s3 = None
    if config.s3_bucket:
        s3 = session.client(
            "s3",
            region_name=config.aws_region,
            config=timeouts.merge(BotoConfig(signature_version="s3v4", s3={"addressing_style": "virtual"})),
        )
    dynamodb = None
    if config.creatures_table and config.matches_table:
        dynamodb = session.client("dynamodb", region_name=config.aws_region, config=timeouts)
    sts = session.client("sts", region_name=config.aws_region, config=timeouts)
    return Clients(s3=s3, dynamodb=dynamodb, sts=sts)


class AwsRuntime:
    """Holds the stores that talk to AWS and swaps their clients when new keys arrive."""

    def __init__(
        self,
        config: Config,
        images: Any = None,
        matches: Any = None,
        factory: ClientFactory = boto3_clients,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self.images = images  # S3ImageStore or None
        self.matches = matches  # DynamoMatchStore or None
        self.factory = factory
        self.clock = clock
        self.access_key_id = config.aws_access_key_id
        self.source = "env"  # "env" until keys arrive through the admin route
        self.updated_at: Optional[float] = None
        self.account: str = ""
        self._lock = asyncio.Lock()

    def check(self, creds: AwsCredentials) -> tuple[Clients, dict[str, Any]]:
        """Blocking: build clients and call STS. Raises CredentialError when AWS says no."""
        try:
            clients = self.factory(self.config, creds)
            identity = clients.sts.get_caller_identity()
        except CredentialError:
            raise
        except Exception as exc:  # noqa: BLE001 - botocore errors, network errors
            raise CredentialError(f"AWS rejected these keys ({type(exc).__name__}).", explain(exc)) from exc
        return clients, identity

    def swap(self, creds: AwsCredentials, clients: Clients, identity: dict[str, Any]) -> None:
        """Runs on the event loop: in-flight uploads finish with the old client, new ones use these."""
        if self.images is not None and clients.s3 is not None:
            self.images.client = clients.s3
        if self.matches is not None and clients.dynamodb is not None:
            self.matches.client = clients.dynamodb
        self.access_key_id = creds.access_key_id
        self.source = "admin"
        self.updated_at = self.clock()
        self.account = str(identity.get("Account", ""))

    async def rotate(self, creds: AwsCredentials) -> dict[str, Any]:
        async with self._lock:  # two scripts at once: one after the other
            clients, identity = await asyncio.to_thread(self.check, creds)
            self.swap(creds, clients, identity)
        return {**self.status(), "arn": str(identity.get("Arn", ""))}

    def status(self) -> dict[str, Any]:
        return {
            "service": "game",
            "source": self.source,
            "accessKeyId": masked_key(self.access_key_id),
            "fingerprint": key_fingerprint(self.access_key_id),
            "updatedAt": int(self.updated_at * 1000) if self.updated_at else None,
            "account": self.account,
            "region": self.config.aws_region,
            "s3": self.images is not None,
            "dynamodb": self.matches is not None,
        }
