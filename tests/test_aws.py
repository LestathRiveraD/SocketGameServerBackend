"""S3 drawings and DynamoDB match saves, with botocore's Stubber (no network, no AWS account)."""

from __future__ import annotations

import asyncio
import random

import pytest

boto3 = pytest.importorskip("boto3")
from botocore.config import Config as BotoConfig  # noqa: E402
from botocore.stub import ANY, Stubber  # noqa: E402

from server.acks import GameError  # noqa: E402
from server.config import load_config  # noqa: E402
from server.game import rules  # noqa: E402
from server.game.room_manager import RoomManager  # noqa: E402
from server.images import BLANK_PNG, S3ImageStore, UploadError  # noqa: E402
from server.match_store import DynamoMatchStore, build_match_items  # noqa: E402
from tests.conftest import FakeTime  # noqa: E402
from tests.helpers import PNG_URL, USERS, finish_prompts, start_match, to_battle  # noqa: E402

BUCKET = "sketchmon-drawings-heterogeneas"
CREDS = {"aws_access_key_id": "AKIATEST", "aws_secret_access_key": "secret", "region_name": "us-west-1"}


def s3_client():
    return boto3.client("s3", config=BotoConfig(signature_version="s3v4", s3={"addressing_style": "virtual"}), **CREDS)


def ddb_client():
    return boto3.client("dynamodb", **CREDS)


# ---- config ------------------------------------------------------------------------------------


def test_config_reads_the_shared_aws_names():
    c = load_config(
        {
            "JWT_SECRET": "s" * 64,
            "AWS_ACCESS_KEY_ID": "AKIA",
            "AWS_SECRET_ACCESS_KEY": "shh",
            "S3_BUCKET": BUCKET,
            "DDB_CREATURES_TABLE": "sketchmon-creatures",
            "DDB_MATCHES_TABLE": "sketchmon-matches",
        }
    )
    assert (c.aws_region, c.s3_bucket, c.creatures_table, c.matches_table) == (
        "us-west-1", BUCKET, "sketchmon-creatures", "sketchmon-matches",
    )
    assert c.aws_enabled and c.image_url_ttl_s == 3600
    assert "shh" not in repr(c)
    assert not load_config({"JWT_SECRET": "s" * 64}).aws_enabled


# ---- S3 image store ----------------------------------------------------------------------------


def test_upload_puts_the_object_with_its_content_type():
    client = s3_client()
    store = S3ImageStore(client, BUCKET)
    key = store.key("m1", "c1", "png")
    assert key == "drawings/m1/c1.png"
    with Stubber(client) as stub:
        stub.add_response(
            "put_object", {}, {"Bucket": BUCKET, "Key": key, "Body": BLANK_PNG, "ContentType": "image/png"}
        )
        asyncio.run(store.upload(key, BLANK_PNG, "png"))
        stub.assert_no_pending_responses()


def test_upload_failure_raises_upload_error():
    client = s3_client()
    store = S3ImageStore(client, BUCKET)
    with Stubber(client) as stub:
        stub.add_client_error("put_object", "AccessDenied", http_status_code=403)
        with pytest.raises(UploadError):
            asyncio.run(store.upload("drawings/m/c.png", BLANK_PNG, "png"))


def test_presigned_url_is_regional_sigv4_for_one_hour():
    store = S3ImageStore(s3_client(), BUCKET, url_ttl_s=3600)
    url = store.url("drawings/m1/c1.webp", "http://ignored")
    assert url.startswith(f"https://{BUCKET}.s3.us-west-1.amazonaws.com/drawings/m1/c1.webp?")
    assert "X-Amz-Algorithm=AWS4-HMAC-SHA256" in url and "X-Amz-Expires=3600" in url
    assert store.get("drawings/m1/c1.webp") is None  # not served by the game server


# ---- the draw flow with S3 ---------------------------------------------------------------------


@pytest.fixture
def t() -> FakeTime:
    return FakeTime()


def s3_manager(t, client):
    mgr = RoomManager(scheduler=t, clock=t.clock, rng=random.Random(5))
    mgr.flow.images = S3ImageStore(client, BUCKET)
    return mgr


def test_drawing_submit_with_s3_upload(t):
    client = s3_client()
    mgr = s3_manager(t, client)
    room = start_match(mgr)
    finish_prompts(mgr, room)
    mgr.roll("u_test1", 1)
    prepared = mgr.prepare_drawing("u_test1", 1, "Rocky", "rock", PNG_URL)
    assert room.creatures == []  # nothing changes before the upload finished
    with Stubber(client) as stub:
        stub.add_response("put_object", {}, {"Bucket": BUCKET, "Key": prepared.key, "Body": ANY, "ContentType": "image/png"})
        asyncio.run(mgr.flow.images.upload(prepared.key, prepared.data, prepared.ext))
    mgr.commit_drawing("u_test1", prepared)
    c = room.creatures[0]
    assert c.image_key == f"drawings/{room.match_id}/{c.id}.png"
    assert c.image_url.startswith(f"https://{BUCKET}.s3.us-west-1.amazonaws.com/{c.image_key}?")
    assert c.created_at == t.now


def test_round_ending_during_the_upload_refuses_the_commit(t):
    mgr = s3_manager(t, s3_client())
    room = start_match(mgr)
    finish_prompts(mgr, room)
    mgr.roll("u_test1", 1)
    prepared = mgr.prepare_drawing("u_test1", 1, "Rocky", "rock", PNG_URL)
    mgr.flow.images.put = lambda *a: None  # the timeout auto-submits upload blanks; not tested here
    t.advance(rules.TIMERS_MS["drawRound"])  # the round times out meanwhile
    with pytest.raises(GameError) as err:
        mgr.commit_drawing("u_test1", prepared)
    assert err.value.code == "WRONG_PHASE"
    assert len([c for c in room.creatures if c.owner_id == "u_test1"]) == 1  # the auto-submitted one


def test_timeout_blanks_are_uploaded_too(t):
    client = s3_client()
    mgr = s3_manager(t, client)
    room = start_match(mgr)
    finish_prompts(mgr, room)
    with Stubber(client) as stub:
        for _ in USERS:
            stub.add_response("put_object", {}, {"Bucket": BUCKET, "Key": ANY, "Body": BLANK_PNG, "ContentType": "image/png"})
        t.advance(rules.TIMERS_MS["drawRound"])  # no event loop here: uploads run right away
        stub.assert_no_pending_responses()
    assert room.round == 2 and all(c.image_key.startswith("drawings/") for c in room.creatures)


# ---- match save --------------------------------------------------------------------------------


@pytest.fixture
def finished(t):
    from tests.helpers import make_manager

    mgr = make_manager(t)
    room = to_battle(mgr)
    t.advance(rules.TIMERS_MS["battleTotal"])
    assert room.phase == "results"
    return room


def test_build_match_items(finished, t):
    creatures, match = build_match_items(finished, t.now)
    assert len(creatures) == 12
    winners = set(finished.results["winnerIds"])
    usernames = {uid: name for uid, name in USERS}
    for item in creatures:
        assert set(item) == {
            "ownerId", "sk", "creatureId", "name", "type", "maxHp", "str", "spd", "prompt",
            "promptAuthor", "imageKey", "matchId", "ownerWon", "createdAt",
        }
        assert item["sk"] == f"{item['createdAt']}#{item['creatureId']}"
        assert item["createdAt"].endswith("Z")
        assert item["ownerWon"] == (item["ownerId"] in winners)
        assert item["promptAuthor"] in usernames.values() and item["promptAuthor"] != usernames[item["ownerId"]]
        assert item["matchId"] == finished.match_id
    assert match["matchId"] == finished.match_id
    assert match["players"] == [{"userId": u, "username": n} for u, n in USERS]
    assert match["endedBy"] == finished.results["endedBy"] and match["startedAt"] < match["endedAt"]


def batch_request(stub_items):
    return {"RequestItems": stub_items}


def test_write_batches_and_retries_unprocessed_once(finished, t):
    client = ddb_client()
    store = DynamoMatchStore(client, "sketchmon-creatures", "sketchmon-matches")
    creatures, match = build_match_items(finished, t.now)
    leftover = {"sketchmon-matches": [{"PutRequest": {"Item": {"matchId": {"S": match["matchId"]}}}}]}
    with Stubber(client) as stub:
        stub.add_response("batch_write_item", {"UnprocessedItems": leftover}, {"RequestItems": ANY})
        stub.add_response("batch_write_item", {"UnprocessedItems": {}}, {"RequestItems": leftover})
        store.write(creatures, match)
        stub.assert_no_pending_responses()


def test_first_request_has_13_typed_items(finished, t):
    client = ddb_client()
    store = DynamoMatchStore(client, "sketchmon-creatures", "sketchmon-matches")
    creatures, match = build_match_items(finished, t.now)
    seen = {}

    def capture(params, **_):
        seen.update(params["RequestItems"])

    client.meta.events.register("provide-client-params.dynamodb.BatchWriteItem", capture)
    with Stubber(client) as stub:
        stub.add_response("batch_write_item", {}, {"RequestItems": ANY})
        store.write(creatures, match)
    assert len(seen["sketchmon-creatures"]) == 12 and len(seen["sketchmon-matches"]) == 1
    item = seen["sketchmon-creatures"][0]["PutRequest"]["Item"]
    assert set(item["maxHp"]) == {"N"} and set(item["ownerWon"]) == {"BOOL"} and set(item["ownerId"]) == {"S"}


def test_still_unprocessed_after_retry_raises(finished, t):
    client = ddb_client()
    store = DynamoMatchStore(client, "sketchmon-creatures", "sketchmon-matches")
    creatures, match = build_match_items(finished, t.now)
    leftover = {"sketchmon-matches": [{"PutRequest": {"Item": {"matchId": {"S": "x"}}}}]}
    with Stubber(client) as stub:
        stub.add_response("batch_write_item", {"UnprocessedItems": leftover}, {"RequestItems": ANY})
        stub.add_response("batch_write_item", {"UnprocessedItems": leftover}, {"RequestItems": leftover})
        with pytest.raises(RuntimeError, match="unprocessed"):
            store.write(creatures, match)


def test_save_failure_is_logged_and_results_still_show(t, caplog):
    from tests.helpers import make_manager

    client = ddb_client()
    store = DynamoMatchStore(client, "sketchmon-creatures", "sketchmon-matches")
    mgr = make_manager(t)
    mgr.flow.on_match_end = lambda room: store.save_room(room, t.now)
    room = to_battle(mgr)
    with Stubber(client) as stub:
        stub.add_client_error("batch_write_item", "ProvisionedThroughputExceededException")
        t.advance(rules.TIMERS_MS["battleTotal"])
    assert room.phase == "results"
    assert "saving match" in caplog.text


def test_save_runs_in_the_background_inside_the_event_loop(finished, t):
    client = ddb_client()
    store = DynamoMatchStore(client, "sketchmon-creatures", "sketchmon-matches")

    async def main():
        with Stubber(client) as stub:
            stub.add_response("batch_write_item", {}, {"RequestItems": ANY})
            task = store.save_room(finished, t.now)
            assert task is not None and not task.done()  # returned without blocking the loop
            await task
            stub.assert_no_pending_responses()

    asyncio.run(main())


# ---- wiring ------------------------------------------------------------------------------------


def test_create_app_wires_s3_and_the_match_store():
    pytest.importorskip("socketio")
    from server.app import create_app

    config = load_config(
        {"JWT_SECRET": "s" * 64, "S3_BUCKET": BUCKET, "DDB_CREATURES_TABLE": "sketchmon-creatures", "DDB_MATCHES_TABLE": "sketchmon-matches",
         "AWS_ACCESS_KEY_ID": "AKIA", "AWS_SECRET_ACCESS_KEY": "x"}
    )
    _, game = create_app(config, aws_session=boto3.session.Session(**CREDS))
    assert isinstance(game.rooms.flow.images, S3ImageStore)
    assert game.rooms.flow.images.bucket == BUCKET
    _, plain = create_app(load_config({"JWT_SECRET": "s" * 64}))
    assert not isinstance(plain.rooms.flow.images, S3ImageStore)


def test_session_token_is_passed_to_boto3(monkeypatch):
    from server import aws

    seen = {}

    class FakeSession:
        def __init__(self, **kwargs):
            seen.update(kwargs)

    monkeypatch.setattr(boto3.session, "Session", FakeSession)
    config = load_config(
        {"JWT_SECRET": "s" * 64, "AWS_ACCESS_KEY_ID": "ASIAABCDEFGHIJKLMNOP", "AWS_SECRET_ACCESS_KEY": "x" * 40,
         "AWS_SESSION_TOKEN": "tok", "S3_BUCKET": BUCKET}
    )
    aws._session(config)
    assert seen == {"region_name": "us-west-1", "aws_access_key_id": "ASIAABCDEFGHIJKLMNOP",
                    "aws_secret_access_key": "x" * 40, "aws_session_token": "tok"}
    assert "tok" not in repr(config)
    line = aws.describe_credentials(config)
    assert line == "AWS: temporary keys ASIA…MNOP + session token, region us-west-1"
    assert "x" * 40 not in line
