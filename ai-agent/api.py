#!/usr/bin/env python3
"""HTTP API in front of the coding agents.

Everything lives inside the add-on's own /data volume, which Home Assistant keeps
across restarts and add-on updates, so no HA folder needs to be mapped and no
other add-on needs filesystem access:

    /data/home-<agent>/…/skills/<name>/ skills, uploaded as .tar.gz, a copy for each agent
    /data/jobs/<id>/in/                 files uploaded for a job
    /data/job-records/<id>.json            job state
    /data/jobs/<id>/stream.jsonl        the CLI's streaming output, written as it
                                        runs so a reply can be read in progress
    /data/jobs/<id>/agent.log           stderr
    /data/agents.json                   which agents are on
    /data/update-<agent>.json           progress of an agent's last update

Each agent has a Unix user of its own and a home under /data, home-<agent>, where its CLI
keeps the sign-in, settings, skills and conversations; see Account in common.py. The agents
are known only to agents.py: everything here works with whichever it is given.

Turns of different agents run side by side. An update replaces the very binary a turn is
executing, so it waits for that agent's turns and holds back new ones — the others
carry on.

SECURITY NOTE. A job prompt and an installed skill run with commands pre-approved and
unrestricted outbound network. As the agent's user they cannot open another agent's files,
/data/options.json or this API without its token — but they can read their own agent's
credentials. The list of allowed tools is a convenience, not a boundary: only install skills
and accept job inputs you would run on your own machine.
"""

import contextlib
import functools
import hmac
import io
import json
import math
import os
import queue
import re
import shutil
import signal
import subprocess
import tarfile
import threading
import time
import tomllib
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import IO, Any
from urllib.parse import parse_qs, quote, unquote, urlparse

import ready
from agents import AGENTS, Agent
from common import (
    DATA,
    INTERNAL_TOKEN,
    JOBS_DIR,
    MAX_ERROR_CHARS,
    MAX_RESULT_CHARS,
    NOT_SIGNED_IN,
    OPTIONS,
    OPTIONS_PATH,
    RECORDS_DIR,
    SAFE_MODEL,
    SAFE_NAME,
    SESSION_ID,
    SETTINGS_LOCK,
    USAGE_TTL_SEC,
    Account,
    ApiError,
    addon_timezone,
    is_newer,
    now,
    parse_when,
    read_json,
    read_object,
    safe_name,
    when_for_people,
    write_json,
    write_text_atomic,
)

PORT = 7682
# How long one request may wait for a job to end.
MAX_WAIT_SEC = 60
MAX_MESSAGE_CHARS = 100_000
NOT_INSTALLED = "{} is not installed yet; see its update in the console"
READ_AT_START = ("settings", "files", "mcp", "skills")


# Once a day: releases do not land more often than that, and each check spawns the
# binary and reaches the network.
CHECK_INTERVAL_SEC = 24 * 3600
INSTALL_RETRY_SEC = 5 * 60

MAX_UPLOAD = 256 * 1024 * 1024
# The compressed cap says nothing about what a tar expands to: zero-fill gzips at
# roughly 1000:1, so an uncapped extract turns a small upload into a full disk.
MAX_EXTRACTED = 512 * 1024 * 1024
MAX_MEMBERS = 20_000
# A system prompt is instructions, not material: anything longer belongs in the prompt.
MAX_SYSTEM_PROMPT_CHARS = 20_000
# Jobs carry uploads and produced files, so few are kept. Chat turns are text
# only, and they are the conversation history, so they are kept far longer.
JOBS_KEPT = 50
CHAT_KEPT = 500
# How long a conversation another program opened is kept after its last turn. Claude Code
# drops its own after as long.
SESSION_DAYS = 30

INTERNAL_FILES = {"stream.jsonl"}
TERMINAL_STATUSES = {"done", "failed", "interrupted"}
# Asked for always, on localhost too: the agents run their commands on this very machine, and
# a door that is open to it is open to each of them. With no token in the options the API
# stays off the network, and nginx is given one that lives as long as the container does.
ON_THE_NETWORK = bool(OPTIONS.get("api_token"))
API_TOKEN = str(OPTIONS.get("api_token") or INTERNAL_TOKEN)
TIMEOUT_SEC = int(OPTIONS.get("timeout_minutes") or 90) * 60
AUTO_UPDATE = bool(OPTIONS.get("auto_update", True))
# How many turns may run at once. The CLI shares one sign-in between any number of its
# processes, and so does this add-on since it renews under the CLI's lock; what is left to
# ration is the box's memory, at a few hundred megabytes a turn.
MAX_PARALLEL = int(OPTIONS.get("max_parallel") or 5)
# How full a window may get before work stops. One figure per window, because the two are
# not the same question: the five-hour window refills while the day goes on, so spending it
# to the brim costs an hour of waiting, while the week is what a fortnight of work has to
# fit inside — most people want to be stricter about the second.
SESSION_THRESHOLD = int(OPTIONS.get("session_threshold") or 90)
WEEK_THRESHOLD = int(OPTIONS.get("week_threshold") or 90)
# Whether the add-on acts on that number itself: refusing to start a turn against a wall,
# and freezing one that runs into it. Off means it only reports, and whoever drives it
# decides — which is how this started, and it left every caller to get it right alone.
GUARD_LIMITS = bool(OPTIONS.get("guard_limits", True))

CHAT_STATE_PATH = DATA / "chat.json"
# Whose work it is when a request does not say. A caller written for the Claude Code add-on
# names nobody; the options say who answers it, and the console's own choice does not.
DEFAULT_AGENT = str(OPTIONS.get("default_agent") or next(iter(AGENTS)))
# Which agents are switched on, and whether somebody chose them or they are the first start's.
AGENTS_PATH = DATA / "agents.json"
AGENTS_LOCK = threading.Lock()

# A textarea is not a file editor. ~/.claude.json grows with every folder Claude Code
# has been run in, and past a couple of megabytes the terminal is the right tool.
MAX_EDITABLE_BYTES = 2 * 1024 * 1024
# A built-in tool's name, as `--tools` and `--allowedTools` take it: WebSearch, Read.
TOOL_NAME = re.compile(r"[A-Za-z_]{1,64}")
# Colours and the like: what a program writes for a terminal, not for a reader.
TERMINAL_CODES = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def enabled_agents() -> list[str]:
    stored = read_json(AGENTS_PATH, {}).get("enabled") or []
    return [name for name in AGENTS if name in stored]


def default_agent() -> str:
    """The options' own, unless it was switched off since."""
    enabled = enabled_agents()
    return DEFAULT_AGENT if DEFAULT_AGENT in enabled else enabled[0]


def first_agents() -> None:
    """At the first start there is one agent, and the console asks which others are wanted.

    An add-on from before there was a choice keeps those it has: their homes are there.
    """
    if AGENTS_PATH.exists():
        return
    known = [name for name, agent in AGENTS.items() if agent.ACCOUNT.home.is_dir()]
    write_json(AGENTS_PATH, {"enabled": known or [DEFAULT_AGENT], "chosen": bool(known)})


def agent_named(name) -> str:
    """An agent that may be asked for something."""
    if not isinstance(name, str) or name not in AGENTS:
        raise ApiError(400, f"agent must be one of {', '.join(AGENTS)}")
    if name not in enabled_agents():
        raise ApiError(
            409,
            f"{AGENTS[name].NAME} is switched off; switch it on in the console, under Settings",
            code="agent_off",
        )
    return name


def chat_state() -> dict:
    """Which agent the console is on, and the conversation it is in with each."""
    state = read_json(CHAT_STATE_PATH, {})
    state = state if isinstance(state, dict) else {}
    agent = state.get("agent")
    sessions = state.get("sessions")
    return {
        "agent": agent if agent in enabled_agents() else default_agent(),
        "sessions": sessions if isinstance(sessions, dict) else {},
    }


def console_agent() -> str:
    return chat_state()["agent"]


# Read, changed and written back by a finishing turn of either agent and by the console.
CHAT_LOCK = threading.Lock()


def set_console_agent(name) -> dict:
    with CHAT_LOCK:
        state = {**chat_state(), "agent": agent_named(name)}
        write_json(CHAT_STATE_PATH, state)
    return state


def current_session(agent: str | None = None) -> str | None:
    """Which conversation the next message continues. None starts a fresh one."""
    state = chat_state()
    value = state["sessions"].get(agent or state["agent"])
    return value if isinstance(value, str) and SESSION_ID.fullmatch(value) else None


def set_current_session(session: str | None, agent: str | None = None) -> None:
    with CHAT_LOCK:
        state = chat_state()
        state["sessions"][agent or state["agent"]] = session
        write_json(CHAT_STATE_PATH, state)


def owner_of(session: str) -> str | None:
    """The agent a conversation is with. Each keeps its own; neither can read the other's."""
    return next((name for name, agent in AGENTS.items() if agent.has_session(session)), None)


# A place for a caller's own notes, keyed by a name it chooses. The add-on itself never
# looks inside: what a bot remembers between its own runs — who it is talking to, which
# job it is watching, what it has already sent — is its business, and this only has to
# give it back exactly as it was left. Small on purpose; this is not a database.
STATE_DIR = DATA / "state"
MAX_STATE_BYTES = 512 * 1024
# One lock across every write, and across the read and the write a patch does. Without it
# two callers changing different parts of the same note in the same instant both read the
# old copy, and whichever writes second loses the other's change — which is the whole
# reason PATCH exists here rather than the caller doing it with GET and PUT.
STATE_LOCK = threading.Lock()


def state_path(key: str) -> Path:
    if not SAFE_NAME.fullmatch(key):
        raise ApiError(400, f"a key must be a plain name: {key}")
    return STATE_DIR / f"{key}.json"


def read_state(key: str) -> dict:
    path = state_path(key)
    if not path.is_file():
        raise ApiError(404, f"nothing stored under {key}")
    value = read_json(path)
    if value is None:
        raise ApiError(500, f"{key} could not be read back")
    return {"key": key, "value": value}


def store_state(path: Path, value) -> int:
    """Call under STATE_LOCK. Returns the size in bytes."""
    text = json.dumps(value, ensure_ascii=False)
    size = len(text.encode())
    if size > MAX_STATE_BYTES:
        raise ApiError(413, f"a note must be under {MAX_STATE_BYTES // 1024} kb")
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, text)
    return size


def write_state(key: str, value: dict) -> dict:
    path = state_path(key)
    # The same lock the patch below takes, so a wholesale write cannot land in the middle
    # of somebody's read-change-write and be lost.
    with STATE_LOCK:
        return {"key": key, "bytes": store_state(path, value)}


def merged(stored, patch):
    """`patch` laid over `stored`, RFC 7386: a null removes, anything else replaces.

    Only objects merge. A list, a number, a string is a value and is replaced whole —
    a caller that wants one item of a list changed sends the list.
    """
    if not isinstance(patch, dict) or not isinstance(stored, dict):
        return patch
    result = dict(stored)
    for name, value in patch.items():
        if value is None:
            result.pop(name, None)
        else:
            result[name] = merged(result.get(name), value)
    return result


def patch_state(key: str, patch: dict) -> dict:
    """Lay a patch over what is stored, under a lock, and answer what is there now.

    A caller keeping notes about several things in one key — a bot with a record per
    conversation — cannot use PUT for it: between its read and its write another of its
    own runs has written, and the whole note goes back as it was minutes ago. Here it
    sends only the part it changed and the add-on is the one that does not lose the rest.
    """
    path = state_path(key)
    with STATE_LOCK:
        stored = read_json(path) if path.is_file() else {}
        if not isinstance(stored, dict):
            raise ApiError(409, f"{key} does not hold an object, so it cannot be patched")
        value = merged(stored, patch)
        return {"key": key, "bytes": store_state(path, value), "value": value}


def forget_state(key: str) -> dict:
    path = state_path(key)
    with STATE_LOCK:
        existed = path.is_file()
        path.unlink(missing_ok=True)
    return {"key": key, "existed": existed}


def list_state() -> list:
    if not STATE_DIR.is_dir():
        return []
    return sorted(p.stem for p in STATE_DIR.glob("*.json") if SAFE_NAME.fullmatch(p.stem))


def editable_file(agent: str, key: str) -> dict:
    entry = AGENTS[agent].EDITABLE_FILES.get(key)
    if entry is None:
        raise ApiError(404, f"no such file: {key}")
    return entry


def read_editable(agent: str, key: str) -> dict:
    entry = editable_file(agent, key)
    path = entry["path"]
    shown = {"key": key, "path": str(path), "kind": entry["kind"]}
    with AGENTS[agent].ACCOUNT.acting():
        try:
            size = path.stat().st_size
        except OSError:
            return {**shown, "exists": False, "text": ""}
        if size > MAX_EDITABLE_BYTES:
            raise ApiError(
                413,
                f"{path} is {size // 1024} kb; too large to edit here — use the terminal",
            )
        try:
            return {**shown, "exists": True, "text": path.read_text(errors="replace")}
        except OSError as exc:
            raise ApiError(500, f"{path} could not be read: {exc}") from exc


def write_editable(agent: str, key: str, text: str) -> dict:
    entry = editable_file(agent, key)
    if len(text.encode()) > MAX_EDITABLE_BYTES:
        raise ApiError(413, "that is larger than this editor will save")
    if entry["kind"] == "json":
        try:
            json.loads(text)
        except ValueError as exc:
            raise ApiError(400, f"not valid JSON: {exc}") from exc
    if entry["kind"] == "toml":
        try:
            tomllib.loads(text)
        except ValueError as exc:
            raise ApiError(400, f"not valid TOML: {exc}") from exc
    if entry["busy_conflicts"] and turns_running(agent):
        raise ApiError(
            409, f"{AGENTS[agent].NAME} is working; this file is its own and would be overwritten"
        )

    path = entry["path"]
    with AGENTS[agent].ACCOUNT.acting():
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(path, text)
    print(f"[api] wrote {path}", flush=True)
    return {"key": key, "path": str(path), "bytes": len(text.encode())}


def settings_path(agent: str) -> Path:
    cli = AGENTS[agent]
    if cli.SETTINGS_PATH is None:
        raise ApiError(404, f"{cli.NAME} has no settings apart from its configuration file")
    return cli.SETTINGS_PATH


def read_settings(agent: str) -> dict:
    path = settings_path(agent)
    with AGENTS[agent].ACCOUNT.acting():
        return read_object(path)


def write_settings(agent: str, text: str) -> dict:
    """Validate and store an agent's user settings.

    The schema belongs to the CLI, so this checks only that the file is a JSON
    object and that the permission rules are the shape it documents — lists of
    strings. Anything stricter would reject a key the CLI understands and this
    add-on has not heard of.
    """
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ApiError(400, f"not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ApiError(400, "settings must be a JSON object")

    permissions = data.get("permissions")
    if permissions is not None:
        if not isinstance(permissions, dict):
            raise ApiError(400, "'permissions' must be an object")
        for key in ("allow", "deny", "ask"):
            rules = permissions.get(key)
            if rules is None:
                continue
            if not isinstance(rules, list) or not all(isinstance(r, str) for r in rules):
                raise ApiError(400, f"'permissions.{key}' must be a list of strings")

    if not isinstance(data.get("env", {}), dict):
        raise ApiError(400, "'env' must be an object")

    path = settings_path(agent)
    with SETTINGS_LOCK, AGENTS[agent].ACCOUNT.acting():
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json(path, data)
    print("[api] settings saved", flush=True)
    return data


def forget_session(session: str) -> dict:
    """Delete a conversation, from wherever its agent keeps it.

    Refused while a turn of that conversation is in flight — the CLI is writing that very
    file, and deleting it under the process would lose the reply and leave a job pointing
    at nothing.
    """
    if not SESSION_ID.fullmatch(session):
        raise ApiError(400, f"not a session id: {session}")
    for job in list_jobs():
        if job.get("status") in TERMINAL_STATUSES:
            continue
        # Which conversation a turn belongs to is only written into its record once it
        # starts, so a chat turn in flight also counts when the console is looking at this
        # conversation: that is the transcript the CLI has open.
        if session in {job.get("session_id"), job.get("resumed_from")} or (
            job.get("chat") and session == current_session(agent_of(job))
        ):
            raise ApiError(409, "a turn of this conversation is still running")

    agent = owner_of(session)
    if agent is None:
        raise ApiError(404, f"no such conversation: {session}")
    AGENTS[agent].delete_session(session)
    ready.forget(session)
    # The console was looking at it; leave it looking at a new conversation rather than at
    # a conversation that is not there.
    if current_session(agent) == session:
        set_current_session(None, agent)
    print(f"[api] conversation {session} deleted", flush=True)
    return {"deleted": session}


# The conversations other programs opened, and with which agent. Only these are deleted for
# age: the console's own, and one begun in a terminal, are somebody's to keep.
CALLERS_PATH = DATA / "caller-sessions.json"
CALLERS_LOCK = threading.Lock()


def note_caller_session(job: dict, sessions: dict) -> None:
    """Carried on in the console, a conversation is the console's from then on."""
    session = job.get("session_id")
    if not session:
        return
    if is_consoles(job):
        sessions.pop(session, None)
    elif not job.get("resumed_from"):
        sessions[session] = agent_of(job)


def forget_old_sessions() -> None:
    """Delete the conversations of other programs that nobody has carried on for a month."""
    with CALLERS_LOCK:
        known = read_json(CALLERS_PATH) or {}
        # Those from before this list was kept, as far as their jobs are still here.
        for job in reversed(list_jobs()):
            note_caller_session(job, known)
        write_json(CALLERS_PATH, known)
    cutoff = (time.time() - SESSION_DAYS * 24 * 3600) * 1e9
    for session, agent in known.items():
        stamp = AGENTS[agent].session_stamp(session)
        if stamp is not None and (stamp > cutoff or session == current_session(agent)):
            continue
        try:
            if stamp is not None:
                forget_session(session)
        except ApiError as exc:
            print(f"[api] conversation {session} kept: {exc.message}", flush=True)
            continue
        with CALLERS_LOCK:
            left = read_json(CALLERS_PATH) or {}
            left.pop(session, None)
            write_json(CALLERS_PATH, left)


def forget_old_sessions_loop() -> None:
    while True:
        try:
            forget_old_sessions()
        except Exception as exc:  # noqa: BLE001 - tomorrow is another day
            print(f"[api] old conversations: {type(exc).__name__}: {exc}", flush=True)
        time.sleep(CHECK_INTERVAL_SEC)


def safe_subpath(base: Path, relative: str) -> Path:
    """Resolve `relative` inside `base`, refusing to leave it.

    Compares resolved paths, so a symlink planted inside the tree cannot point
    out of it either.
    """
    base = base.resolve()
    target = (base / relative).resolve()
    if target != base and base not in target.parents:
        raise ApiError(400, f"path escapes the job directory: {relative!r}")
    return target


def header_safe(value: str) -> str:
    """Strip anything that could start a new header line.

    http.server writes header values verbatim, so a filename carrying CR/LF
    injects headers into the response — on the Home Assistant origin.
    """
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", value)[:100]
    return cleaned or "download"


# --------------------------------------------------------------------------- #
# turns in flight
# --------------------------------------------------------------------------- #

# Held by an update for as long as it replaces that agent's binary. A turn starts only while
# its own agent's is free, and an update takes it only while no turn of that agent runs —
# both decided under SLOTS, so neither can slip in between the other's check and its start.
CLI_LOCKS = {name: threading.Lock() for name in AGENTS}

JOB_LOCK = threading.Lock()


class Turn:
    """One turn in flight: its CLI, once it exists, and when it was frozen, if it was.

    A frozen run spends nothing and loses nothing: the process and its subagents are still
    there, holding everything they had worked out, and its timeout stops counting while
    they are stopped.
    """

    def __init__(self, agent: str = DEFAULT_AGENT, job_id: str = "") -> None:
        self.agent = agent
        self.job_id = job_id
        self.proc: subprocess.Popen | None = None
        self.paused_at: float | None = None
        # What it holds of LANES, and whether the console was sent on to a new conversation.
        self.lanes: set[str] = set()
        self.left = False
        # What is said to it while it runs. Its stdin stays open until it has answered the
        # last message it was sent, and `open` says whether another would still be read.
        self.lock = threading.Lock()
        self.open = False
        self.mail: queue.SimpleQueue[bytes | None] = queue.SimpleQueue()
        self.sent: list[str] = []
        self.heard: set[str] = set()

    def say(self, message_id: str, line: str) -> bool:
        with self.lock:
            if self.open:
                self.sent.append(message_id)
                self.mail.put(line.encode())
            return self.open

    def unheard(self) -> list[str]:
        return [message_id for message_id in self.sent if message_id not in self.heard]

    def hang_up(self, *, whatever: bool = False) -> bool:
        """Nothing more is said to it. Not while it has a message to read yet, unless forced."""
        with self.lock:
            if self.unheard() and not whatever:
                return False
            self.open = False
            self.mail.put(None)
            return True


# Everything below is read and written under SLOTS, and a worker waits on it for a slot.
SLOTS = threading.Condition()
# Jobs waiting to start, oldest first, and the turns running now by job id.
PENDING: list[str] = []
RUNNING: dict[str, Turn] = {}
# The conversations a running turn is in. Two turns of one conversation would both resume
# the same transcript and write it at once, so a conversation runs one turn at a time and
# its next one waits — while a turn of any other conversation goes ahead.
LANES: set[str] = set()
# The ids of turns that were stopped, so the outcome reads as stopped rather than a crash.
CANCELLED: set = set()


def agent_of(job: dict) -> str:
    """Whose job it is."""
    name = job.get("agent")
    return name if name in AGENTS else DEFAULT_AGENT


def is_consoles(job: dict) -> bool:
    """Whether it is a turn of the console's own chat, rather than another caller's."""
    return bool(job.get("chat")) and job.get("source", "console") == "console"


def lanes_of(job: dict) -> set[str]:
    """What a job must have to itself, for keeping the turns of a conversation in order.

    The console's own turns run one at a time — for each agent, which work side by side —
    as the first of a new conversation cannot say yet which one the next belongs to. A turn
    that carries a conversation on holds that one too, whoever sent it. Anything else — a
    one-off job, a caller's first message — opens something new and is its own.
    """
    lanes = set()
    if is_consoles(job):
        lanes.add(f"console:{agent_of(job)}")
    if job.get("resumed_from"):
        lanes.add(str(job["resumed_from"]))
    return lanes or {str(job["id"])}


def turn_of(job_id: str) -> Turn | None:
    with SLOTS:
        return RUNNING.get(job_id)


def turns_running(agent: str | None = None) -> list[str]:
    with SLOTS:
        return [job_id for job_id, turn in RUNNING.items() if agent in {None, turn.agent}]


def is_paused(job_id: str) -> bool:
    turn = turn_of(job_id)
    return turn is not None and turn.paused_at is not None


# --------------------------------------------------------------------------- #
# jobs
# --------------------------------------------------------------------------- #


def job_dir(job_id: str) -> Path:
    return JOBS_DIR / safe_name(job_id)


def record_path(job_id: str) -> Path:
    return RECORDS_DIR / f"{safe_name(job_id)}.json"


def account_of(job: dict) -> Account:
    return AGENTS[agent_of(job)].ACCOUNT


def drop_job(job_id: str) -> None:
    # rmtree does not follow links, so nothing outside the folder is at risk.
    shutil.rmtree(job_dir(job_id), ignore_errors=True)
    record_path(job_id).unlink(missing_ok=True)


def read_job(job_id: str) -> dict:
    job = read_json(record_path(job_id))
    if job is None:
        raise ApiError(404, f"no such job: {job_id}")
    return job


def write_job(job: dict) -> None:
    write_json(record_path(job["id"]), job)


def update_job(job_id: str, **fields) -> dict:
    """Change some fields of a job without trampling the rest.

    Two threads write a job record: the worker that runs it, and the guard that freezes
    it. Each used to read the whole thing, change its own part and write all of it back,
    so whichever wrote last silently undid the other — the guard's `paused_reason`
    vanished when the turn ended, and a guard write landing after the turn's final one
    brought a finished job back to `running`. Read-change-write belongs under the lock.
    """
    with JOB_LOCK:
        job = read_job(job_id)
        for key, value in fields.items():
            if value is None:
                job.pop(key, None)
            else:
                job[key] = value
        write_job(job)
        return job


def wait_for_job(job_id: str, seconds: float) -> dict:
    """The job once it has ended, or as it stands when the time is up."""
    until = time.monotonic() + seconds
    while True:
        job = read_job(job_id)
        left = until - time.monotonic()
        if job.get("status") in TERMINAL_STATUSES or left <= 0:
            return job
        time.sleep(min(0.05, left))


def number_in(query: dict, name: str, low: int, high: int) -> int | None:
    """A whole number out of the address, None when it is not there."""
    if name not in query:
        return None
    text = query[name][0]
    if not re.fullmatch(r"[0-9]{1,6}", text) or not low <= int(text) <= high:
        raise ApiError(400, f"{name} must be a whole number from {low} to {high}")
    return int(text)


def list_jobs() -> list:
    """Newest first, skipping anything unreadable.

    A single unparseable record used to 404 the whole list, and nothing healed it —
    including the reconciler.
    """
    jobs: list[dict] = []
    for path in RECORDS_DIR.glob("*.json"):
        job = read_json(path)
        if isinstance(job, dict) and job.get("id"):
            jobs.append(job)
    # The id breaks a tie so the order is at least stable if two ever collide.
    jobs.sort(key=lambda j: (j.get("created_at") or "", j.get("id") or ""), reverse=True)
    return jobs


def prune_jobs() -> None:
    """Keep the newest few of each kind. Nothing else deletes a job, and /data is
    shared with Home Assistant's own storage.

    Chat turns are counted separately and kept far longer: they hold only text, and
    the conversation itself lives in the agent's own transcript rather than here.
    """
    kept = {True: 0, False: 0}
    day_ago = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    for job in list_jobs():
        # Never started, and a caller that was refused at the start may leave one each time.
        if job.get("status") == "created" and str(job.get("created_at")) < day_ago:
            drop_job(job["id"])
            continue
        chat = bool(job.get("chat"))
        kept[chat] += 1
        limit = CHAT_KEPT if chat else JOBS_KEPT
        if kept[chat] > limit and job.get("status") in TERMINAL_STATUSES:
            drop_job(job["id"])


def list_job_files(job_id: str) -> list:
    """Everything the run produced, excluding uploads and bookkeeping."""
    with account_of(read_job(job_id)).acting():
        return _list_files(job_dir(job_id))


def _list_files(base: Path) -> list:
    files = []
    for path in sorted(base.rglob("*")):
        try:
            if not path.is_file():
                continue
            rel = path.relative_to(base)
            if rel.parts[0] == "in" or str(rel) in INTERNAL_FILES:
                continue
            files.append({"path": str(rel), "size": path.stat().st_size})
        except OSError:
            # The tree is live; a file can vanish between the walk and the stat.
            continue
    return files


def live(job: dict, reader: str) -> Any:
    """What a running turn has said or done so far. `reader` is the agent's own function."""
    folder = job_dir(job["id"])
    size = 0
    with account_of(job).acting(), contextlib.suppress(OSError):
        size = (folder / "stream.jsonl").stat().st_size
    return read_stream(agent_of(job), reader, folder, size)


@functools.lru_cache(maxsize=16)
def read_stream(agent: str, reader: str, folder: Path, size: int) -> Any:
    """Kept until the log grows: it is long, and several callers may be polling one turn."""
    return getattr(AGENTS[agent], reader)(folder)


# What a request for a job may say. Anything else is a slip of the pen, and is named as one
# rather than ignored.
JOB_FIELDS = {
    "agent",
    "chat",
    "command",
    "effort",
    "lean",
    "model",
    "permission_mode",
    "prompt",
    "request_id",
    "resume",
    "source",
    "start",
    "system_prompt",
    "title",
    "tools",
}
# Held from looking for a repeated request to writing its job, or two of them would both miss.
REPEAT_LOCK = threading.Lock()


def create_job(payload: dict) -> dict:
    """A new job, or the one this very request made before its answer was lost on the way."""
    unknown = sorted(set(payload) - JOB_FIELDS)
    if unknown:
        raise ApiError(
            400, f"unknown {', '.join(unknown)}; a job has {', '.join(sorted(JOB_FIELDS))}"
        )
    for flag in ("chat", "start"):
        if not isinstance(payload.get(flag, False), bool):
            raise ApiError(400, f"{flag} must be true or false")
    request_id = payload.get("request_id")
    if request_id is None:
        return new_job(payload)
    if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,100}", request_id):
        raise ApiError(400, "request_id must be up to 100 letters, digits and . _ : -")
    asked = (str(payload.get("source") or "console"), request_id)
    with REPEAT_LOCK:
        for job in list_jobs():
            if (job.get("source"), job.get("request_id")) == asked:
                return job
        return new_job(payload)


def in_its_place(text: str, job_id: str) -> str:
    return text.replace("{job_dir}", str(job_dir(job_id))).replace("{job_id}", job_id)


def new_job(payload: dict) -> dict:
    prompt = str(payload.get("prompt") or "").strip()
    if not prompt:
        raise ApiError(400, "'prompt' is required")

    chat = bool(payload.get("chat"))
    # Who sent it. The console leaves this alone; another caller — a script driving
    # through the API, say — names itself, and the console then knows that a turn
    # running in some other conversation is not one of its own.
    source = str(payload.get("source") or "console")
    if not SAFE_NAME.fullmatch(source):
        raise ApiError(400, f"unsafe source: {source!r}")

    # An explicit session lets the history list act on a conversation that is not
    # the current one.
    resume = str(payload.get("resume") or "") or None
    if resume and not SESSION_ID.fullmatch(resume):
        raise ApiError(400, "resume must be a session id")

    # A conversation belongs to one agent, so carrying one on settles whose turn it is.
    owner = owner_of(resume) if resume else None
    asked = payload.get("agent")
    if asked is not None:
        agent_named(asked)
        if owner and owner != asked:
            raise ApiError(409, f"that conversation is with {owner}, not {asked}")
    agent_name = asked or owner or (console_agent() if chat and source == "console" else "")
    # A conversation may be with an agent that was switched off since.
    agent_name = agent_named(agent_name or default_agent())
    agent = AGENTS[agent_name]
    # The console's message is for the conversation it was written in, whatever is open by
    # the time its turn comes. None while the first turn of a new one still runs: which
    # conversation that is gets settled when this one starts.
    if chat and source == "console" and not resume:
        resume = current_session(agent_name)
        # A CLI deletes old conversations by itself, and the message would only fail.
        if resume and not agent.has_session(resume):
            set_current_session(None, agent_name)
            resume = None

    model = str(payload.get("model") or agent.DEFAULT_MODEL)
    if not SAFE_MODEL.fullmatch(model):
        raise ApiError(400, f"unsafe model name: {model!r}")

    effort = str(payload.get("effort") or agent.DEFAULT_EFFORT)
    if effort and effort not in agent.EFFORTS:
        raise ApiError(400, f"effort must be one of {', '.join(agent.EFFORTS)}")

    mode = str(payload.get("permission_mode") or agent.DEFAULT_PERMISSION_MODE)
    mode = agent.PERMISSION_ALIASES.get(mode, mode)
    if mode not in agent.PERMISSION_MODES:
        raise ApiError(400, f"permission_mode must be one of {', '.join(agent.PERMISSION_MODES)}")

    command = payload.get("command")
    # Typed as a prompt it means the same, and not every CLI takes it as one.
    if command is None and prompt == "/compact":
        command = "compact"
    if command is not None and command not in agent.COMMANDS:
        known = ", ".join(agent.COMMANDS) or "none"
        raise ApiError(400, f"{agent.NAME} has no command {command!r}; it has {known}")

    # What to call the conversation this turn creates, applied as soon as the CLI says
    # which conversation that is. Every conversation a skill opens is otherwise listed
    # under the skill's own first lines, identical for all of them, so a caller that runs
    # one has nothing to tell its own conversations apart by. Collapsed to one line here,
    # since it is written into a JSONL record further on.
    title = re.sub(r"\s+", " ", str(payload.get("title") or "")).strip()[:120] or None

    # A turn that only has to talk: no tools, no skills, no MCP servers. A CLI's own
    # prompt is mostly the description of what it can do, and a question to a voice
    # assistant needs none of it — dropping it cuts the input by an order of magnitude and
    # the wait by seconds.
    lean = payload.get("lean", False)
    if not isinstance(lean, bool):
        raise ApiError(400, "lean must be true or false")
    # In place of the CLI's own system prompt. Not kept with the conversation: a caller
    # resuming one sends it again on every turn, the way the CLI itself takes it.
    system_prompt = payload.get("system_prompt")
    if system_prompt is not None and (
        not isinstance(system_prompt, str) or not system_prompt.strip()
    ):
        raise ApiError(400, "system_prompt must be a non-empty string")
    if system_prompt is not None and len(system_prompt) > MAX_SYSTEM_PROMPT_CHARS:
        raise ApiError(413, f"system_prompt is over {MAX_SYSTEM_PROMPT_CHARS} characters")
    # The built-in tools the turn has, in place of all of them: a lean voice turn that may
    # still search the web. Named here, a tool is also allowed without asking, so it works
    # under dontAsk as well.
    tools = payload.get("tools")
    if tools is not None and (
        not isinstance(tools, list)
        or len(tools) > 50
        or not all(isinstance(tool, str) and TOOL_NAME.fullmatch(tool) for tool in tools)
    ):
        raise ApiError(400, "tools must be a list of tool names")
    # Asked again before refusing: "missing" may be an answer from before the install.
    if not (agent.installed_version() or agent.installed_version(force=True)):
        raise ApiError(503, NOT_INSTALLED.format(agent.NAME), code="not_installed")
    # Only an effort that was asked for: the one in the options may not suit every model.
    asked = {"tools": tools, "model": model, "effort": payload.get("effort")}
    agent.check_job({**asked, "lean": payload.get("lean")})

    prune_jobs()

    job_id = uuid.uuid4().hex[:12]
    folder = JOBS_DIR / job_id
    folder.mkdir(parents=True)
    agent.ACCOUNT.give(folder)
    with agent.ACCOUNT.acting():
        (folder / "in").mkdir()

    # A prompt is written before the job exists, so a caller that needs to name the
    # job's own directory — "the uploads are in there, put the archive next to them" —
    # has nothing to name it with. These two stand in for it.
    prompt = in_its_place(prompt, job_id)

    job = {
        "id": job_id,
        "status": "created",
        "agent": agent_name,
        "prompt": prompt,
        "model": model,
        "effort": effort or None,
        "permission_mode": mode,
        "chat": chat,
        "source": source,
        "request_id": payload.get("request_id"),
        "command": command,
        "title": title,
        "resumed_from": resume,
        "messages": [],
        "lean": lean,
        "system_prompt": system_prompt,
        "tools": tools,
        "session_id": None,
        "context": None,
        "created_at": now(),
        "started_at": None,
        "finished_at": None,
        "exit_code": None,
        "result": None,
        "error": None,
        "code": None,
        "cancelled": False,
    }
    write_job(job)

    if payload.get("start"):
        try:
            return start_job(job_id)
        except ApiError:
            # The job existed only to be started. Left behind at `created` it would sit in
            # the console's queue for good — nothing prunes a job that never ran, and a
            # caller cannot delete one either.
            drop_job(job_id)
            raise
    return job


def start_job(job_id: str) -> dict:
    agent_named(agent_of(read_job(job_id)))
    if GUARD_LIMITS:
        usage = usage_for_start(agent_of(read_job(job_id)))
        worst = usage.get("worst") if usage.get("available") else None
        # Refused rather than held: a caller that asked at a bad moment should hear so at
        # once and decide for itself. A reading that cannot be had lets the turn through.
        if worst and not usage.get("enough", True):
            resets_at = worst.get("resets_at")
            back = when_for_people(resets_at)
            raise ApiError(
                429,
                f"the plan's {worst['kind']} allowance is {worst['percent']}% used, over "
                f"the {worst['threshold']}% this add-on is set to stop at"
                + (f"; it resets {back}" if back else ""),
                code="limits",
                window=worst["kind"],
                resets_at=resets_at,
            )
    # One lock across read-check-write: without it two concurrent starts both saw
    # "created" and the job was enqueued — and run — twice.
    with JOB_LOCK:
        job = read_job(job_id)
        if job["status"] != "created":
            raise ApiError(409, f"job is already {job['status']}")
        job["status"] = "queued"
        write_job(job)
    with SLOTS:
        PENDING.append(job_id)
        SLOTS.notify_all()
    return job


def start_turn(
    agent: Agent, workdir: Path, bookkeeping: Path, argv: list, waiting: ready.Waiting | None
) -> subprocess.Popen:
    if waiting is not None:
        ready.hand_over(waiting, bookkeeping)
        return waiting.process
    # Only opened as the agent, not started so: what follows is for the server to do.
    with agent.ACCOUNT.acting():
        stderr = open(bookkeeping / "agent.log", "wb")  # noqa: SIM115 - closed just below
        stream = open(bookkeeping / "stream.jsonl", "wb")  # noqa: SIM115
    with stderr, stream, agent.SPAWN_LOCK:
        return subprocess.Popen(  # noqa: S603 - fixed argv, no shell
            argv,
            cwd=workdir,
            stdin=subprocess.PIPE,
            stdout=stream,
            stderr=stderr,
            start_new_session=True,
            **agent.ACCOUNT.spawn(),
        )


def feed(stdin: IO[bytes], prompt: bytes, mail: "queue.SimpleQueue[bytes | None]") -> None:
    """Hand the prompt over, and whatever is said after it. A CLI that ends without reading
    it says why in its output."""
    with contextlib.suppress(OSError), stdin:
        line: bytes | None = prompt
        while line is not None:
            stdin.write(line)
            stdin.flush()
            line = mail.get()


def listen(turn: Turn, process: subprocess.Popen, log: IO[bytes]) -> None:
    """Follow the output until every message has been read and answered, then hang up."""
    agent = AGENTS[turn.agent]
    rest = b""
    with log:
        while True:
            over = process.poll() is not None
            chunk = log.read()
            *lines, rest = (rest + chunk).split(b"\n")
            for line in lines:
                sign = agent.message_sign(line)
                if sign:
                    turn.heard.add(sign)
                elif sign == "" and turn.hang_up():
                    return
            if over:
                return
            if not chunk:
                time.sleep(0.05)


def run_turn(
    workdir: Path,
    bookkeeping: Path,
    argv: list,
    prompt: str,
    stream_session: Callable[[Path], str | None],
    on_session: Callable[[str], None] | None = None,
    turn: Turn | None = None,
    waiting: ready.Waiting | None = None,
) -> int:
    """Run the CLI, streaming its output to a file as it arrives.

    `turn` is where the process is published while it runs, so it can be frozen or
    stopped from another thread.

    `workdir` is the CLI's working directory, which is what scopes its session
    history; `bookkeeping` is where this add-on keeps its own files, so a shared
    chat directory does not collect one log per turn.

    `on_session` is called once, with the session id, the moment the CLI names the
    conversation it is working in — which is seconds in, and not at the end.

    stdout goes straight to `stream.jsonl` rather than through a pipe, so the file
    grows while the turn runs and the reply can be read as it is produced. No
    reader thread is needed for that; the kernel does the writing.

    start_new_session makes the child a process-group leader, so a timeout or a
    cancellation can take its subagents with it. subprocess.run only SIGKILLs the
    direct child, which left subagents running for the rest of the container's life.

    `waiting` is a process started ahead with this very command line, used in place of a new one.
    """
    turn = turn or Turn()
    agent = AGENTS[turn.agent]
    written = prompt.encode()
    listener: threading.Thread | None = None
    process = start_turn(agent, workdir, bookkeeping, argv, waiting)
    turn.proc = process
    try:
        # Cancelled while there was no process to stop yet.
        if turn.job_id in CANCELLED:
            kill_tree(process, signal.SIGKILL)
        # On a thread of its own: a prompt longer than the pipe holds waits for the CLI to
        # read it, and the timeout below has to count meanwhile.
        if process.stdin is not None:
            args = (process.stdin, written, turn.mail)
            threading.Thread(target=feed, args=args, daemon=True).start()
        if turn.open:
            with agent.ACCOUNT.acting():
                log = open(bookkeeping / "stream.jsonl", "rb")  # noqa: SIM115 - closed by listen
            listener = threading.Thread(target=listen, args=(turn, process, log), daemon=True)
            listener.start()
        else:
            turn.hang_up()
        # Waited for a second at a time rather than in one call, so that a frozen
        # run does not burn its own timeout while it is frozen.
        deadline = time.monotonic() + TIMEOUT_SEC
        while True:
            try:
                returncode = process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
            else:
                if listener:
                    listener.join(timeout=10)
                return returncode
            # Asked for every second until it can be answered, which is the first
            # line the CLI writes; after that there is nothing left to look for.
            if on_session is not None:
                session = stream_session(bookkeeping)
                if session:
                    on_session(session)
                    on_session = None
            if turn.paused_at is not None:
                deadline += 1
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(argv, TIMEOUT_SEC)
    finally:
        # Out of time, or something here failed: either way nobody is left to look after it.
        if process.poll() is None:
            kill_tree(process, signal.SIGKILL)
            process.wait()
        turn.hang_up(whatever=True)
        turn.proc = None
        turn.paused_at = None


def kill_tree(process: subprocess.Popen, sig: int) -> None:
    """Signal the whole process group; the CLI's subagents are in it."""
    try:
        os.killpg(process.pid, sig)
    except OSError:
        # Nothing left to signal is the outcome we wanted anyway.
        with contextlib.suppress(OSError):
            process.send_signal(sig)


def run_job(job_id: str) -> None:
    bookkeeping = JOBS_DIR / job_id
    turn = turn_of(job_id) or Turn(job_id=job_id)
    # One lock with add_message: what was said before this is in the record, and what is said
    # after it goes to the turn.
    with JOB_LOCK:
        job = read_job(job_id)
        job["status"] = "running"
        job["started_at"] = now()
        write_job(job)
        speaker = AGENTS[agent_of(job)]
        turn.open = speaker.takes_messages(job)
        for message in job.get("messages") or []:
            turn.say(message["id"], speaker.message_line(message["text"], message["id"]))
    # Chat turns all share one directory so that --resume finds the conversation;
    # a one-off job gets its own, which is also where its outputs land.
    name = agent_of(job)
    agent = AGENTS[name]
    workdir = agent.ACCOUNT.chat_dir if job.get("chat") else bookkeeping
    # Still open only for a message sent before the conversation had an id: it continues
    # the one the previous turn created.
    #
    # Only for the console's own turns: another caller that did not name a
    # conversation gets a new one rather than joining whatever this window happens to
    # be showing. Without that, a bot's first message landed in the middle of
    # somebody's chat.
    resume = job.get("resumed_from") or (current_session(name) if is_consoles(job) else None)
    if resume:
        job["resumed_from"] = resume

    named = False

    def publish(session: str) -> None:
        """Write down which conversation this turn is in, and name it if it is new.

        Called from inside the run, as soon as the CLI says which conversation that is:
        everything that has to survive the turn — a caller carrying the work on after a
        restart, the name the conversation is listed under — needed this hours before the
        turn ends. Written both to the record in hand, which is what the end of this
        function saves, and through the lock, which is what a caller polling the job
        reads.

        Safe to call again, and called again when the turn ends: the id is written once,
        and so is the name — but the name can only be written once there is a transcript
        to write it into, and the CLI names the conversation a moment before it opens one.
        """
        nonlocal named
        if job.get("session_id") != session:
            job["session_id"] = session
            # Before anybody can read the id and carry the conversation on beside this turn.
            with SLOTS:
                turn.lanes.add(session)
                LANES.add(session)
            update_job(job_id, session_id=session)
            with CALLERS_LOCK:
                known = read_json(CALLERS_PATH) or {}
                note_caller_session(job, known)
                write_json(CALLERS_PATH, known)
        # Only a conversation this turn opened. One that was resumed has a name already —
        # its own, or one its caller gave it when it was new.
        if job.get("title") and not job.get("resumed_from") and not named:
            named = agent.set_session_title(session, job["title"])

    try:
        # Asked again before refusing: "missing" may be an answer from before the install.
        if not (agent.installed_version() or agent.installed_version(force=True)):
            raise ApiError(503, NOT_INSTALLED.format(agent.NAME), code="not_installed")
        argv, stdin = agent.turn(job, workdir, resume)
        # One that waits is in the chat's folder, and any other turn has its own.
        waiting = ready.take(name, argv, resume) if agent.can_wait(job) else None
        job["started_ahead"] = waiting is not None
        returncode = run_turn(
            workdir,
            bookkeeping,
            argv,
            stdin,
            agent.stream_session,
            publish,
            turn,
            waiting,
        )
        job["exit_code"] = returncode

        # The CLI reports failures in its output rather than on stderr: a run with
        # no credentials exits 1 with an empty stderr and a result record carrying
        # {"is_error": true, "result": "Not logged in · Please run /login"}.
        payload = agent.stream_result(bookkeeping)
        message = payload.get("result") if isinstance(payload, dict) else None
        if not message:
            message = agent.stream_text(bookkeeping) or None

        cancelled = job_id in CANCELLED
        failed = (
            cancelled or returncode != 0 or (isinstance(payload, dict) and payload.get("is_error"))
        )
        # Somebody was told it had been passed on, so it may not go missing in silence.
        unheard = not failed and turn.unheard()

        if cancelled:
            job["status"] = "failed"
            job["error"] = "stopped"
            job["cancelled"] = True
            # Whatever had been said before the stop is worth keeping.
            job["result"] = (agent.stream_text(bookkeeping) or "")[:MAX_RESULT_CHARS] or None
        elif failed:
            job["status"] = "failed"
            with agent.ACCOUNT.acting():
                stderr_text = (bookkeeping / "agent.log").read_text(errors="replace").strip()
            job["error"] = (message or stderr_text or "the CLI failed without a message")[
                -MAX_ERROR_CHARS:
            ]
            # Only now: Claude Code may well work without a sign-in of its own, on an API key.
            if not agent.signed_in(force=True):
                job["code"] = "not_signed_in"
        else:
            job["status"] = "failed" if unheard else "done"
            if unheard:
                job["error"] = "it ended before it had read every message sent to it"
            job["result"] = (message or "")[:MAX_RESULT_CHARS] or None

        if isinstance(payload, dict):
            # What it wanted to do and was not let: a turn can end well and still have done
            # less than it was asked for.
            job["refused"] = payload.get("refused") or []
            session = payload.get("session_id")
            if isinstance(session, str) and SESSION_ID.fullmatch(session):
                # Ordinarily this happened while the turn ran. A turn short enough to
                # finish inside the first second is written down here instead, and so is
                # one whose transcript did not exist yet when it was first tried.
                publish(session)
            job["context"] = agent.context_of(payload, bookkeeping)
    except subprocess.TimeoutExpired:
        job["status"] = "failed"
        job["error"] = f"timed out after {TIMEOUT_SEC}s"
        job["result"] = (agent.stream_text(bookkeeping) or "")[:MAX_RESULT_CHARS] or None
    except Exception as exc:  # noqa: BLE001 - reported to the caller instead
        job["status"] = "failed"
        job["error"] = exc.message if isinstance(exc, ApiError) else f"{type(exc).__name__}: {exc}"
        job["code"] = exc.details.get("code") if isinstance(exc, ApiError) else None

    turn.hang_up(whatever=True)
    with contextlib.suppress(OSError):
        agent.after_turn(job, workdir)
    # A chat turn defines which conversation the next one continues, including the first turn,
    # which had nothing to resume, and one that was stopped or ran out of time.
    #
    # Unless the conversation was left while the turn was in flight: pressing New chat, or
    # opening another conversation, used to be undone the moment the running turn finished and
    # pointed the chat back at itself. Comparing against what this turn was continuing is what
    # tells the two apart. And only the console's own turns move the console on: a bot holding
    # its own conversation through the API does not decide what this window is looking at.
    session = job.get("session_id")
    if (
        session
        and is_consoles(job)
        and agent.has_session(session)
        and not turn.left
        and current_session(name) == job.get("resumed_from")
    ):
        set_current_session(session, name)
    CANCELLED.discard(job_id)
    job["finished_at"] = now()
    # Whatever the guard wrote while this ran belonged to a turn that is now over.
    for key in ("paused_at", "paused_reason", "resumes_at", "limit_override"):
        job.pop(key, None)
    # Under the lock, and last: the guard may have written to this record while the turn
    # ran, and whichever of the two writes second must not undo the other's decision.
    ready.note(job, job.get("session_id") if job["status"] == "done" else None)
    with JOB_LOCK:
        job["messages"] = messages_of(read_job(job_id), turn)
        write_job(job)
    print(f"[api] job {job_id} {job['status']}", flush=True)


def take_next_job() -> tuple[str, set[str]] | None:
    """The oldest waiting job that may start now, claimed — or None. Call under SLOTS.

    Not while an update holds its agent's binary, and not past MAX_PARALLEL. A job whose
    conversation already has a turn running is passed over for now, and so is every later
    job of that conversation: oldest first within a lane is what keeps a conversation in
    order, and passing over it is what lets every other lane carry on meanwhile.
    """
    if len(RUNNING) >= MAX_PARALLEL:
        return None
    held = set(LANES)
    for job_id in list(PENDING):
        state = read_json(record_path(job_id)) or {}
        # It may have been stopped, or deleted, while it waited.
        if state.get("status") != "queued":
            PENDING.remove(job_id)
            continue
        lanes = lanes_of(state)
        if lanes & held or CLI_LOCKS[agent_of(state)].locked():
            held |= lanes
            continue
        PENDING.remove(job_id)
        LANES.update(lanes)
        RUNNING[job_id] = turn = Turn(agent_of(state), job_id)
        turn.lanes = lanes
        return job_id, lanes
    return None


def worker() -> None:
    """One of MAX_PARALLEL: takes the next job that may start, runs it, and looks again."""
    while True:
        with SLOTS:
            claimed = take_next_job()
            while claimed is None:
                SLOTS.wait()
                claimed = take_next_job()
        job_id, lanes = claimed
        try:
            run_job(job_id)
        except Exception as exc:  # noqa: BLE001 - a bad job must not kill the worker
            print(f"[api] job {job_id} crashed: {exc}", flush=True)
        finally:
            with SLOTS:
                RUNNING.pop(job_id, None)
                LANES.difference_update(lanes)
                SLOTS.notify_all()


# The moment between a job being marked "running" and its CLI existing: the worker writes
# the status, then opens its files and spawns. Usually milliseconds — but the spawn waits on
# the credentials lock, so a renewal in flight can stretch it. A caller that reads the status
# and acts on it at once was told the turn could not be frozen, and the tests hit it about
# one run in two, always in a different test.
SPAWN_GRACE_SEC = 5.0


def process_of_the_running_turn(job_id: str) -> "subprocess.Popen | None":
    """The CLI of a turn in flight, waiting out the moment before it exists."""
    deadline = time.monotonic() + SPAWN_GRACE_SEC
    turn = turn_of(job_id)
    while turn is not None and turn.proc is None and time.monotonic() < deadline:
        time.sleep(0.02)
        turn = turn_of(job_id)
    return turn.proc if turn is not None else None


def freeze_job(
    job_id: str,
    freeze: bool,
    *,
    by_guard: bool = False,
    reason: str | None = None,
    until: str | None = None,
) -> dict:
    """Stop the turn where it stands, or let it carry on.

    A frozen turn is not a stopped turn: nothing is lost and nothing more is spent,
    which is the point — a run that has already paid for its thinking should not have
    to pay again because a limit is about to be reached. The whole process group is
    signalled, so the subagents freeze with it.
    """
    job = read_job(job_id)
    process = process_of_the_running_turn(job_id)
    turn = turn_of(job_id)
    if turn is None or process is None:
        raise ApiError(409, f"job is {job.get('status')}; only a running turn can be frozen")

    if freeze:
        if turn.paused_at is not None:
            return {**job, "paused": True, "changed": False}
        if process.poll() is not None:
            # It finished between the decision and here; there is nothing to stop, and
            # saying otherwise would leave a pause on a turn that is already over.
            raise ApiError(409, "the turn finished; there is nothing to freeze")
        kill_tree(process, signal.SIGSTOP)
        turn.paused_at = time.monotonic()
        job = update_job(job_id, paused_at=now(), paused_reason=reason, resumes_at=until)
        print(f"[api] job {job_id} frozen", flush=True)
        return {**job, "paused": True, "changed": True}

    if turn.paused_at is None:
        return {**job, "paused": False, "changed": False}
    kill_tree(process, signal.SIGCONT)
    turn.paused_at = None
    # Let go by hand against the guard's advice: it does not get to overrule that.
    by_hand = not by_guard and job.get("paused_reason") == "limits"
    job = update_job(
        job_id,
        paused_at=None,
        resumes_at=None,
        paused_reason=None,
        **({"limit_override": True} if by_hand else {}),
    )
    print(f"[api] job {job_id} carrying on", flush=True)
    return {**job, "paused": False, "changed": True}


# How the allowance is watched while a turn runs. Rarely when there is room, closely when
# the wall is near: a reading costs a request to Anthropic, and asking every minute for
# half an hour is both wasteful and rude. Far from the threshold the answer cannot change
# fast enough to matter; near it, it can.
WATCH_STEPS = ((20, 15 * 60), (5, 5 * 60), (0, 2 * 60))
WATCH_IDLE_SEC = 30
# After a window resets, a moment's grace before trusting it.
THAW_GRACE_SEC = 5 * 60


def watch_interval(worst: dict | None) -> int:
    """How long to wait before reading the allowance again.

    Measured in room left to the window's own figure, not in per cent used: with the two
    windows set apart, 70% means "plenty" for one and "about to stop" for the other.

    Never sooner than the reading is allowed to be taken: the closest step of the ladder is
    a floor on attention, not a licence to ask more often than the setting says.
    """
    room = worst["threshold"] - worst["percent"] if worst else float("inf")
    wait = next((wait for edge, wait in WATCH_STEPS if room > edge), WATCH_STEPS[-1][1])
    return max(wait, USAGE_TTL_SEC)


# A pause is worth it for a window that comes back within the working day; a weekly
# window that resets in six days is not something to hold a frozen process — and the whole
# add-on with it — through. Past this, the turn is left to run into the wall, where the
# conversation survives and can be carried on later.
MAX_HOLD_SEC = 6 * 60 * 60


def thaw_after_limits(job_id: str, why: str) -> dict:
    thawed = freeze_job(job_id, False, by_guard=True)
    print(f"[api] job {job_id} carrying on: {why}", flush=True)
    return thawed


def due_back(job: dict) -> bool:
    """Whether the window a frozen turn is waiting for should be back by now."""
    when = parse_when(job.get("resumes_at"))
    if when is None:
        return False
    return datetime.now(UTC) >= when + timedelta(seconds=THAW_GRACE_SEC)


def hold_for_limits(job_id: str) -> dict | None:
    """Freeze a running turn if the allowance has run out, or let it go once it is back.

    The add-on does this itself rather than leaving it to whoever drives it: it owns the
    process, so it is the only one that can stop the CLI and its subagents the moment the
    wall appears — and it happens whether or not anybody is watching, which is exactly
    what went wrong when nobody was.
    """
    job = read_job(job_id)
    usage = read_usage(agent_of(job))
    worst = usage.get("worst") if usage.get("available") else None
    if job.get("limit_override"):
        return None

    paused = is_paused(job_id)
    frozen_for_limits = paused and job.get("paused_reason") == "limits"
    # A reading that cannot be had is not a reason to stop working — and it is not a reason
    # to keep a turn stopped either. Failing open on the way in and closed on the way out
    # would leave a frozen turn frozen for good the moment the endpoint went quiet.
    if not worst:
        if frozen_for_limits and due_back(job):
            return thaw_after_limits(job_id, "the window was due back and cannot be read")
        return None

    if not usage.get("enough", True):
        if paused:
            return None
        when = parse_when(worst.get("resets_at"))
        if when and when - datetime.now(UTC) > timedelta(seconds=MAX_HOLD_SEC):
            print(
                f"[api] job {job_id} left to run on: the {worst['kind']} window is at "
                f"{worst['percent']}% but does not reset until {worst.get('resets_at')}",
                flush=True,
            )
            return None
        frozen = freeze_job(
            job_id, True, by_guard=True, reason="limits", until=worst.get("resets_at")
        )
        print(
            f"[api] job {job_id} frozen: {worst['kind']} window at {worst['percent']}%"
            f" of {worst['threshold']}%, back at {worst.get('resets_at')}",
            flush=True,
        )
        return frozen

    if frozen_for_limits:
        return thaw_after_limits(job_id, f"{worst['percent']}% used")
    return None


def limit_watch_once() -> float:
    """One look at the allowance, and how long to wait before the next one."""
    for name in enabled_agents():
        try:
            AGENTS[name].keep_the_sign_in_warm()
        except Exception as exc:  # noqa: BLE001 - the watcher must outlive any one renewal
            print(f"[api] keeping the sign-in: {type(exc).__name__}: {exc}", flush=True)
    running = turns_running()
    if not GUARD_LIMITS or not running:
        return WATCH_IDLE_SEC
    # One allowance for all the turns of an agent: the reading is cached, and only the first
    # of them asks for it. The closest look any of them needs is the one that is taken.
    waits = [watch_interval(None)]
    for job_id in running:
        try:
            hold_for_limits(job_id)
            waits.append(watch_interval(read_usage(agent_of(read_job(job_id))).get("worst")))
        except Exception as exc:  # noqa: BLE001 - the watcher must outlive any one reading
            print(f"[api] limit watch: {type(exc).__name__}: {exc}", flush=True)
    # While frozen, look again once the window is due back rather than on the ladder.
    if any(is_paused(job_id) for job_id in running):
        return THAW_GRACE_SEC
    return min(waits)


def limit_watch() -> None:
    """The loop behind limit_watch_once, on its own thread."""
    while True:
        wait = limit_watch_once()
        watching = turns_running()
        slept = 0.0
        # Broken up so a turn ending is noticed at once rather than a quarter of an hour
        # later, and so a fresh turn is looked at when it starts rather than inherited.
        while slept < wait and watching == turns_running():
            time.sleep(min(WATCH_IDLE_SEC, wait - slept))
            slept += WATCH_IDLE_SEC


def messages_of(job: dict, turn: Turn | None) -> list[dict]:
    """What was said to it after the prompt, and whether the agent has read it."""
    heard = turn.heard if turn else set()
    return [
        {**message, "heard": message["heard"] or message["id"] in heard}
        for message in job.get("messages") or []
    ]


def add_message(job_id: str, text) -> dict:
    """Say something more to a job that has not ended. What is accepted here is answered."""
    if not isinstance(text, str) or not text.strip():
        raise ApiError(400, "'text' is required")
    if len(text) > MAX_MESSAGE_CHARS:
        raise ApiError(413, f"a message must be under {MAX_MESSAGE_CHARS} characters")
    with JOB_LOCK:
        job = read_job(job_id)
        agent = AGENTS[agent_of(job)]
        status = job.get("status")
        if status in TERMINAL_STATUSES or job_id in CANCELLED:
            raise ApiError(409, "the job has ended or is being stopped", code="not_running")
        if not agent.takes_messages(job):
            raise ApiError(
                409, f"{agent.NAME} cannot be told more during this job", code="not_supported"
            )
        message: dict[str, Any] = {
            "id": str(uuid.uuid4()),
            "text": in_its_place(text.strip(), job_id),
            "at": now(),
            "heard": False,
        }
        if status == "running":
            # Without SLOTS, which cancel_job holds while it waits for JOB_LOCK.
            turn = RUNNING.get(job_id)
            line = agent.message_line(message["text"], message["id"])
            if turn is None or not turn.say(message["id"], line):
                raise ApiError(409, "the job is just ending", code="not_running")
        job["messages"] = [*(job.get("messages") or []), message]
        write_job(job)
    return {"job": job_id, "status": status, "message": message}


def say_in_chat(payload: dict) -> dict | None:
    """The console's message, said to the turn it is watching if that one can still take it.

    None when it has to be a turn of its own: nothing runs, something else waits already, or it
    is to be answered by another model or in another mode.
    """
    if set(payload) - {"prompt", "agent", "model", "effort", "permission_mode", "chat", "start"}:
        return None
    name = agent_named(payload.get("agent") or console_agent())
    agent = AGENTS[name]
    waiting = [
        job
        for job in list_jobs()
        if is_consoles(job) and agent_of(job) == name and job.get("status") not in TERMINAL_STATUSES
    ]
    if len(waiting) != 1 or waiting[0]["status"] != "running":
        return None
    job = waiting[0]
    turn = turn_of(job["id"])
    if turn is None or turn.left:
        return None
    mode = payload.get("permission_mode") or agent.DEFAULT_PERMISSION_MODE
    asked = (
        payload.get("model") or agent.DEFAULT_MODEL,
        payload.get("effort") or agent.DEFAULT_EFFORT or None,
        agent.PERMISSION_ALIASES.get(mode, mode),
    )
    if (
        asked != (job["model"], job["effort"], job["permission_mode"])
        or current_session(name) != job.get("resumed_from")
        or str(payload.get("prompt") or "").strip() == "/compact"
    ):
        return None
    try:
        add_message(job["id"], payload.get("prompt"))
    except ApiError:
        return None
    return read_job(job["id"])


def cancel_job(job_id: str) -> dict:
    """Stop a turn, whether it is running or still waiting its turn."""
    job = read_job(job_id)
    if job.get("status") in TERMINAL_STATUSES:
        raise ApiError(409, f"job is already {job['status']}")

    with SLOTS:
        # Still waiting: taken out of the line and marked terminal, both under the lock a
        # worker claims a job under, so it cannot be started halfway through being stopped.
        if job_id not in RUNNING:
            if job_id in PENDING:
                PENDING.remove(job_id)
            with JOB_LOCK:
                job = read_job(job_id)
                # It may have ended since it was looked at above.
                if job["status"] in TERMINAL_STATUSES:
                    raise ApiError(409, f"job is already {job['status']}")
                job["status"] = "failed"
                job["error"] = "stopped before it started"
                job["cancelled"] = True
                job["finished_at"] = now()
                write_job(job)
            print(f"[api] job {job_id} dropped from the queue", flush=True)
            return job

    CANCELLED.add(job_id)
    # The same wait as a freeze: a turn cancelled in the moment before its CLI exists used
    # to be left running, with nothing to signal.
    process = process_of_the_running_turn(job_id)
    turn = turn_of(job_id)
    if process is None or turn is None:
        return read_job(job_id)

    # A frozen process would not act on the stop until it was let go, so it is let go
    # first and then asked to end.
    if turn.paused_at is not None:
        kill_tree(process, signal.SIGCONT)
        turn.paused_at = None

    # SIGTERM is what the CLI documents for an abort: it ends the turn, stops any
    # Bash it started, and runs SessionEnd hooks.
    kill_tree(process, signal.SIGTERM)
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        kill_tree(process, signal.SIGKILL)
    print(f"[api] job {job_id} stopped", flush=True)

    # The worker writes the outcome a moment later; without this wait the caller
    # would be told the job is still running, having just stopped it.
    for _ in range(30):
        job = read_job(job_id)
        if job.get("status") in TERMINAL_STATUSES:
            return job
        time.sleep(0.1)
    return read_job(job_id)


def reconcile_interrupted_jobs() -> None:
    """A restart mid-run leaves 'running' behind; that job is not coming back."""
    for job in list_jobs():
        if job.get("status") in {"running", "queued"}:
            job["status"] = "failed"
            job["error"] = "the add-on restarted while this job was in flight"
            for key in ("paused_at", "paused_reason", "resumes_at", "limit_override"):
                job.pop(key, None)
            job["finished_at"] = now()
            try:
                write_job(job)
            except (OSError, ApiError):
                continue


# --------------------------------------------------------------------------- #
# updating the CLI
# --------------------------------------------------------------------------- #

USAGE_CACHE: dict[str, dict[str, Any]] = {
    name: {"checked_at": float("-inf"), "value": None} for name in AGENTS
}
USAGE_BACKOFF: dict[str, float] = dict.fromkeys(AGENTS, 0.0)
# One reading at a time for each agent: whoever comes meanwhile gets that one's answer.
USAGE_LOCKS = {name: threading.Lock() for name in AGENTS}


def usage_for_start(agent: str) -> dict:
    """The allowance as last read, renewed behind the caller's back once it is old.

    A reading takes seconds, which a short question would spend waiting. Only a reading that
    says stop is worth waiting for a newer one. At worst one turn slips past the limit, and
    the guard looks at every running turn anyway.
    """
    last = USAGE_CACHE[agent]["value"]
    if last is None or not last.get("enough", True):
        return read_usage(agent)
    if cached_usage(agent) is None:
        threading.Thread(target=read_usage, args=(agent,), daemon=True).start()
    return last


def cached_usage(agent: str, force: bool = False) -> dict | None:
    """The last reading, while it is too early for another."""
    cache = USAGE_CACHE[agent]
    waiting = USAGE_BACKOFF[agent] - time.monotonic()
    fresh = time.monotonic() - cache["checked_at"] < USAGE_TTL_SEC
    return cache["value"] if waiting > 0 or (not force and fresh) else None


def read_usage(agent: str, force: bool = False) -> dict:
    """How much of the plan's allowance is gone.

    Best-effort by design: a missing sign-in, an expired token, a changed endpoint or one
    refusing to answer this often all report `available: false`, because the point of this
    is to let a caller hold back before a long run — not to become a new way for runs to
    fail.
    """
    cached = cached_usage(agent, force)
    if cached is not None:
        return cached
    with USAGE_LOCKS[agent]:
        return cached_usage(agent, force) or renew_usage(agent)


def renew_usage(agent: str) -> dict:
    cache = USAGE_CACHE[agent]
    answer: dict[str, Any] = {
        "available": False,
        "agent": agent,
        "checked_at": now(),
        "thresholds": {"session": SESSION_THRESHOLD, "week": WEEK_THRESHOLD},
        "acting": GUARD_LIMITS,
        "check_every": USAGE_TTL_SEC,
        "timezone": addon_timezone(),
    }
    found = AGENTS[agent].read_windows()
    # Each window carries the figure it is judged against, so nothing downstream has to
    # know which figure belongs to which window — or keep a copy of either. Which windows
    # there are is the agent's business: Antigravity has only a week.
    read = {
        kind: {**found[kind], "threshold": threshold} if found.get(kind) else None
        for kind, threshold in (("session", SESSION_THRESHOLD), ("week", WEEK_THRESHOLD))
    }
    windows = [{"kind": kind, **window} for kind, window in read.items() if window]
    if not windows:
        answer["reason"] = found.get("reason") or "no windows reported"
        if found.get("code"):
            answer["code"] = found["code"]
        if "balance" in found:
            answer["balance"] = found["balance"]
        if found.get("wait"):
            USAGE_BACKOFF[agent] = time.monotonic() + found["wait"]
            answer["retry_at"] = (datetime.now(UTC) + timedelta(seconds=found["wait"])).isoformat()
        if answer["reason"] != NOT_SIGNED_IN:
            cache.update(checked_at=time.monotonic(), value=answer)
        return answer

    # The one that will stop a run first — which is the one with the least room left to its
    # own figure, not the fuller one: a week at 70% of a 75% limit bites before a session at
    # 80% of 95%.
    worst = min(windows, key=lambda w: w["threshold"] - w["percent"])
    USAGE_BACKOFF[agent] = 0.0
    answer |= {
        "available": True,
        **read,
        "worst": worst,
        # The answer to the only question a caller has: may work start, or carry on? Each
        # window is judged against its own figure, and one over is enough to stop.
        "enough": all(window["percent"] < window["threshold"] for window in windows),
    }
    cache.update(checked_at=time.monotonic(), value=answer)
    return answer


def update_state_path(agent: str) -> Path:
    return DATA / f"update-{agent}.json"


def read_update_state(agent: str) -> dict:
    """Update progress lives on disk, so a reloaded page still sees a run underway."""
    return read_json(update_state_path(agent), {"status": "idle"}) or {"status": "idle"}


def reconcile_interrupted_updates() -> None:
    """A restart mid-install leaves 'running' behind; that run is not coming back."""
    for agent in AGENTS:
        state = read_update_state(agent)
        if state.get("status") == "running":
            state.update(
                status="interrupted",
                finished_at=now(),
                error="the add-on restarted while the update was running",
            )
            write_json(update_state_path(agent), state)


def release_cli(agent: str) -> None:
    """Give the binary back, and wake the workers that were waiting on it."""
    with SLOTS:
        CLI_LOCKS[agent].release()
        SLOTS.notify_all()


def _run_update(agent: str, target: str, state: dict) -> None:
    """Installs or updates one agent. Owns releasing its lock."""
    cli = AGENTS[agent]
    try:
        completed = cli.install(target)
        # Without the colours an installer meant for a terminal.
        said = TERMINAL_CODES.sub("", completed.stdout + completed.stderr)
        state["output"] = said.strip()[-MAX_ERROR_CHARS:]
        if completed.returncode != 0:
            state["status"] = "failed"
            state["error"] = state["output"] or f"the installer exited {completed.returncode}"
        else:
            state["status"] = "done"
            ready.clear(agent)
            state["installed"] = cli.installed_version(force=True)
            state["changed"] = state["installed"] != state["previous"]
            cli.refresh_available()
            # Only when the binary actually moved: no point re-running this on a
            # reinstall of the same version.
            if state["changed"]:
                state["plugins"] = cli.refresh_plugins()
    except subprocess.TimeoutExpired:
        state["status"] = "failed"
        state["error"] = "the installation timed out"
    except Exception as exc:  # noqa: BLE001 - reported through the state instead
        state["status"] = "failed"
        state["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        state["finished_at"] = now()
        try:
            write_json(update_state_path(agent), state)
        finally:
            release_cli(agent)

    if state["status"] == "done":
        print(f"[api] {cli.NAME} {state['previous']} -> {state['installed']}", flush=True)
    else:
        print(f"[api] {cli.NAME} install {state['status']}: {state['error']}", flush=True)


def start_update(agent: str, target: str, wait: bool = False) -> dict:
    """Begin an update. Returns the live state at once unless `wait`."""
    cli = AGENTS[agent]
    if not cli.UPDATE_TARGET.fullmatch(target):
        raise ApiError(400, f"{cli.NAME} cannot be updated to {target!r}")
    # Under SLOTS, where a worker decides to start a turn: no turn of this agent may be
    # running, and none may start once the lock is taken — the binary must not be replaced
    # under a run.
    with SLOTS:
        if turns_running(agent) or not CLI_LOCKS[agent].acquire(blocking=False):
            raise ApiError(409, "the CLI is busy with a job or another update")

    # Written here, synchronously, so the caller and any page reload see "running"
    # immediately. Doing it in the worker meant the first poll could still read
    # the previous run's state and re-enable the button.
    state = {
        "status": "running",
        "target": target,
        "previous": cli.installed_version(),
        "installed": None,
        "started_at": now(),
        "finished_at": None,
        "changed": False,
        "error": None,
        "output": None,
    }
    # `_run_update` always releases the lock, in its own finally. So we release it
    # only while ownership has not been handed over — which covers a failing
    # write_json and a Thread.start() that cannot allocate a thread.
    handed_off = False
    try:
        write_json(update_state_path(agent), state)
        print(f"[api] {cli.NAME} install {target} started (from {state['previous']})", flush=True)
        if wait:
            handed_off = True
            _run_update(agent, target, state)
            return read_update_state(agent)
        threading.Thread(target=_run_update, args=(agent, target, state), daemon=True).start()
        handed_off = True
    finally:
        if not handed_off:
            release_cli(agent)
    return state


def auto_update_pass(agent: str) -> str:
    """One check for a newer CLI, installing it if that is what was asked for.

    Separate from the loop that calls it so that this — the part with the decisions
    in it — can be run once, and tested, rather than only as a step of something
    that sleeps for a day. Returns what it did, for the same reason.
    """
    cli = AGENTS[agent]
    try:
        wanted = cli.refresh_available()
        current = cli.installed_version(force=True)
        if current is None:
            # The image carries neither CLI, so the first start brings them whatever
            # auto_update says: without one there is nothing to keep up to date.
            print(f"[api] installing {cli.NAME}", flush=True)
            state = start_update(agent, cli.UPDATE_CHANNEL, wait=True)
            return "installed" if state["status"] == "done" else "failed"
        if not is_newer(wanted, current):
            print(f"[api] {cli.NAME} {current} is current on '{cli.UPDATE_CHANNEL}'", flush=True)
            return "current"
        if not AUTO_UPDATE:
            # Saying "is current" here would be a lie: there is a newer one, we
            # are just not installing it.
            print(f"[api] {cli.NAME} {wanted} is available; auto_update is off", flush=True)
            return "available"
        print(f"[api] auto-update {cli.NAME} {current} -> {wanted}", flush=True)
        start_update(agent, cli.UPDATE_CHANNEL, wait=True)
        return "updated"
    except ApiError as exc:
        print(f"[api] auto-update skipped: {exc.message}", flush=True)
        return "skipped"
    except Exception as exc:  # noqa: BLE001 - the check must survive anything
        print(f"[api] update check failed: {exc}", flush=True)
        return "failed"


# Set for an agent that has just been switched on, whose loop may be asleep for a day.
SWITCHED_ON = {name: threading.Event() for name in AGENTS}


def auto_update_loop(agent: str) -> None:
    """Check at start, then once a day. A busy CLI defers it to the next pass.

    One loop for each agent, so that several download at once. An install that failed is tried
    again soon: until it works there is no agent.
    """
    while True:
        SWITCHED_ON[agent].clear()
        missing = False
        if agent in enabled_agents():
            auto_update_pass(agent)
            missing = AGENTS[agent].installed_version() is None
        SWITCHED_ON[agent].wait(INSTALL_RETRY_SEC if missing else CHECK_INTERVAL_SEC)


def list_agents() -> dict:
    """Every agent there is to choose from, and how far each one that is on has got."""
    enabled = enabled_agents()
    listed = []
    for name, agent in AGENTS.items():
        on = name in enabled
        version = agent.installed_version() if on else None
        update = read_update_state(name) if on else {}
        listed.append(
            {
                "id": name,
                "name": agent.NAME,
                "about": agent.ABOUT,
                "enabled": on,
                "version": version,
                "logged_in": bool(version) and agent.signed_in(),
                "updating": update.get("status") == "running",
                "error": None if version else update.get("error"),
            }
        )
    return {"agents": listed, "chosen": bool(read_json(AGENTS_PATH, {}).get("chosen"))}


def choose_agents(wanted) -> dict:
    """Switch agents on and off. One that goes off keeps its files, sign-in and conversations."""
    known = isinstance(wanted, list) and all(name in list(AGENTS) for name in wanted)
    if not wanted or not known:
        raise ApiError(400, f"'enabled' must name at least one of {', '.join(AGENTS)}")
    with AGENTS_LOCK:
        before = enabled_agents()
        for name in before:
            if name not in wanted and has_work(name):
                raise ApiError(409, f"{AGENTS[name].NAME} is working; stop it first or wait")
        write_json(AGENTS_PATH, {"enabled": wanted, "chosen": True})
    for name in enabled_agents():
        if name in before:
            continue
        share_skills(before, name)
        # Begun here and not by the loop, so that whoever asks next sees it under way.
        if AGENTS[name].installed_version(force=True) is None:
            with contextlib.suppress(ApiError):
                start_update(name, AGENTS[name].UPDATE_CHANNEL)
        SWITCHED_ON[name].set()
    print(f"[api] agents switched on: {', '.join(enabled_agents())}", flush=True)
    return list_agents()


def has_work(agent: str) -> bool:
    unfinished = {"queued", "running"}
    return any(job["status"] in unfinished and agent_of(job) == agent for job in list_jobs())


def share_skills(owners: list[str], agent: str) -> None:
    """Give an agent the skills the others all have: one of them alone was given its own."""
    names = set.intersection(*({p.name for p in folders_of(owner)} for owner in owners))
    for name in sorted(names - {p.name for p in folders_of(agent)}):
        try:
            install_skill(archive_skill(owners[0], name), name, [agent])
        except (ApiError, OSError) as exc:
            print(f"[api] skill {name} was not copied to {agent}: {exc}", flush=True)


def skill_folders(agent: str) -> list[Path]:
    root = AGENTS[agent].SKILLS_DIR
    if not root.is_dir():
        return []
    return [p for p in sorted(root.iterdir()) if p.is_dir() and not p.name.startswith(".")]


def folders_of(agent: str) -> list[Path]:
    """Cheap: /health used to walk every file of every skill to count them."""
    with AGENTS[agent].ACCOUNT.acting():
        return skill_folders(agent)


def frontmatter_field(skill_md: Path, field: str) -> str | None:
    """One field of a SKILL.md's frontmatter.

    Deliberately not a YAML parser: only two scalar fields are ever wanted, and a
    real parser is not available in this image. The value may be a folded block
    scalar spanning several indented lines, which is common for `description`.
    """
    try:
        text = skill_md.read_text(errors="replace")
    except OSError:
        return None
    if not text.startswith("---"):
        return None
    end = text.find("\n---", 3)
    if end == -1:
        return None

    prefix = f"{field}:"
    lines = text[3:end].splitlines()
    for index, line in enumerate(lines):
        if not line.startswith(prefix):
            continue
        value = line.split(":", 1)[1].strip()
        if value in {">-", ">", "|", "|-", ""}:
            collected = []
            for following in lines[index + 1 :]:
                if following.strip() and not following.startswith((" ", "\t")):
                    break
                collected.append(following.strip())
            value = " ".join(part for part in collected if part)
        return value.strip().strip("'\"") or None
    return None


def skill_meta(path: Path) -> dict:
    """One walk, not two, and tolerant of files vanishing mid-walk."""
    files = 0
    total = 0
    for child in path.rglob("*"):
        try:
            if child.is_file():
                files += 1
                total += child.stat().st_size
        except OSError:
            continue

    try:
        updated_at = datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat(timespec="seconds")
    except OSError:
        updated_at = None

    skill_md = path / "SKILL.md"
    return {
        "name": path.name,
        "files": files,
        "bytes": total,
        "has_skill_md": skill_md.is_file(),
        "description": frontmatter_field(skill_md, "description") if skill_md.is_file() else None,
        "updated_at": updated_at,
    }


def list_skills(agent: str) -> list:
    with AGENTS[agent].ACCOUNT.acting():
        return [skill_meta(path) for path in skill_folders(agent)]


def check_archive(tar: tarfile.TarFile) -> None:
    """Refuse an archive that expands to far more than it weighs.

    getmembers rather than iterating the TarFile: iteration consumes the stream,
    and extractall would then find nothing left. getmembers caches the list, so
    the following extractall reuses it.
    """
    members = tar.getmembers()
    if len(members) > MAX_MEMBERS:
        raise ApiError(413, f"archive holds more than {MAX_MEMBERS} entries")
    total = sum(max(member.size, 0) for member in members)
    if total > MAX_EXTRACTED:
        raise ApiError(413, "archive expands to more than 512 mb")


# Every install unpacks into the same folder.
SKILLS_LOCK = threading.Lock()
# Switching a server is a read, a run of the CLI and a write, of files all servers share.
MCP_LOCK = threading.Lock()


def install_skill(archive: bytes, name: str | None, agents: list[str]) -> dict:
    """Give each of these agents its own copy: none can open another's folder."""
    installed: dict = {}
    for agent in agents:
        with SKILLS_LOCK, AGENTS[agent].ACCOUNT.acting():
            installed = _install_skill(AGENTS[agent].SKILLS_DIR, archive, name)
    print(f"[api] installed skill {installed['name']} for {', '.join(agents)}", flush=True)
    return installed


def _install_skill(skills: Path, archive: bytes, name: str | None) -> dict:
    """Unpack a .tar.gz into <skills>/<name>, replacing any previous version.

    The name is taken from `name:` in the archive's SKILL.md unless one is given
    explicitly. Asking the uploader for it invited a mismatch with what the skill
    calls itself, and Claude Code goes by the frontmatter.
    """
    if name is not None:
        safe_name(name)
    if not archive:
        raise ApiError(400, "the request body is empty")

    staging = skills / ".incoming"
    shutil.rmtree(staging, ignore_errors=True)
    unpacked = staging / "unpacked"
    unpacked.mkdir(parents=True)

    try:
        try:
            with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
                check_archive(tar)
                # filter="data" rejects absolute paths, traversal and special files.
                tar.extractall(unpacked, filter="data")
        except (tarfile.TarError, OSError, EOFError) as exc:
            raise ApiError(400, f"not a readable .tar.gz: {exc}") from exc

        entries = list(unpacked.iterdir())
        # Archives usually carry one top-level folder; use its contents so the skill
        # does not end up nested as <name>/<name>/SKILL.md.
        root = entries[0] if len(entries) == 1 and entries[0].is_dir() else unpacked

        skill_md = root / "SKILL.md"
        if not skill_md.is_file():
            raise ApiError(400, "no SKILL.md at the top level of the archive")

        if name is None:
            # The wrapping folder is the fallback, and only when there was one.
            fallback = root.name if root is not unpacked else None
            name = frontmatter_field(skill_md, "name") or fallback
            if not name:
                raise ApiError(
                    400,
                    "the archive's SKILL.md has no `name:` and it has no top-level "
                    "folder to take one from; pass ?name= instead",
                )
            if not SAFE_NAME.fullmatch(name):
                raise ApiError(400, f"the name in SKILL.md is not usable: {name!r}")

        target = skills / name

        # A folder cannot be renamed over a symlink, whatever it points at.
        if target.is_symlink():
            target.unlink()
        # The old one goes only once the new one is in its place.
        replaced = staging / "replaced"
        if target.exists():
            os.rename(target, replaced)
        try:
            os.rename(root, target)
        except OSError:
            if replaced.exists():
                os.rename(replaced, target)
            raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    return skill_meta(target)


def skill_folder(agent: str, name: str) -> Path:
    target = AGENTS[agent].SKILLS_DIR / safe_name(name)
    if not target.is_dir():
        raise ApiError(404, f"no such skill: {name}")
    return target


def archive_skill(agent: str, name: str) -> bytes:
    """Pack a skill back into a .tar.gz, so it can be kept outside the add-on."""
    buffer = io.BytesIO()
    with AGENTS[agent].ACCOUNT.acting(), tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        tar.add(skill_folder(agent, name), arcname=name)
    return buffer.getvalue()


def delete_skill(name: str, agents: list[str]) -> None:
    found = False
    for agent in agents:
        with AGENTS[agent].ACCOUNT.acting(), contextlib.suppress(FileNotFoundError):
            folder = AGENTS[agent].SKILLS_DIR / safe_name(name)
            if folder.is_symlink():
                folder.unlink()
            else:
                shutil.rmtree(folder)
            found = True
    if not found:
        raise ApiError(404, f"no such skill: {name}")
    print(f"[api] removed skill {name}", flush=True)


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #


class Handler(BaseHTTPRequestHandler):
    server_version = "ai-agent-addon"
    protocol_version = "HTTP/1.1"
    # Without this a client that connects and says nothing parks a thread in
    # readline() forever, before any authentication.
    timeout = 60

    def log_message(self, fmt, *args):
        print(f"[api] {fmt % args}", flush=True)

    def _send(self, status: int, payload, content_type="application/json", filename=None):
        # What a CLI reads as it starts has changed, so none that has started is current. Before
        # the answer: whoever gets it may ask for a turn at once.
        # Not for a stranger, who has changed nothing.
        if (
            status != 401
            and self.command != "GET"
            and self.path.lstrip("/").startswith(READ_AT_START)
        ):
            for name in AGENTS:
                ready.clear(name)
        if content_type == "application/json":
            body = json.dumps(payload, ensure_ascii=False, indent=2).encode()
        else:
            body = payload
        # An error may be answered before the request body has been read, and
        # those unread bytes would be parsed as the next request on a kept-alive
        # connection. Close instead.
        if status >= 400:
            self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if status >= 400:
            self.send_header("Connection", "close")
        back = parse_when(payload.get("resets_at")) if status == 429 else None
        if back:
            seconds = (back - datetime.now(UTC)).total_seconds()
            self.send_header("Retry-After", str(max(1, math.ceil(seconds))))
        if filename:
            # Both forms: the ASCII one for anything old, and RFC 5987 so a name with
            # spaces or Cyrillic in it survives the trip. Without the second, a file
            # Claude produced arrived as a row of underscores.
            encoded = quote(filename, safe="")
            self.send_header(
                "Content-Disposition",
                f"attachment; filename=\"{header_safe(filename)}\"; filename*=UTF-8''{encoded}",
            )
        self.end_headers()
        self.wfile.write(body)

    def _authorised(self) -> bool:
        header = self.headers.get("Authorization", "")
        return hmac.compare_digest(header.encode("latin-1"), f"Bearer {API_TOKEN}".encode())

    def _body(self) -> bytes:
        if self.headers.get("Transfer-Encoding"):
            # Content-Length is absent, so the body would silently read as empty
            # and a PUT would store a 0-byte file with a 201.
            raise ApiError(411, "chunked bodies are not supported; send Content-Length")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError as exc:
            raise ApiError(400, "invalid Content-Length") from exc
        if length < 0 or length > MAX_UPLOAD:
            raise ApiError(413, f"body must be between 0 and {MAX_UPLOAD} bytes")
        return self.rfile.read(length) if length else b""

    def _json_body(self) -> dict:
        raw = self._body()
        if not raw:
            return {}
        try:
            payload = json.loads(raw)
        except ValueError as exc:
            raise ApiError(400, f"invalid JSON: {exc}") from exc
        if not isinstance(payload, dict):
            raise ApiError(400, "the body must be a JSON object")
        return payload

    def _handle(self, method: str):
        parsed = urlparse(self.path)
        parts = [unquote(p) for p in parsed.path.strip("/").split("/") if p]
        # keep_blank_values, or `?refresh` — a flag with no value — is dropped and the
        # thing it asks for silently does not happen.
        query = parse_qs(parsed.query, keep_blank_values=True)

        # Deliberately open and deliberately empty of detail, so a watchdog can
        # probe liveness without a token.
        if parts == ["ping"] and method == "GET":
            return self._send(200, {"status": "ok"})
        if not self._authorised():
            return self._send(401, {"error": "a valid Bearer token is required"})
        return self._route(method, parts, query)

    def _route(self, method: str, parts: list, query: dict):
        # Before the agent is looked at: one that is off still has the jobs it did.
        if parts == ["jobs"] and method == "GET":
            limit = number_in(query, "limit", 1, 1000)
            wanted = {key: query[key] for key in ("status", "source", "agent") if key in query}
            jobs = [
                job
                for job in list_jobs()
                if all(job.get(key) in values for key, values in wanted.items())
            ]
            return self._send(200, {"jobs": jobs[:limit]})

        # Which agent a question about settings, limits, updates and the like is about.
        asked = (query.get("agent") or [None])[0]
        name = agent_named(asked or default_agent())
        agent = AGENTS[name]
        # A skill is for all unless one is named, also for those that are off now.
        everyone = [name] if asked else list(AGENTS)

        if parts == ["health"] and method == "GET":
            return self._send(200, self._health(name))

        if parts == ["agents"]:
            if method == "GET":
                return self._send(200, list_agents())
            if method == "PUT":
                return self._send(200, choose_agents(self._json_body().get("enabled")))

        if parts == ["version"] and method == "GET":
            return self._send(200, self._version(name, refresh="refresh" in query))

        if parts == ["update"]:
            if method == "GET":
                return self._send(200, read_update_state(name))
            if method == "POST":
                target = (query.get("target") or [agent.UPDATE_CHANNEL])[0]
                # 202: the install runs in the background, poll GET /update.
                return self._send(202, start_update(name, target))

        if parts == ["settings"]:
            if method == "GET":
                return self._send(
                    200, {"settings": read_settings(name), "path": str(agent.SETTINGS_PATH)}
                )
            if method == "PUT":
                raw = self._body().decode("utf-8", "replace")
                return self._send(200, {"settings": write_settings(name, raw)})

        if parts == ["chat"]:
            if method == "GET":
                # What the console shows is the console's own choice, not a parameter.
                name = console_agent()
                agent = AGENTS[name]
                session = current_session(name)
                # Turns of this conversation, and the console's own. A bot driving a
                # different conversation through the API is not what this window is
                # showing, and its turns used to appear here as though they were.
                jobs = [
                    j
                    for j in list_jobs()
                    if j.get("chat")
                    and agent_of(j) == name
                    and (
                        j.get("source", "console") == "console"
                        or (session and j.get("resumed_from") == session)
                    )
                ]
                latest = next((j for j in jobs if j.get("context")), None)
                waiting = [j for j in jobs if j.get("status") in {"created", "queued", "running"}]
                waiting.reverse()  # oldest first: that is the order they will run in
                running = None
                for job in waiting:
                    # What the agent has said so far, so the reply appears as it is
                    # written rather than all at once at the end.
                    if job.get("status") == "running":
                        job["partial"] = live(job, "stream_tail")
                        job["messages"] = messages_of(job, turn_of(job["id"]))
                        # A frozen turn looks exactly like a working one otherwise, and
                        # the console would show a spinner for hours with no way out.
                        job["paused"] = is_paused(job["id"])
                        running = job

                turns, notices = agent.read_conversation(session) if session else ([], [])
                if running and not running.get("command"):
                    # The CLI writes its reply into the transcript as it goes, so
                    # while a turn is in flight those records and `partial` are the
                    # same words. The transcript is cut back to the last thing the
                    # user said and the live text is served on its own, or the reply
                    # appears twice.
                    while turns and turns[-1]["role"] != "user":
                        turns.pop()
                newest = jobs[0] if jobs else None
                return self._send(
                    200,
                    {
                        "agent": name,
                        "session": session,
                        "title": agent.session_title(session) if session else None,
                        # The transcript is the CLI's own, so a conversation
                        # continued from the terminal shows up here too.
                        "turns": turns,
                        # Everything still to run, so the UI can show a queue and
                        # mark which one is being answered.
                        "pending": waiting,
                        # A failed turn never reaches the transcript, so without
                        # this the message and its reason would both vanish.
                        "failed": newest if (newest or {}).get("status") == "failed" else None,
                        # Everything that went wrong along the way — a refused
                        # request, a tool that failed — kept out of the conversation
                        # and offered beside it instead.
                        "notices": notices,
                        "context": (latest or {}).get("context"),
                    },
                )
            if method == "POST":
                payload = self._json_body()
                payload["chat"] = True
                payload["start"] = True
                return self._send(201, say_in_chat(payload) or create_job(payload))

        if len(parts) == 3 and parts[0] == "jobs" and parts[2] == "cancel" and method == "POST":
            return self._send(200, cancel_job(parts[1]))

        if (
            len(parts) == 3
            and parts[0] == "jobs"
            and parts[2] in {"pause", "resume"}
            and method == "POST"
        ):
            return self._send(200, freeze_job(parts[1], parts[2] == "pause"))

        if parts == ["chat", "compact"] and method == "POST":
            session = current_session()
            if not session:
                raise ApiError(409, "there is no conversation to compact yet")
            # /compact summarises the conversation. It cannot shrink the fixed
            # overhead — system prompt, tool definitions, skill metadata — so on a
            # short conversation the figure barely moves.
            return self._send(
                201,
                create_job(
                    {
                        "prompt": "/compact",
                        "chat": True,
                        "command": "compact",
                        "resume": session,
                        "start": True,
                    }
                ),
            )

        if parts == ["chat", "rename"] and method == "POST":
            payload = self._json_body()
            session = str(payload.get("session") or "")
            title = str(payload.get("title") or "").strip()
            if not SESSION_ID.fullmatch(session):
                raise ApiError(400, "a session id is required")
            if not title:
                raise ApiError(400, "a title is required")
            # One line in a list; the length keeps a title a title.
            title = re.sub(r"\s+", " ", title)[:120]
            owner = owner_of(session)
            if owner is None or not AGENTS[owner].set_session_title(session, title):
                raise ApiError(404, f"no such conversation: {session}")
            return self._send(200, {"session": session, "title": title})

        if parts == ["chat", "agent"] and method == "POST":
            # Each agent keeps its own conversation, so switching back finds it as it was.
            state = set_console_agent(self._json_body().get("agent"))
            return self._send(200, {"agent": state["agent"], "session": current_session()})

        if parts == ["chat", "new"] and method == "POST":
            # /clear has no headless equivalent; a fresh conversation is simply one
            # started without --resume. A first turn has no conversation yet to tell it from
            # the new one by, so it is told that it was left.
            with SLOTS:
                for turn in RUNNING.values():
                    turn.left = turn.left or turn.agent == console_agent()
            set_current_session(None)
            return self._send(200, {"session": None})

        if parts == ["chat", "resume"] and method == "POST":
            session = str(self._json_body().get("session") or "")
            if not SESSION_ID.fullmatch(session):
                raise ApiError(400, "a session id is required")
            owner = owner_of(session) or console_agent()
            set_console_agent(owner)
            set_current_session(session, owner)
            turns, notices = AGENTS[owner].read_conversation(session)
            return self._send(
                200, {"agent": owner, "session": session, "turns": turns, "notices": notices}
            )

        if parts == ["chat", "sessions"] and method == "GET":
            shown = name if asked else console_agent()
            return self._send(
                200,
                {
                    "agent": shown,
                    "sessions": AGENTS[shown].list_sessions(),
                    "current": current_session(shown),
                },
            )

        if len(parts) == 3 and parts[:2] == ["chat", "sessions"] and method == "DELETE":
            return self._send(200, forget_session(parts[2]))

        if parts == ["usage"] and method == "GET":
            return self._send(200, read_usage(name, force="refresh" in query))

        if parts == ["files"] and method == "GET":
            return self._send(
                200,
                {
                    "files": [
                        {
                            "key": key,
                            "path": str(entry["path"]),
                            "kind": entry["kind"],
                            "exists": agent.ACCOUNT.exists(entry["path"]),
                        }
                        for key, entry in agent.EDITABLE_FILES.items()
                    ]
                },
            )

        if len(parts) == 2 and parts[0] == "files":
            if method == "GET":
                return self._send(200, read_editable(name, parts[1]))
            if method == "PUT":
                return self._send(
                    200, write_editable(name, parts[1], self._body().decode("utf-8", "replace"))
                )

        if parts == ["state"] and method == "GET":
            return self._send(200, {"keys": list_state()})

        if len(parts) == 2 and parts[0] == "state":
            if method == "GET":
                return self._send(200, read_state(parts[1]))
            if method == "PUT":
                return self._send(200, write_state(parts[1], self._json_body()))
            if method == "PATCH":
                return self._send(200, patch_state(parts[1], self._json_body()))
            if method == "DELETE":
                return self._send(200, forget_state(parts[1]))

        if parts == ["mcp"] and method == "GET":
            return self._send(
                200,
                {
                    "servers": agent.list_mcp(),
                    "config_path": str(agent.MCP_PATHS[0]),
                    "paths": [str(path) for path in agent.MCP_PATHS],
                },
            )

        if len(parts) == 2 and parts[0] == "mcp" and method == "POST":
            payload = self._json_body()
            if not isinstance(payload.get("enabled"), bool):
                raise ApiError(400, "'enabled' must be true or false")
            with MCP_LOCK:
                switched = agent.set_mcp_enabled(parts[1], payload["enabled"])
            return self._send(200, switched)

        if parts == ["skills"]:
            if method == "GET":
                return self._send(200, {"skills": list_skills(name)})
            if method == "POST":
                # Optional: without it the name comes from the archive's SKILL.md.
                skill = (query.get("name") or [None])[0]
                return self._send(201, install_skill(self._body(), skill, everyone))

        if len(parts) == 2 and parts[0] == "skills":
            if method == "DELETE":
                delete_skill(parts[1], everyone)
                return self._send(200, {"deleted": parts[1]})
            if method == "GET":
                with agent.ACCOUNT.acting():
                    return self._send(200, skill_meta(skill_folder(name, parts[1])))

        if len(parts) == 3 and parts[0] == "skills" and parts[2] == "archive" and method == "GET":
            return self._send(
                200,
                archive_skill(name, parts[1]),
                "application/gzip",
                filename=f"{safe_name(parts[1])}.tar.gz",
            )

        if parts == ["jobs"] and method == "POST":
            return self._send(201, create_job(self._json_body()))

        if len(parts) == 2 and parts[0] == "jobs":
            if method == "GET":
                job = wait_for_job(parts[1], number_in(query, "wait", 0, MAX_WAIT_SEC) or 0)
                job["files"] = list_job_files(parts[1])
                if job.get("status") == "running":
                    # So a caller polling a long run has something to show for it.
                    job["partial"] = live(job, "stream_text")
                    job["activity"] = live(job, "stream_activity")
                    job["messages"] = messages_of(job, turn_of(parts[1]))
                    # Whether it is moving at all: a caller showing a status to somebody
                    # must not say "working" about a turn that stands frozen.
                    job["paused"] = is_paused(parts[1])
                return self._send(200, job)
            if method == "DELETE":
                job = read_job(parts[1])
                if job.get("status") in {"queued", "running"}:
                    # The job directory is the running process's cwd, and a queued one is
                    # about to become that. A job that was made and never started owns
                    # nothing, and refusing to delete it left it in the console for good.
                    raise ApiError(409, f"job is {job['status']}; cannot delete it yet")
                drop_job(parts[1])
                return self._send(200, {"deleted": parts[1]})

        if len(parts) == 3 and parts[0] == "jobs" and parts[2] == "messages" and method == "POST":
            return self._send(200, add_message(parts[1], self._json_body().get("text")))

        if len(parts) == 3 and parts[0] == "jobs" and parts[2] == "start" and method == "POST":
            return self._send(200, start_job(parts[1]))

        if len(parts) >= 3 and parts[0] == "jobs" and parts[2] == "files":
            job = read_job(parts[1])
            relative = "/".join(parts[3:])
            if method == "GET":
                if not relative:
                    return self._send(200, {"files": list_job_files(parts[1])})
                with account_of(job).acting():
                    path = safe_subpath(job_dir(parts[1]), relative)
                    if not path.is_file():
                        raise ApiError(404, f"no such file: {relative}")
                    content = path.read_bytes()
                return self._send(
                    200,
                    content,
                    "application/octet-stream",
                    filename=path.name,
                )
            if method == "PUT":
                # While it runs too: a message to it may speak of a file that comes with it.
                if job["status"] in TERMINAL_STATUSES:
                    raise ApiError(409, f"job is already {job['status']}", code="not_running")
                if not relative:
                    raise ApiError(400, "a file name is required")
                content = self._body()
                with account_of(job).acting():
                    path = safe_subpath(job_dir(parts[1]) / "in", relative)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(content)
                return self._send(201, {"path": f"in/{relative}"})

        raise ApiError(404, f"no route for {method} /{'/'.join(parts)}")

    def _health(self, name: str) -> dict:
        agent = AGENTS[name]
        installed = agent.installed_version()
        available = agent.AVAILABLE["version"]
        # Read from disk rather than from the lock, so a page opened after a
        # restart still learns what the last update did.
        update = read_update_state(name)
        return {
            "status": "ok",
            "agent": name,
            "agent_name": agent.NAME,
            "hints": agent.HINTS,
            "agents": [{"id": key, "name": AGENTS[key].NAME} for key in enabled_agents()],
            # False until somebody has said which agents they want: the console asks then.
            "agents_chosen": bool(read_json(AGENTS_PATH, {}).get("chosen")),
            "default_agent": default_agent(),
            "version": installed,
            "available_version": available,
            "update_available": is_newer(available, installed),
            "update_channel": agent.UPDATE_CHANNEL,
            "auto_update": AUTO_UPDATE,
            # Home Assistant's own setting, so times read the same here as everywhere else
            # in the house.
            "timezone": addon_timezone(),
            "updating": update.get("status") == "running",
            "update": update,
            "logged_in": agent.signed_in(),
            "skills": len(folders_of(name)),
            "queued": len(PENDING),
            "job_running": bool(turns_running()),
            "job_paused": any(is_paused(job_id) for job_id in turns_running()),
            "jobs_running": len(turns_running()),
            "max_parallel": MAX_PARALLEL,
            "default_model": agent.DEFAULT_MODEL,
            "default_effort": agent.DEFAULT_EFFORT or ("medium" if agent.EFFORTS else None),
            # Normalised, so a stored `default` from an older config still matches
            # an entry in the list below. A selector whose value is absent from its
            # options silently shows the first one instead.
            "default_permission_mode": agent.PERMISSION_ALIASES.get(
                agent.DEFAULT_PERMISSION_MODE, agent.DEFAULT_PERMISSION_MODE
            ),
            # The UI builds its selectors from these rather than hardcoding a list
            # that would drift from what the server accepts.
            "models": agent.models(),
            "efforts": list(agent.EFFORTS),
            "permission_modes": list(agent.PERMISSION_MODES),
            "commands": list(agent.COMMANDS),
            "has_settings": agent.SETTINGS_PATH is not None,
            "timeout_minutes": TIMEOUT_SEC // 60,
            "token_required": ON_THE_NETWORK,
        }

    def _version(self, name: str, refresh: bool = False) -> dict:
        agent = AGENTS[name]
        available = agent.refresh_available() if refresh else agent.AVAILABLE["version"]
        installed = agent.installed_version(force=refresh)
        return {
            "agent": name,
            "installed": installed,
            "available": available,
            "channel": agent.UPDATE_CHANNEL,
            "update_available": is_newer(available, installed),
            "auto_update": AUTO_UPDATE,
            "binary": agent.ACCOUNT.which(agent.BINARY),
            "last_update": read_update_state(name),
        }

    def _dispatch(self, method: str):
        try:
            self._handle(method)
        except ApiError as exc:
            self._send(exc.status, {"error": exc.message, **exc.details})
        except Exception as exc:  # noqa: BLE001 - never drop the connection silently
            self.log_message("unhandled %s: %s", type(exc).__name__, exc)
            self._send(500, {"error": f"{type(exc).__name__}: {exc}"})

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_PATCH(self):
        self._dispatch("PATCH")

    def do_DELETE(self):
        self._dispatch("DELETE")


def prepare() -> None:
    """Folders and their owners. The agents may pass through /data but not look around."""
    if os.geteuid() == 0:
        DATA.chmod(0o711)
        OPTIONS_PATH.chmod(0o600)
    for folder in (RECORDS_DIR, JOBS_DIR):
        folder.mkdir(parents=True, exist_ok=True)
    JOBS_DIR.chmod(0o711)
    first_agents()
    for agent in AGENTS.values():
        agent.ACCOUNT.prepare()
        agent.prepare()


def main() -> None:
    if not API_TOKEN:
        raise SystemExit("[api] no token: set api_token, or start through run.sh")
    # What is written here is nobody else's business, whoever writes it.
    os.umask(0o077)
    prepare()
    reconcile_interrupted_jobs()
    reconcile_interrupted_updates()
    for _ in range(MAX_PARALLEL):
        threading.Thread(target=worker, daemon=True).start()
    for name in AGENTS:
        threading.Thread(target=auto_update_loop, args=(name,), daemon=True).start()
    threading.Thread(target=limit_watch, daemon=True).start()
    threading.Thread(target=forget_old_sessions_loop, daemon=True).start()
    if ready.LIMIT:
        may_start = lambda name: name in enabled_agents() and not CLI_LOCKS[name].locked()  # noqa: E731
        threading.Thread(target=ready.loop, args=(may_start,), daemon=True).start()

    # Without a token there is nothing to authenticate with, so the API is kept
    # off the network and only nginx (the ingress web UI) can reach it.
    host = "0.0.0.0" if ON_THE_NETWORK else "127.0.0.1"  # noqa: S104 - gated on a token
    print(f"[api] listening on {host}:{PORT}", flush=True)
    ThreadingHTTPServer((host, PORT), Handler).serve_forever()


if __name__ == "__main__":  # pragma: no cover - the entry point
    main()
