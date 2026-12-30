"""What an agent module answers when its CLI has nothing special to offer.

A module imports from here the names of `agents.Agent` it has no answer of its own for, so that
adding an agent is writing down what it does, and not what it does not.
"""

import re
import threading
from collections.abc import Iterable
from fnmatch import fnmatchcase

from common import NO_MODEL, ApiError

COMMANDS: tuple[str, ...] = ()
PERMISSION_ALIASES: dict[str, str] = {}
UPDATE_CHANNEL = "latest"
# There is one channel and no way to ask for an older version.
UPDATE_TARGET = re.compile(r"latest")
# Nothing here writes the sign-in, so a start has nothing to wait for.
SPAWN_LOCK = threading.Lock()
# Said by a CLI that does not tell a program how much of the plan is gone.
NO_ALLOWANCE = {"reason": "this agent does not report its allowance", "code": "no_allowance"}


def must_be_signed_in(name: str, hints: dict, signed_in: bool) -> None:
    if not signed_in:
        raise ApiError(
            503,
            f"{name} is not signed in: press Sign in in the console, or run"
            f" `{hints['sign_in']}` in its terminal",
            code="not_signed_in",
        )


def must_have_model(name: str, model: str | None, known: list[str]) -> None:
    model = model or NO_MODEL
    if model not in known:
        raise ApiError(400, f"{name} has no model {model!r}; it has {', '.join(known)}")


def tool_names(name: str, tools: list, known: Iterable[str], aliases: dict) -> list[str]:
    """What an agent calls these tools. `known` may end a name with `*`."""
    names = [aliases.get(tool, tool) for tool in tools]
    unknown = [each for each in names if not any(fnmatchcase(each, one) for one in known)]
    if unknown:
        raise ApiError(400, f"{name} has no tool {', '.join(unknown)}; it has {', '.join(known)}")
    return names


def takes_messages(job: dict) -> bool:
    """Nothing said to it reaches the turn under way; it waits for the next one."""
    return False


def message_line(text: str, message_id: str) -> str:
    raise NotImplementedError("takes_messages says there are none")


def message_sign(line: bytes) -> str | None:
    return None


def can_wait(job: dict) -> bool:
    """It loads fast enough not to be started ahead."""
    return False


def keep_the_sign_in_warm() -> None:
    return None


def read_windows() -> dict:
    return NO_ALLOWANCE


def refresh_plugins() -> dict | None:
    return None
