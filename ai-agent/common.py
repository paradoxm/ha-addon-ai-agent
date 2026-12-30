"""What the API and every agent module share: paths, options and small helpers.

An agent module imports from here and never from api.py, so the dependency runs one way.
"""

import contextlib
import ctypes
import functools
import hashlib
import json
import os
import pwd
import re
import shutil
import subprocess
import tarfile
import threading
import time
import tomllib
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DATA = Path(os.environ.get("ADDON_DATA", "/data"))
OPTIONS_PATH = DATA / "options.json"
JOBS_DIR = DATA / "jobs"
# What is known about each job. Apart from the job's own folder, which belongs to the agent:
# a record it could write would let it hand its prompt to another agent.
RECORDS_DIR = DATA / "job-records"
# How nginx proves itself when no api_token is set. Taken out of the environment at once, so
# that nothing started from here inherits it.
INTERNAL_TOKEN = os.environ.pop("ADDON_INTERNAL_TOKEN", "")
INSTALLED_TTL_SEC = 150

# `fullmatch`, not `match`: with `$` a trailing newline slips through, which is
# enough to inject a header via the download filename.
SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
# Not a name either CLI knows: it stands for the absence of --model, which leaves the choice
# to the CLI and follows its recommendation wherever a release moves it.
NO_MODEL = "default"
SAFE_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,95}")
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


def read_toml(path: Path) -> dict:
    """{} when there is none or it is broken: the CLI itself says best what is wrong with it."""
    try:
        return tomllib.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def read_lines(path: Path, containing: str = "") -> Iterator[dict]:
    """The records of an NDJSON file; the last one may be half-written while a turn runs."""
    with contextlib.suppress(OSError), path.open(errors="replace") as handle:
        for line in handle:
            if containing not in line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict):
                yield record


def write_json(path: Path, data: dict | list) -> None:
    """Atomic: a poller reads either the old file or the new one, never half.

    `Path.write_text` truncates first, so a concurrent reader saw partial JSON —
    measured at 40% of reads under contention — and a power cut left the file
    corrupt for good.
    """
    write_text_atomic(path, json.dumps(data, indent=2))


def read_options(path: Path) -> dict:
    """The options without the sections they are shown in: no name is in two of them."""
    options: dict = {}
    for name, value in (read_json(path, {}) or {}).items():
        options.update(value if isinstance(value, dict) else {name: value})
    return options


OPTIONS = read_options(OPTIONS_PATH)
# How often the allowance may be read, by anybody. Every reading is a request to Anthropic;
# this is the one place that decides how many of those there are.
USAGE_TTL_SEC = int(OPTIONS.get("usage_check_seconds") or 180)
# The one reason for having no reading that is not kept: it ends the moment somebody signs in.
NOT_SIGNED_IN = "not signed in"
SESSION_ID = re.compile(r"[0-9a-fA-F-]{8,64}")
NOTICES_KEPT = 20
MAX_NOTICE_CHARS = 2000


def write_text_atomic(path: Path, text: str) -> None:
    """Same care as write_json, for a file whose formatting is the author's own."""
    # Of its own for each writer: two turns may be saving the same file.
    tmp = path.with_name(f"{path.name}.{threading.get_ident()}.tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


# settings.json is read, changed and written back from more than one thread now: a request
# saving it, and every worker switching off a plugin that synced in since the last turn.
SETTINGS_LOCK = threading.Lock()


LIBC = ctypes.CDLL(None)
ACCOUNTS: "list[Account]" = []


class Account:
    """The Unix user one agent runs as, and everything that is that agent's alone.

    The agents share a container, so what keeps them out of each other's files is the
    kernel: each has a user, and a home and a temporary folder only that user may open.
    Outside the image, in tests and on a desk, there are no such users and nothing changes
    hands.
    """

    def __init__(self, name: str) -> None:
        self.name = name
        self.home = DATA / f"home-{name}"
        # Every CLI installs here, on the persistent volume, so an update outlives a restart.
        self.local_bin = self.home / ".local" / "bin"
        # Every chat turn runs here, in one directory, because --resume looks for a session
        # in the current working directory. Per-job directories would mean each message
        # started a fresh conversation.
        self.chat_dir = self.home / "chat"
        # Not under /tmp, where another agent could have put something in its place.
        self.tmp = Path("/run") / f"agent-{name}"
        self.ids: tuple[int, int] | None = None
        with contextlib.suppress(KeyError):
            entry = pwd.getpwnam(f"agent-{name}")
            self.ids = (entry.pw_uid, entry.pw_gid)
        if self.ids is None:
            self.tmp = DATA / f"tmp-{name}"
        # Built once: the environment does not change after start, and this is read on
        # every health poll.
        self.env = {
            **os.environ,
            "HOME": str(self.home),
            "USER": f"agent-{name}",
            "LOGNAME": f"agent-{name}",
            "TMPDIR": str(self.tmp),
            "PATH": f"{self.local_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            # These would otherwise replace their own binary in the middle of a turn; the
            # add-on updates them between turns instead.
            "AGY_CLI_DISABLE_AUTO_UPDATE": "true",
            "KIMI_CODE_NO_AUTO_UPDATE": "1",
        }
        # The Supervisor injects this into every add-on. There is no reason for an
        # LLM-driven Bash tool to be able to call the Supervisor as this add-on.
        self.env.pop("SUPERVISOR_TOKEN", None)
        self.env.pop("HASSIO_TOKEN", None)
        ACCOUNTS.append(self)

    @contextlib.contextmanager
    def acting(self) -> Iterator[None]:
        """Touch files as the agent's user, in this thread only.

        The server is root and the agent can write in its own folders, so a link planted
        there would otherwise lead the server into another agent's files.
        """
        if self.ids is None:
            yield
            return
        group = LIBC.setfsgid(self.ids[1])
        user = LIBC.setfsuid(self.ids[0])
        try:
            yield
        finally:
            LIBC.setfsuid(user)
            LIBC.setfsgid(group)

    def spawn(self) -> dict[str, Any]:
        """What subprocess needs to start something as this agent."""
        if self.ids is None:
            return {"env": self.env}
        user, group = self.ids
        return {"env": self.env, "user": user, "group": group, "extra_groups": []}

    def give(self, path: Path) -> None:
        """Hand a folder over to the agent, and to nobody else."""
        path.chmod(0o700)
        if self.ids is not None:
            os.chown(path, *self.ids)

    def prepare(self) -> None:
        """The folders the agent has to find in place."""
        self.home.mkdir(parents=True, exist_ok=True)
        if self.ids is not None and self.home.stat().st_uid != self.ids[0]:
            # A restored backup need not have kept the owners. Links are not followed.
            for folder, _, files in os.walk(self.home):
                for name in ("", *files):
                    os.chown(os.path.join(folder, name), *self.ids, follow_symlinks=False)
        self.give(self.home)
        self.tmp.mkdir(exist_ok=True)
        self.give(self.tmp)
        with self.acting():
            self.chat_dir.mkdir(exist_ok=True)

    def off_limits(self) -> list[str]:
        """What this agent's own rules tell it to leave alone."""
        others = [str(account.home) for account in ACCOUNTS if account is not self]
        return [*others, str(OPTIONS_PATH)]

    def begin_memory(self, path: Path) -> None:
        """Write what a new agent's memory file says to begin with, unless there is one."""
        if path.exists():
            return
        path.write_text(
            "Other agents work in this container under users of their own. Their files, and the"
            " add-on's options, are not yours: do not read, list, change or look for a way"
            f" into {', '.join(self.off_limits())}.\n"
        )

    def run(self, argv: list, timeout: int = 300, cwd: Path | None = None) -> tuple[bool, str]:
        """A short CLI call whose output we want. Returns (ok, text)."""
        try:
            done = subprocess.run(  # noqa: S603 - fixed argv, no shell
                argv,
                capture_output=True,
                text=True,
                timeout=timeout,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                check=False,
                **self.spawn(),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return False, f"{type(exc).__name__}: {exc}"
        return done.returncode == 0, (done.stdout + done.stderr).strip()

    def run_installer(self, argv: list, **more: Any) -> subprocess.CompletedProcess:
        return subprocess.run(  # noqa: S603 - target gated by UPDATE_TARGET
            argv,
            capture_output=True,
            text=True,
            timeout=900,
            check=False,
            **more,
            **self.spawn(),
        )

    def folders(self, path: Path) -> list[Path]:
        with self.acting():
            return [each for each in path.iterdir() if each.is_dir()] if path.is_dir() else []

    def exists(self, path: Path) -> bool:
        with self.acting():
            return path.is_file()

    def which(self, binary: str) -> str | None:
        with self.acting():
            return shutil.which(binary, path=self.env["PATH"])


class ApiError(Exception):
    def __init__(self, status: int, message: str, **details: Any):
        super().__init__(message)
        self.status = status
        self.message = message
        # What a program needs to act on it: `code`, and whatever goes with that one.
        self.details = details


def read_object(path: Path) -> dict:
    """A settings file somebody edits by hand: {} when there is none, refused when it is broken.

    Taken for empty, a file with a typo in it would lose its rules, or be written over.
    """
    try:
        value = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except ValueError as exc:
        raise ApiError(409, f"{path} is not valid JSON, fix it in the terminal: {exc}") from exc
    if not isinstance(value, dict):
        raise ApiError(409, f"{path} must hold a JSON object")
    return value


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
    if isinstance(command, str) and command.strip():
        return command.strip().splitlines()[0][:80]
    prompt = arguments.get("prompt") or arguments.get("description")
    return str(prompt)[:80] if prompt else ""


def is_newer(candidate: str | None, current: str | None) -> bool:
    if not candidate or not current:
        return False
    try:
        # A trial build, "1.2.0-rc.3", comes before the release it is a trial of.
        def parse(value: str) -> tuple:
            release, _, trial = value.partition("-")
            parts = [int(part) for part in re.findall(r"[0-9]+", trial)]
            return tuple(int(part) for part in release.split(".")), not trial, parts

        # Nobody is moved from a release to a trial.
        if "-" in candidate and "-" not in current:
            return False
        return parse(candidate) > parse(current)
    except ValueError:
        return False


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
    with. A key may be an argument too, so those are shown only up to the program's name.
    """
    url = definition.get("url")
    if url:
        return str(url).split("?")[0]
    parts = [str(definition.get("command") or "")]
    for argument in map(str, definition.get("args") or []):
        if argument.startswith("--") or re.search(r"[=\s]", argument):
            break
        parts.append(argument)
        if not argument.startswith("-"):
            break
    return " ".join(part for part in parts if part)[:200]


def mcp_entry(name: str, definition: dict, enabled: bool, scope: str = "user") -> dict:
    """One server, as `GET /mcp` lists it."""
    return {
        "name": name,
        "scope": scope,
        "transport": mcp_transport(definition),
        "summary": mcp_summary(definition),
        "enabled": enabled,
    }


def cached_version(
    account: Account, binary: str, cache: dict, force: bool = False, word: int = 0
) -> str | None:
    """What `<binary> --version` says, cached briefly.

    The web UI polls health often, and spawning the binary each time for a string that only
    changes on update is waste. `checked_at` starts at -inf rather than 0 because
    time.monotonic() is host uptime, so on a freshly booted machine 0 was already "recent"
    and the first probe never ran.
    """
    if not force and time.monotonic() - cache["checked_at"] < INSTALLED_TTL_SEC:
        return cache["version"]
    ok, output = account.run([binary, "--version"], timeout=30)
    # "2.1.228 (Claude Code)" -> "2.1.228"; `word` says where in the line it is.
    words = output.split()
    version = words[word] if ok and len(words) > word else None
    # Only cache a real answer: caching None right after an install would report
    # the CLI as missing for a minute.
    if version or not cache["version"]:
        cache.update(version=version, checked_at=time.monotonic())
    return version


def install_archive(
    account: Account, url: str, member: str, binary: str, digest: str, kind: str = "sha256"
) -> str | None:
    """Download a build, check it, and swap its program in whole. Says what is wrong, if it is."""
    account.local_bin.mkdir(parents=True, exist_ok=True)
    archive, fresh = account.local_bin / f"{binary}.tar.gz", account.local_bin / f"{binary}.new"
    try:
        seen = hashlib.new(kind)
        with (
            urllib.request.urlopen(url, timeout=60) as response,  # noqa: S310 - the module's own
            archive.open("wb") as file,
        ):
            while chunk := response.read(1024 * 1024):
                seen.update(chunk)
                file.write(chunk)
        if seen.hexdigest() != digest:
            return f"the download does not match its {kind}"
        with tarfile.open(archive) as tar:
            program = tar.extractfile(member)
            if program is None:
                return "no program in the archive"
            with fresh.open("wb") as file:
                shutil.copyfileobj(program, file)
        fresh.chmod(0o755)
        os.replace(fresh, account.local_bin / binary)
    finally:
        archive.unlink(missing_ok=True)
        fresh.unlink(missing_ok=True)
    return None


def error_notice(kind: str, text: str, at: str | None) -> dict:
    """Something that went wrong in a conversation, as it is shown beside it."""
    return {"kind": kind, "level": "error", "text": text[:MAX_NOTICE_CHARS], "at": at}


def remembered(find: Callable[[str], Path | None]) -> Callable[[str], Path | None]:
    """Looks a conversation's file up once: it takes a search through all the folders there are."""
    paths: dict[str, Path] = {}

    @functools.wraps(find)
    def found(session: str) -> Path | None:
        path = paths.pop(session, None)
        if path is None or not path.is_file():
            path = find(session)
        if path:
            paths[session] = path
        return path

    return found


class Chats:
    """The console's conversations, for a CLI that keeps every conversation in one place.

    Which of them belong in the console's history, and the names given to them, are written
    down here, as such a CLI says neither.
    """

    def __init__(
        self,
        account: Account,
        read: Callable[[str], tuple],
        find: Callable[[str], Path | None],
    ) -> None:
        self.path = account.home / ".ai-agent-chats.json"
        self.lock = threading.Lock()
        self.read = read
        self.find = find

    def stamp(self, session: str) -> int | None:
        path = self.find(session)
        return path.stat().st_mtime_ns if path and path.is_file() else None

    def has(self, session: str) -> bool:
        return self.find(session) is not None

    def known(self) -> dict:
        stored = read_json(self.path, {})
        return stored if isinstance(stored, dict) else {}

    def note(self, session: str, title: str | None = None) -> None:
        with self.lock:
            known = self.known()
            known[session] = {"title": title or (known.get(session) or {}).get("title")}
            write_json(self.path, known)

    def note_turn(self, job: dict) -> None:
        if job.get("chat") and job.get("session_id"):
            self.note(job["session_id"])

    def forget(self, session: str) -> None:
        with self.lock:
            known = self.known()
            known.pop(session, None)
            write_json(self.path, known)

    def first_words(self, turns: list) -> str:
        return next((turn["text"] for turn in turns if turn["role"] == "user"), "")

    def title(self, session: str) -> str | None:
        given = (self.known().get(session) or {}).get("title")
        return given or self.first_words(self.read(session)[0])[:200] or None

    def set_title(self, session: str, title: str) -> bool:
        self.note(session, title)
        return True

    def listed(self) -> list:
        """Newest first."""
        sessions = []
        for session, entry in self.known().items():
            turns, _ = self.read(session)
            stamp = self.stamp(session)
            if not turns or stamp is None:
                continue
            first = self.first_words(turns)
            title = (entry or {}).get("title")
            changed = datetime.fromtimestamp(stamp / 1e9, UTC)
            sessions.append(
                {
                    "id": session,
                    "title": (title or first or "Untitled")[:200],
                    "custom": bool(title),
                    "preview": first[:300],
                    "messages": len(turns),
                    "updated_at": changed.isoformat(timespec="seconds"),
                }
            )
        sessions.sort(key=lambda each: each["updated_at"], reverse=True)
        return sessions


class McpFile:
    """The MCP servers of a CLI that keeps them as Claude Code does, in a file of their own."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def servers(self) -> list[tuple[str, dict]]:
        return sorted((read_object(self.path).get("mcpServers") or {}).items())

    def enabled(self) -> list[tuple[str, dict]]:
        return [(name, server) for name, server in self.servers() if server.get("enabled", True)]

    def listed(self) -> list:
        return [
            mcp_entry(name, server, server.get("enabled", True)) for name, server in self.servers()
        ]

    def set_enabled(self, name: str, enabled: bool) -> dict:
        safe_name(name)
        with SETTINGS_LOCK:
            config = read_object(self.path)
            server = (config.get("mcpServers") or {}).get(name)
            if server is None:
                raise ApiError(404, f"no such MCP server: {name}")
            if server.get("enabled", True) is enabled:
                return {"name": name, "enabled": enabled, "changed": False}
            server["enabled"] = enabled
            write_json(self.path, config)
        return {"name": name, "enabled": enabled, "changed": True, "scope": "user"}


def github_release(url: str, tag: re.Pattern[str]) -> tuple[str, dict[str, dict]]:
    """The version of a release on GitHub, and what each of its files is, by name.

    `url` is one release or a list of them, newest first; `tag` picks out the CLI's own, where
    a repository publishes something else besides, and its group is the version.
    """
    with urllib.request.urlopen(url, timeout=20) as response:  # noqa: S310 - the module's own
        answer = json.loads(response.read())
    for release in answer if isinstance(answer, list) else [answer]:
        found = tag.fullmatch(str(release["tag_name"]))
        if found:
            return found[1], {asset["name"]: asset for asset in release["assets"]}
    raise ValueError(f"no release of it at {url}")


def install_release(
    account: Account, binary: str, release: tuple[str, dict[str, dict]], file: str, member: str
) -> subprocess.CompletedProcess:
    version, assets = release
    digest = str(assets[file]["digest"]).removeprefix("sha256:")
    wrong = install_archive(account, assets[file]["browser_download_url"], member, binary, digest)
    if wrong:
        return subprocess.CompletedProcess([], 1, "", wrong)
    return subprocess.CompletedProcess([], 0, f"installed {version}", "")


# For a program that has no way of its own to name one.
SKILL_IN_WORDS = 'Run the skill "{name}" ({path}) as it says.'
SAID_IN_WORDS = re.compile(r'Run the skill "([\w.-]+)" \([^)]*/SKILL\.md\) as it says\.')


def as_it_was_written(text: str) -> str:
    """Takes SKILL_IN_WORDS back, for the person who wrote `/<skill>`."""
    said = SAID_IN_WORDS.match(text)
    return f"/{said[1]}{text[said.end() :]}" if said else text


def with_the_skill_named(skills: Path, prompt: str, call: str) -> str:
    """`/<skill> rest` as this program understands it: `call` takes {name} and {path}."""
    named = re.match(r"/([\w.-]+)(?=\s|$)", prompt)
    if not named or not (skills / named[1] / "SKILL.md").is_file():
        return prompt
    path = skills / named[1] / "SKILL.md"
    return call.format(name=named[1], path=path) + prompt[named.end() :]


def share_of_window(used: int, window: int) -> dict | None:
    """What a turn says of its context, from the size of its last prompt."""
    if not used or not window:
        return None
    left = round(max(0.0, 100.0 * (1 - used / window)), 1)
    return {"used": used, "window": window, "left_percent": left}
