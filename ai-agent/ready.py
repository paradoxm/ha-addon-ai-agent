"""Processes started before anybody asked, so that an answer does not wait for the CLI to load.

A process here has been given no prompt. It is taken by one turn whose command line is exactly
its own, reads that turn's prompt, and ends with it: nothing one caller said can reach another.
Two kinds are kept: a fresh one for each way of asking that keeps coming back, and one that has
the latest conversation loaded, for a few minutes after its last turn.
"""

import contextlib
import os
import shutil
import signal
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agents import AGENTS
from common import DATA, OPTIONS, ApiError, read_json, write_json

# How many to keep in all, each a CLI process of a few hundred megabytes. 0 keeps none.
option = OPTIONS.get("ready_processes")
LIMIT = 3 if option is None else int(option)
# Replaced this often, so that one that has waited all night is not the one that answers.
MAX_AGE_SEC = 30 * 60
# How long the next question of the same conversation is likely.
CONVERSATION_SEC = 5 * 60
FORGET_WAY_SEC = 7 * 24 * 3600
# Remembered across restarts, or the first question after every update would be a slow one.
WAYS_PATH = DATA / "ready.json"
# What of a job decides its command line, besides the conversation.
WAY_FIELDS = ("model", "effort", "permission_mode", "lean", "tools", "system_prompt", "chat")

LOCK = threading.RLock()
CHANGED = threading.Event()


@dataclass
class Waiting:
    agent: str
    argv: list
    folder: Path
    process: subprocess.Popen
    resume: str | None
    stamp: Any
    since: float = field(default_factory=time.monotonic)

    def usable(self) -> bool:
        return (
            self.process.poll() is None
            and time.monotonic() - self.since < MAX_AGE_SEC
            and self.stamp == stamp_of(self.agent, self.resume)
        )


WAITING: list[Waiting] = []
DISCARDED: list[Waiting] = []
# The conversation each agent was last in: its way of asking, its id, and until when to wait.
LATEST: dict[str, tuple[dict, str, float]] = {}


def stamp_of(agent: str, session: str | None) -> Any:
    """Changes when somebody else, the terminal included, carries the conversation on."""
    return AGENTS[agent].session_stamp(session) if session else None


def folder_of(agent: str) -> Path:
    return AGENTS[agent].ACCOUNT.home / ".ai-agent-ready"


def ways() -> list[dict[str, Any]]:
    stored = read_json(WAYS_PATH, [])
    return stored if isinstance(stored, list) else []


def note(job: dict, session: str | None) -> None:
    """A turn has ended: remember how it was asked, and what may be asked next."""
    agent = job["agent"]
    if not LIMIT or not AGENTS[agent].can_wait(job):
        return
    way = {"agent": agent, **{key: job.get(key) for key in WAY_FIELDS}}
    with LOCK:
        known = ways()
        entry: dict[str, Any] = {"way": way, "turns": 0}
        entry = next((each for each in known if each["way"] == way), entry)
        entry.update(turns=entry["turns"] + 1, at=time.time())
        recent = [each for each in known if each is not entry]
        recent = [each for each in recent if time.time() - each["at"] < FORGET_WAY_SEC]
        write_json(WAYS_PATH, [entry, *recent][:20])  # type: ignore[arg-type]
        if session:
            LATEST[agent] = (way, session, time.monotonic() + CONVERSATION_SEC)
    CHANGED.set()


def wanted() -> list[tuple[dict, str | None]]:
    """The latest conversation first, then the ways that have come back at least once: a
    system prompt with the time of day in it never does, and is not worth starting for."""
    talks = [(way, session) for way, session, until in LATEST.values() if time.monotonic() < until]
    fresh = [(each["way"], None) for each in ways() if each["turns"] > 1]
    return [each for each in [*talks, *fresh] if each[0]["agent"] in AGENTS][:LIMIT]


def take(agent: str, argv: list, resume: str | None) -> Waiting | None:
    """The process waiting for exactly this turn, if there is one."""
    with LOCK:
        found = next(
            (
                each
                for each in WAITING
                if each.agent == agent and each.argv == argv and each.usable()
            ),
            None,
        )
        if found:
            WAITING.remove(found)
        if resume:
            # Whoever else has this conversation loaded is about to be behind.
            discard(lambda each: each.resume == resume)
        if found or resume:
            CHANGED.set()
        return found


def discard(which) -> None:
    with LOCK:
        gone = [each for each in WAITING if which(each)]
        WAITING[:] = [each for each in WAITING if each not in gone]
        DISCARDED.extend(gone)


def clear(agent: str) -> None:
    """What was loaded at the start is out of date: settings, memory, skills or the CLI."""
    discard(lambda each: each.agent == agent)
    CHANGED.set()


def forget(session: str) -> None:
    """The conversation is deleted, so nobody asks its next question."""
    with LOCK:
        for agent in [agent for agent, (_, latest, _) in LATEST.items() if latest == session]:
            del LATEST[agent]
    discard(lambda each: each.resume == session)
    CHANGED.set()


def start(way: dict, argv: list, resume: str | None) -> Waiting:
    """Like api.start_turn, but its output waits in a folder until a job claims it."""
    account = AGENTS[way["agent"]].ACCOUNT
    folder = folder_of(way["agent"]) / uuid.uuid4().hex
    stamp = stamp_of(way["agent"], resume)
    with account.acting():
        folder.mkdir(parents=True)
        stream = open(folder / "stream.jsonl", "wb")  # noqa: SIM115 - closed just below
        stderr = open(folder / "agent.log", "wb")  # noqa: SIM115
    with stream, stderr:
        process = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
            argv,
            cwd=account.chat_dir,
            stdin=subprocess.PIPE,
            stdout=stream,
            stderr=stderr,
            start_new_session=True,
            **account.spawn(),
        )
    return Waiting(way["agent"], argv, folder, process, resume, stamp)


def hand_over(waiting: Waiting, bookkeeping: Path) -> None:
    """Its output so far, and all that follows, becomes the job's: the files stay open."""
    with AGENTS[waiting.agent].ACCOUNT.acting():
        for name in ("stream.jsonl", "agent.log"):
            os.replace(waiting.folder / name, bookkeeping / name)
        waiting.folder.rmdir()


def sweep(agent: str, folder: Path) -> None:
    """Remove the traces of a process nobody used, the empty conversation it opened included."""
    cli = AGENTS[agent]
    session = cli.stream_session(folder)
    if session and cli.session_stamp(session) is None:
        with contextlib.suppress(Exception):
            cli.delete_session(session)
    shutil.rmtree(folder, ignore_errors=True)


def end(waiting: Waiting) -> None:
    with contextlib.suppress(OSError):
        if waiting.process.stdin:
            waiting.process.stdin.close()
    try:
        waiting.process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            os.killpg(waiting.process.pid, signal.SIGKILL)
        waiting.process.wait()
    sweep(waiting.agent, waiting.folder)


def keep(may_start) -> None:
    """One pass: end what is stale, start what is missing. `may_start(agent)` says whether the
    agent's program may be started now, which it may not while it is being replaced."""
    targets = []
    asked = wanted()
    # Asked anew each pass, here rather than by the request that finds the answer too old:
    # each is a process of its own, and somebody would be waiting for it.
    able = {
        agent
        for agent in {way["agent"] for way, _ in asked}
        if may_start(agent)
        and AGENTS[agent].installed_version(force=True)
        and AGENTS[agent].signed_in(force=True)
    }
    for way, resume in asked:
        cli = AGENTS[way["agent"]]
        if way["agent"] in able:
            job = {**way, "id": "ready", "prompt": ""}
            try:
                argv, _ = cli.turn(job, cli.ACCOUNT.chat_dir, resume)
            except ApiError:
                continue  # the turn itself will say what is wrong
            targets.append((way, argv, resume))
    discard(
        lambda each: (
            not each.usable()
            or not any(each.argv == argv and each.agent == way["agent"] for way, argv, _ in targets)
        )
    )
    with LOCK:
        gone, DISCARDED[:] = list(DISCARDED), []
    for each in gone:
        end(each)
    for way, argv, resume in targets:
        with LOCK:
            if any(each.argv == argv and each.agent == way["agent"] for each in WAITING):
                continue
            WAITING.append(start(way, argv, resume))


def loop(may_start) -> None:
    """Whatever an earlier run of the add-on left behind goes first."""
    for agent in AGENTS:
        for folder in AGENTS[agent].ACCOUNT.folders(folder_of(agent)):
            sweep(agent, folder)
    while True:
        try:
            keep(may_start)
        except Exception as exc:  # noqa: BLE001 - only ever a loss of speed
            print(f"[api] nothing started ahead: {type(exc).__name__}: {exc}", flush=True)
        CHANGED.wait(timeout=60)
        CHANGED.clear()
