"""AWS wiring: builds the S3 image store and the DynamoDB match store from the config.

Only parts that are configured are built (see Config.aws_enabled); boto3 is imported here so
the server and its tests run without it when AWS is off. Credentials come from
AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY (env or .env), else boto3's default chain.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from .config import Config
from .images import S3ImageStore
from .match_store import DynamoMatchStore

log = logging.getLogger("sketchmon")


def _session(config: Config) -> Any:
    import boto3

    kwargs: dict[str, str] = {"region_name": config.aws_region}
    if config.aws_access_key_id and config.aws_secret_access_key:
        kwargs["aws_access_key_id"] = config.aws_access_key_id
        kwargs["aws_secret_access_key"] = config.aws_secret_access_key
    return boto3.session.Session(**kwargs)


def build_aws(config: Config, session: Any = None) -> tuple[Optional[S3ImageStore], Optional[DynamoMatchStore]]:
    if not config.aws_enabled:
        log.info("AWS is off: drawings stay in memory and matches aren't saved.")
        return None, None
    from botocore.config import Config as BotoConfig

    session = session or _session(config)
    images = None
    if config.s3_bucket:
        s3 = session.client(
            "s3",
            region_name=config.aws_region,
            config=BotoConfig(signature_version="s3v4", s3={"addressing_style": "virtual"}),
        )
        images = S3ImageStore(s3, config.s3_bucket, config.image_url_ttl_s)
        log.info("drawings go to s3://%s", config.s3_bucket)
    matches = None
    if config.creatures_table and config.matches_table:
        ddb = session.client("dynamodb", region_name=config.aws_region)
        matches = DynamoMatchStore(ddb, config.creatures_table, config.matches_table)
        log.info("finished matches are saved to %s / %s", config.creatures_table, config.matches_table)
    else:
        log.info("DDB_CREATURES_TABLE / DDB_MATCHES_TABLE not set: matches aren't saved.")
    return images, matches
