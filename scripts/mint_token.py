"""Print a dev JWT for a username, signed with JWT_SECRET (from the environment or .env).

    python scripts/mint_token.py test1

Same payload as the REST API will issue: { sub: userId, username }, HS256, 7 days.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server.auth import User, dev_user_id, mint_token, validate_username  # noqa: E402
from server.config import ConfigError, load_config  # noqa: E402


def main() -> None:
    if len(sys.argv) != 2:
        print("usage: python scripts/mint_token.py <username>", file=sys.stderr)
        sys.exit(2)
    username = sys.argv[1]
    problem = validate_username(username)
    if problem:
        print(f"error: {problem}", file=sys.stderr)
        sys.exit(2)
    try:
        config = load_config()
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
    print(mint_token(User(dev_user_id(username), username), config.jwt_secret))


if __name__ == "__main__":
    main()
