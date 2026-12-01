"""Run the game server:  python -m server [--host HOST] [--port PORT]

PORT from the environment wins over --port (Render sets it).
"""

from __future__ import annotations

import argparse
import logging
import sys

from .config import DEFAULT_HOST, DEFAULT_PORT, ConfigError, load_config


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m server", description="Sketchmon game server")
    parser.add_argument("--host", default=None, help=f"Interface to bind (default: {DEFAULT_HOST})")
    parser.add_argument("--port", type=int, default=None, help=f"Port (default: {DEFAULT_PORT})")
    args = parser.parse_args(argv)

    try:
        config = load_config(cli_host=args.host, cli_port=args.port)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    import uvicorn  # imported late so `--help` and config errors work without it

    from .app import create_app

    app, _ = create_app(config)
    if config.allow_dev_login:
        logging.getLogger("sketchmon").warning("ALLOW_DEV_LOGIN is on: /dev/token issues tokens to anyone.")
    uvicorn.run(app, host=config.host, port=config.port, log_level="info")


if __name__ == "__main__":
    main()
