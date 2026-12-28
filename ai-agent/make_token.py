"""Makes up the API token when the options have none, and saves it there for a person to copy.

Prints the token. Fails, and changes nothing, when the Supervisor cannot be asked: a token
nobody can look up is of no use to them.
"""

import json
import os
import secrets
import urllib.request
from pathlib import Path

SUPERVISOR = "http://supervisor/addons/self"
OPTIONS = Path("/data/options.json")


def ask(path: str, body: dict | None = None) -> dict:
    request = urllib.request.Request(  # noqa: S310 - fixed host
        f"{SUPERVISOR}/{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {os.environ['SUPERVISOR_TOKEN']}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=10) as answer:  # noqa: S310
        return json.load(answer).get("data") or {}


def main() -> str:
    token = secrets.token_urlsafe(32)
    # Saving replaces them all, so the rest is sent back as the Supervisor has it: the file has
    # a `!secret` already looked up.
    ask("options", {"options": {**ask("info")["options"], "api_token": token}})
    # Written by the Supervisor before a start, so this one would not know of it yet.
    OPTIONS.write_text(json.dumps({**json.loads(OPTIONS.read_text()), "api_token": token}))
    return token


if __name__ == "__main__":
    print(main())
