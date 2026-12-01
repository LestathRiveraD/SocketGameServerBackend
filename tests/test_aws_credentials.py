"""POST/GET /admin/aws-credentials: swap the AWS keys of a running server (no boto3 needed)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace

import pytest

from server.aws_credentials import (
    AwsCredentials,
    AwsRuntime,
    Clients,
    CredentialError,
    key_fingerprint,
    parse_credentials,
)
from server.config import ConfigError, load_config
from server.http_app import create_http_app

ADMIN = "a" * 48
NEW = {"accessKeyId": "ASIANEWKEY0000001234", "secretAccessKey": "s" * 40, "sessionToken": "t" * 900}


def make_config(**extra):
    env = {
        "JWT_SECRET": "j" * 64,
        "ADMIN_TOKEN": ADMIN,
        "AWS_ACCESS_KEY_ID": "ASIAOLDKEY0000005678",
        "AWS_SECRET_ACCESS_KEY": "old",
        "AWS_SESSION_TOKEN": "oldtok",
        "S3_BUCKET": "bucket",
        "DDB_CREATURES_TABLE": "c",
        "DDB_MATCHES_TABLE": "m",
        **extra,
    }
    return load_config(env)


class FakeSts:
    def __init__(self, error=None):
        self.error = error

    def get_caller_identity(self):
        if self.error:
            raise self.error
        return {"Account": "123456789012", "Arn": "arn:aws:sts::123456789012:assumed-role/voclabs/user1"}


class Store:
    def __init__(self, client):
        self.client = client


def runtime(error=None):
    seen = []

    def factory(config, creds):
        seen.append(creds)
        return Clients(s3=f"s3:{creds.access_key_id}", dynamodb=f"ddb:{creds.access_key_id}", sts=FakeSts(error))

    images, matches = Store("s3:old"), Store("ddb:old")
    rt = AwsRuntime(make_config(), images, matches, factory=factory, clock=lambda: 1000.0)
    return rt, images, matches, seen


async def call(app, method, path, body=b"", token=ADMIN):
    sent = []
    messages = [{"type": "http.request", "body": body, "more_body": False}]

    async def receive():
        return messages.pop(0) if messages else {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    headers = [(b"authorization", f"Bearer {token}".encode())] if token is not None else []
    await app({"type": "http", "method": method, "path": path, "headers": headers}, receive, send)
    raw = sent[1]["body"] if len(sent) > 1 else b""
    return sent[0]["status"], (json.loads(raw) if raw else None)


def run(coro):
    return asyncio.run(coro)


# ---- config ------------------------------------------------------------------------------------


def test_admin_token_is_optional_secret_and_long():
    assert make_config().admin_token == ADMIN
    assert ADMIN not in repr(make_config())
    assert make_config(ADMIN_TOKEN="").admin_token == ""
    with pytest.raises(ConfigError, match="ADMIN_TOKEN"):
        make_config(ADMIN_TOKEN="short")


# ---- parsing -----------------------------------------------------------------------------------


def test_parse_accepts_lab_keys_and_trims():
    creds = parse_credentials({**NEW, "accessKeyId": f"  {NEW['accessKeyId']} "})
    assert creds == AwsCredentials(NEW["accessKeyId"], NEW["secretAccessKey"], NEW["sessionToken"])
    assert NEW["secretAccessKey"] not in repr(creds) and NEW["sessionToken"] not in repr(creds)
    assert creds.masked() == "ASIA…1234"


@pytest.mark.parametrize(
    "body",
    [
        None,
        [],
        {},
        {**NEW, "accessKeyId": "asia-lowercase"},
        {**NEW, "secretAccessKey": ""},
        {**NEW, "secretAccessKey": "has space"},
        {**NEW, "sessionToken": None, "accessKeyId": "ASIANOTOKEN000001234"},
        {**NEW, "sessionToken": "x" * 5000},
        {**NEW, "accessKeyId": 5},
    ],
)
def test_parse_rejects_bad_bodies(body):
    with pytest.raises(CredentialError):
        parse_credentials(body)


def test_permanent_keys_need_no_token():
    assert parse_credentials({"accessKeyId": "AKIAPERMANENT0001234", "secretAccessKey": "x"}).session_token == ""


# ---- runtime -----------------------------------------------------------------------------------


def test_rotate_checks_then_swaps_both_clients():
    rt, images, matches, seen = runtime()
    assert rt.status()["source"] == "env"
    result = run(rt.rotate(parse_credentials(NEW)))
    assert seen[0].session_token == NEW["sessionToken"]
    assert (images.client, matches.client) == (f"s3:{NEW['accessKeyId']}", f"ddb:{NEW['accessKeyId']}")
    assert result["source"] == "admin" and result["accessKeyId"] == "ASIA…1234"
    assert result["fingerprint"] == key_fingerprint(NEW["accessKeyId"])
    assert result["account"] == "123456789012" and result["arn"].endswith("voclabs/user1")
    assert result["updatedAt"] == 1_000_000


def test_rejected_keys_change_nothing():
    rt, images, matches, _ = runtime(error=RuntimeError("An error occurred (ExpiredToken) when calling..."))
    with pytest.raises(CredentialError) as info:
        run(rt.rotate(parse_credentials(NEW)))
    assert "expired" in info.value.hint
    assert (images.client, matches.client) == ("s3:old", "ddb:old")
    assert rt.status()["source"] == "env" and rt.status()["accessKeyId"] == "ASIA…5678"


# ---- HTTP --------------------------------------------------------------------------------------


def test_routes_do_not_exist_without_admin_token():
    rt, *_ = runtime()
    app = create_http_app(replace(make_config(), admin_token=""), aws=rt)
    assert run(call(app, "GET", "/admin/aws-credentials"))[0] == 404


@pytest.mark.parametrize("token", [None, "", "wrong", ADMIN + "x"])
def test_wrong_token_is_401_and_changes_nothing(token):
    rt, images, *_ = runtime()
    app = create_http_app(make_config(), aws=rt)
    assert run(call(app, "POST", "/admin/aws-credentials", json.dumps(NEW).encode(), token=token))[0] == 401
    assert images.client == "s3:old"


def test_get_status_and_post_rotation():
    rt, images, *_ = runtime()
    app = create_http_app(make_config(), aws=rt)
    status, body = run(call(app, "GET", "/admin/aws-credentials"))
    assert status == 200 and body["source"] == "env" and body["s3"] and body["dynamodb"]
    status, body = run(call(app, "POST", "/admin/aws-credentials", json.dumps(NEW).encode()))
    assert status == 200 and body["source"] == "admin" and body["fingerprint"] == key_fingerprint(NEW["accessKeyId"])
    assert NEW["secretAccessKey"] not in json.dumps(body)
    assert images.client == f"s3:{NEW['accessKeyId']}"


def test_post_errors_are_400_with_a_hint():
    rt, *_ = runtime(error=RuntimeError("InvalidClientTokenId"))
    app = create_http_app(make_config(), aws=rt)
    assert run(call(app, "POST", "/admin/aws-credentials", b"not json"))[0] == 400
    status, body = run(call(app, "POST", "/admin/aws-credentials", json.dumps({**NEW, "sessionToken": ""}).encode()))
    assert status == 400 and "sessionToken" in body["error"]
    status, body = run(call(app, "POST", "/admin/aws-credentials", json.dumps(NEW).encode()))
    assert status == 400 and "recognise" in body["hint"]
    status, _ = run(call(app, "POST", "/admin/aws-credentials", b"x" * 20000))
    assert status == 413


def test_aws_off_is_409():
    app = create_http_app(make_config(), aws=None)
    assert run(call(app, "GET", "/admin/aws-credentials"))[0] == 409
