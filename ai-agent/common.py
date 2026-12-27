"""What the API and every agent module share: paths, options and small helpers.

An agent module imports from here and never from api.py, so the dependency runs one way.
"""

import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

DATA = Path(os.environ.get("ADDON_DATA", "/data"))
OPTIONS_PATH = DATA / "options.json"
HOME = DATA / "home"
# Both CLIs install here, on the persistent volume, so an update outlives a restart.
LOCAL_BIN = HOME / ".local" / "bin"
# One folder for both agents. Antigravity reads ~/.agents/skills by itself but does not
# follow a link to a folder elsewhere, and Claude Code does — so the real one is here and
# ~/.claude/skills points at it. See link_skills in api.py.
SKILLS_DIR = HOME / ".agents" / "skills"
JOBS_DIR = DATA / "jobs"
# Every chat turn runs here, in one shared directory, because --resume looks for a
# session in the current working directory. Per-job directories would mean each
# message started a fresh conversation.
CHAT_DIR = DATA / "chat"
INSTALLED_TTL_SEC = 60

# `fullmatch`, not `match`: with `$` a trailing newline slips through, which is
# enough to inject a header via the download filename.
SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
# Not a name either CLI knows: it stands for the absence of --model, which leaves the choice
# to the CLI and follows its recommendation wherever a release moves it.
NO_MODEL = "default"
SAFE_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}")
MAX_RESULT_CHARS = 100_000
MAX_ERROR_CHARS = 4000


# Where this machine thinks it is. Home Assistant hands its own setting to every add-on in
# TZ; if that is missing, the Supervisor will say. Times shown to a person should be the
# ones on the clock they are looking at, and a browser in another country is not it.
TIMEZONE_CACHE: dict[str, str | None] = {"value": None}


def addon_timezone() -> str:
    if TIMEZONE_CACHE["value"]:
        return str(TIMEZONE_CACHE["value"])

    zone = os.environ.get("TZ", "").strip()
    token = os.environ.get("SUPERVISOR_TOKEN", "")
    if not zone and token:
        request = urllib.request.Request(
            "http://supervisor/info", headers={"Authorization": f"Bearer {token}"}
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as answer:  # noqa: S310 - fixed host
                zone = str((json.load(answer).get("data") or {}).get("timezone") or "")
        except (urllib.error.URLError, OSError, ValueError):
            zone = ""
    TIMEZONE_CACHE["value"] = zone or "UTC"
    return str(TIMEZONE_CACHE["value"])


def parse_when(value) -> datetime | None:
    """A reset time as the endpoint gives it, or None if it gave nonsense."""
    if not isinstance(value, str):
        return None
    try:
        when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def when_for_people(value) -> str:
    """A moment as somebody would say it, on this machine's clock.

    The raw stamp is right for a machine and unreadable for a person — it went into a
    refusal a person reads, microseconds and offset and all.
    """
    when = parse_when(value)
    if when is None:
        return ""
    # astimezone() with no argument uses the system zone, which Home Assistant sets for
    # every add-on. Where the container has no zone data it stays UTC, which is honest.
    return when.astimezone().strftime("%d %b, %H:%M")


def now() -> str:
    """Microseconds, not seconds.

    Jobs are ordered by this, and with second precision two created in the same
    second sorted arbitrarily — enough for the chat to show the wrong turn's error
    and for pruning to delete the wrong ones.
    """
    return datetime.now(UTC).isoformat()


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def write_json(path: Path, data: dict) -> None:
    """Atomic: a poller reads either the old file or the new one, never half.

    `Path.write_text` truncates first, so a concurrent reader saw partial JSON —
    measured at 40% of reads under contention — and a power cut left the file
    corrupt for good.
    """
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.replace(tmp, path)


OPTIONS = read_json(OPTIONS_PATH, {}) or {}
# How often the allowance may be read, by anybody. Every reading is a request to Anthropic;
# this is the one place that decides how many of those there are.
USAGE_TTL_SEC = int(OPTIONS.get("usage_check_seconds") or 180)
SESSION_ID = re.compile(r"[0-9a-fA-F-]{8,64}")
NOTICES_KEPT = 20
MAX_NOTICE_CHARS = 2000


def write_text_atomic(path: Path, text: str) -> None:
    """Same care as write_json, for a file whose formatting is the author's own."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


# settings.json is read, changed and written back from more than one thread now: a request
# saving it, and every worker switching off a plugin that synced in since the last turn.
SETTINGS_LOCK = threading.Lock()


def _build_env() -> dict:
    env = dict(os.environ)
    env["HOME"] = str(HOME)
    # Antigravity would otherwise replace its own binary in the middle of a turn; the add-on
    # updates it between turns instead.
    env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
    env["PATH"] = f"{LOCAL_BIN}:{env.get('PATH', '/usr/bin:/bin')}"
    # The Supervisor injects this into every add-on. There is no reason for an
    # LLM-driven Bash tool to be able to call the Supervisor as this add-on.
    env.pop("SUPERVISOR_TOKEN", None)
    return env


# Built once: the environment does not change after start, and this is read on
# every health poll.
CLI_ENV = _build_env()


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def safe_name(name: str) -> str:
    """Reject anything that could escape the directory it is joined onto."""
    if not SAFE_NAME.fullmatch(name):
        raise ApiError(400, f"unsafe name: {name!r}")
    return name


# How many of the last tool calls a caller is told about. Enough to see movement,
# not so many that a poll carries a log.
ACTIVITY_KEPT = 6


# Antigravity's names for the same thing.
TARGET_KEYS = ("AbsolutePath", "TargetFile", "DirectoryPath", "SearchPath", "Url", "query")


def tool_target(arguments) -> str:
    """The one thing worth reading out of a tool call: a file, or a command."""
    if not isinstance(arguments, dict):
        return ""
    for key in ("file_path", "path", "notebook_path", "pattern", "url", *TARGET_KEYS):
        value = arguments.get(key)
        if isinstance(value, str) and value:
            return value.rsplit("/", 1)[-1][:80]
    command = arguments.get("command") or arguments.get("CommandLine")
    if isinstance(command, str) and command:
        return command.strip().splitlines()[0][:80]
    prompt = arguments.get("prompt") or arguments.get("description")
    return str(prompt)[:80] if prompt else ""


def is_newer(candidate: str | None, current: str | None) -> bool:
    if not candidate or not current:
        return False
    try:
        parse = lambda value: tuple(int(part) for part in value.split("."))  # noqa: E731
        return parse(candidate) > parse(current)
    except ValueError:
        return False


# --------------------------------------------------------------------------- #
# skills
# --------------------------------------------------------------------------- #

# --------------------------------------------------------------------------- #
# MCP servers
# --------------------------------------------------------------------------- #


def mcp_transport(definition: dict) -> str:
    """stdio, http or sse — how the CLI will talk to this server."""
    declared = str(definition.get("type") or "").lower()
    if declared in {"stdio", "http", "sse", "ws"}:
        return declared
    return "http" if definition.get("url") else "stdio"


def mcp_summary(definition: dict) -> str:
    """What the server is, in one line, with nothing secret in it.

    An MCP definition carries `env` and `headers`, which is where API keys live, and
    a URL's query string is another place people put them. None of that is returned:
    the point of the list is which servers exist, not what they are authenticated
    with.
    """
    url = definition.get("url")
    if url:
        return str(url).split("?")[0]
    parts = [str(definition.get("command") or "")]
    parts += [str(argument) for argument in definition.get("args") or []]
    return " ".join(part for part in parts if part)[:200]


def run_command(argv: list, timeout: int = 300, cwd: Path | None = None) -> tuple:
    """A short CLI call whose output we want. Returns (ok, text)."""
    try:
        done = subprocess.run(  # noqa: S603 - fixed argv, no shell
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=CLI_ENV,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"{type(exc).__name__}: {exc}"
    return done.returncode == 0, (done.stdout + done.stderr).strip()


def cached_version(binary: str, cache: dict, force: bool = False) -> str | None:
    """What `<binary> --version` says, cached briefly.

    The web UI polls health often, and spawning the binary each time for a string that only
    changes on update is waste. `checked_at` starts at -inf rather than 0 because
    time.monotonic() is host uptime, so on a freshly booted machine 0 was already "recent"
    and the first probe never ran.
    """
    if not force and time.monotonic() - cache["checked_at"] < INSTALLED_TTL_SEC:
        return cache["version"]
    ok, output = run_command([binary, "--version"], timeout=30)
    # "2.1.228 (Claude Code)" -> "2.1.228"
    version = output.split()[0] if ok and output else None
    # Only cache a real answer: caching None right after an install would report
    # the CLI as missing for a minute.
    if version or not cache["version"]:
        cache.update(version=version, checked_at=time.monotonic())
    return version
