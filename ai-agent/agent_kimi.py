"""Kimi Code: how `kimi` is started, read, signed in, updated and configured.

One of the agent modules, see agents.Agent. Written against kimi 2.11. Its stream and its files
of settings are documented; the records under `sessions/` are not, and are only ever read.
"""

import contextlib
import json
import platform
import re
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_defaults import (
    COMMANDS,
    PERMISSION_ALIASES,
    SPAWN_LOCK,
    UPDATE_CHANNEL,
    UPDATE_TARGET,
    can_wait,
    keep_the_sign_in_warm,
    message_line,
    message_sign,
    must_be_signed_in,
    read_windows,
    refresh_plugins,
    takes_messages,
)
from common import (
    ACTIVITY_KEPT,
    MAX_NOTICE_CHARS,
    MAX_RESULT_CHARS,
    NO_MODEL,
    NOTICES_KEPT,
    OPTIONS,
    SESSION_ID,
    SETTINGS_LOCK,
    Account,
    ApiError,
    Chats,
    cached_version,
    github_release,
    install_release,
    mcp_summary,
    mcp_transport,
    read_json,
    read_lines,
    read_object,
    read_toml,
    safe_name,
    share_of_window,
    tool_target,
    with_the_skill_named,
    write_json,
)

__all__ = [
    "COMMANDS",
    "PERMISSION_ALIASES",
    "SPAWN_LOCK",
    "UPDATE_CHANNEL",
    "UPDATE_TARGET",
    "can_wait",
    "keep_the_sign_in_warm",
    "message_line",
    "message_sign",
    "read_windows",
    "refresh_plugins",
    "takes_messages",
]

NAME = "Kimi Code"
ABOUT = "Moonshot AI. A Kimi account with a plan."
ACCOUNT = Account("kimi")
HOME = ACCOUNT.home
STATE = HOME / ".kimi-code"
SKILLS_DIR = STATE / "skills"
# Its servers are added in its own window: there is no command for it.
HINTS = {"sign_in": "kimi login", "mcp_add": "/mcp-config", "memory": "AGENTS.md"}
BINARY = "kimi"
# The repository publishes a desktop app and trial builds too.
RELEASES_URL = "https://api.github.com/repos/MoonshotAI/kimi-code/releases?per_page=50"
RELEASE_TAG = re.compile(r"@moonshot-ai/kimi-code@([0-9]+(?:\.[0-9]+)*)")
CONFIG_PATH = STATE / "config.toml"
MCP_CONFIG_PATH = STATE / "mcp.json"
# All it can be set to is in its configuration, which is no JSON.
SETTINGS_PATH = None
MCP_PATHS = (MCP_CONFIG_PATH,)
EDITABLE_FILES: dict[str, dict[str, Any]] = {
    "config": {"path": CONFIG_PATH, "kind": "toml", "busy_conflicts": True},
    "memory": {"path": STATE / "AGENTS.md", "kind": "markdown", "busy_conflicts": False},
}

# How hard it thinks is in its configuration, and a turn without a terminal has one mode only.
EFFORTS: tuple[str, ...] = ()
PERMISSION_MODES = ("auto",)
DEFAULT_MODEL = str(OPTIONS.get("kimi_model") or NO_MODEL)
DEFAULT_EFFORT = ""
DEFAULT_PERMISSION_MODE = PERMISSION_MODES[0]
# Its names for the tools are Claude Code's, but for this one.
TOOL_ALIASES = {"WebFetch": "FetchURL"}
# Its ids are a UUID with this before it, which the rest of the add-on never sees.
PREFIX = "session_"

INSTALLED_CACHE: dict[str, Any] = {"version": None, "checked_at": float("-inf")}
AVAILABLE: dict[str, str | None] = {"version": None}


# --------------------------------------------------------------------------- #
# a turn
# --------------------------------------------------------------------------- #


def models() -> list[str]:
    """The ones its configuration names; signing in writes the account's there."""
    return list(dict.fromkeys([NO_MODEL, *read_toml(CONFIG_PATH).get("models", {}), DEFAULT_MODEL]))


def check_job(job: dict) -> None:
    must_be_signed_in(NAME, HINTS, signed_in())
    model = job.get("model") or NO_MODEL
    if model not in models():
        raise ApiError(400, f"{NAME} has no model {model!r}; it has {', '.join(models())}")


def prepare() -> None:
    SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    memory = EDITABLE_FILES["memory"]["path"]
    if not memory.exists():
        memory.write_text(ACCOUNT.note_for_the_agent())


def agent_file(job: dict) -> Path:
    return ACCOUNT.tmp / f"agent-{safe_name(job['id'])}.md"


def turn(job: dict, workdir: Path, resume: str | None) -> tuple[list, str]:
    """The command line of one turn, and what goes to its stdin.

    It has no flags for a prompt or tools of the caller's own, only an agent described in a
    file. That is taken when a conversation begins and stays with it: a turn that carries one on
    has what its first turn had, whatever it asks for.
    """
    argv = [BINARY, "-p", "--stdin", "--output-format", "stream-json"]
    if job.get("model") and job["model"] != NO_MODEL:
        argv += ["-m", job["model"]]
    # Its own `/skill:<name>` works in the terminal only.
    call = 'Run the skill "{name}" ({path}) as it says.'
    prompt = with_the_skill_named(SKILLS_DIR, job["prompt"], call)
    if resume:
        return [*argv, "-S", f"{PREFIX}{resume}"], prompt
    limited = bool(job.get("lean")) or job.get("tools") is not None
    if limited or job.get("system_prompt"):
        lines = ["---", "name: one-turn", "description: One turn of the AI Agent add-on."]
        if limited:
            tools = [TOOL_ALIASES.get(tool, tool) for tool in job.get("tools") or []]
            lines.append(f"tools: {json.dumps(tools)}")
        system = job.get("system_prompt") or "You are a helpful assistant."
        path = agent_file(job)
        path.write_text("\n".join([*lines, "---", "", system, ""]))
        argv += ["--agent-file", str(path)]
    return argv, prompt


def after_turn(job: dict, workdir: Path) -> None:
    agent_file(job).unlink(missing_ok=True)
    if job.get("chat") and job.get("session_id"):
        CHATS.note(job["session_id"])


def messages(bookkeeping: Path) -> list[str]:
    return [
        text
        for record in read_lines(bookkeeping / "stream.jsonl", containing='"assistant"')
        if record.get("role") == "assistant" and (text := str(record.get("content") or "").strip())
    ]


def stream_text(bookkeeping: Path) -> str:
    """Kimi gives a message whole, when it is finished, and not as it is written."""
    return "\n".join(messages(bookkeeping))[:MAX_RESULT_CHARS]


stream_tail = stream_text


def stream_activity(bookkeeping: Path) -> list:
    calls: list = []
    for record in read_lines(bookkeeping / "stream.jsonl", containing='"tool_calls"'):
        for call in record.get("tool_calls") or []:
            function = call.get("function") or {}
            arguments = {}
            with contextlib.suppress(ValueError):
                arguments = json.loads(function.get("arguments") or "{}")
            calls.append({"tool": str(function.get("name")), "target": tool_target(arguments)})
    return calls[-ACTIVITY_KEPT:]


def stream_result(bookkeeping: Path) -> dict | None:
    """The outcome, in the keys api.py reads. A failure is a line of the log, and no record."""
    log = bookkeeping / "agent.log"
    said_there = log.read_text(errors="replace") if log.exists() else ""
    failure = re.search(r"^error: (.*)", said_there, re.MULTILINE)
    session = stream_session(bookkeeping)
    if failure is None and session is None:
        return None
    return {
        "result": failure[1] if failure else "".join(messages(bookkeeping)[-1:]),
        "is_error": failure is not None,
        "session_id": session,
        "refused": [],
    }


def stream_session(bookkeeping: Path) -> str | None:
    """It says so only at the very end."""
    for record in read_lines(bookkeeping / "stream.jsonl", containing='"session_id"'):
        session = str(record.get("session_id")).removeprefix(PREFIX)
        if record.get("role") == "meta" and SESSION_ID.fullmatch(session):
            return session
    return None


def context_of(payload: dict, bookkeeping: Path | None = None) -> dict | None:
    """The last request's prompt against the window its configuration gives the model."""
    used, model = 0, ""
    path = transcript_path(str(payload.get("session_id") or ""))
    for record in read_lines(path, containing='"usage.record"') if path else ():
        usage = record.get("usage") or {}
        used = sum(int(count or 0) for name, count in usage.items() if name.startswith("input"))
        model = str(record.get("model"))
    known = read_toml(CONFIG_PATH).get("models", {}).get(model, {})
    return share_of_window(used, int(known.get("max_context_size") or 0))


# --------------------------------------------------------------------------- #
# conversations
# --------------------------------------------------------------------------- #


def session_folder(session: str) -> Path | None:
    if not SESSION_ID.fullmatch(session):
        return None
    return next((STATE / "sessions").glob(f"*/{PREFIX}{session}"), None)


def transcript_path(session: str) -> Path | None:
    folder = session_folder(session)
    path = folder / "agents" / "main" / "wire.jsonl" if folder else None
    return path if path and path.is_file() else None


def session_stamp(session: str) -> int | None:
    path = transcript_path(session)
    return path.stat().st_mtime_ns if path else None


def has_session(session: str) -> bool:
    return transcript_path(session) is not None


def read_conversation(session: str) -> tuple:
    turns: list = []
    notices: list = []
    path = transcript_path(session)
    for record in read_lines(path) if path else ():
        kind = record.get("type")
        at = datetime.fromtimestamp((record.get("time") or 0) / 1000, UTC).isoformat()
        if kind == "turn.ended" and record.get("error"):
            text = str(record["error"].get("message"))[:MAX_NOTICE_CHARS]
            notices.append({"kind": "api_error", "level": "error", "text": text, "at": at})
            continue
        if kind == "turn.prompt" and (record.get("origin") or {}).get("kind") == "user":
            role, parts = "user", record.get("input") or []
        else:
            # Most records have neither, and a part may also be what it thought.
            role, parts = "assistant", [(record.get("event") or {}).get("part") or {}]
        said = [str(part.get("text") or "") for part in parts if part.get("type") == "text"]
        text = "\n".join(said).strip()
        if text:
            turns.append({"role": role, "text": text[:MAX_RESULT_CHARS], "at": at})
    return turns, notices[-NOTICES_KEPT:]


CHATS = Chats(ACCOUNT, read_conversation, session_stamp)
session_title = CHATS.title
set_session_title = CHATS.set_title
list_sessions = CHATS.listed


def delete_session(session: str) -> None:
    folder = session_folder(safe_name(session))
    if folder:
        shutil.rmtree(folder)
    CHATS.forget(session)


# --------------------------------------------------------------------------- #
# the account
# --------------------------------------------------------------------------- #


def signed_in(force: bool = False) -> bool:
    """Signing in names a model to use, and without one it does nothing."""
    return bool(read_toml(CONFIG_PATH).get("default_model"))


# --------------------------------------------------------------------------- #
# installing
# --------------------------------------------------------------------------- #


def installed_version(force: bool = False) -> str | None:
    return cached_version(ACCOUNT, BINARY, INSTALLED_CACHE, force)


def refresh_available() -> str | None:
    with contextlib.suppress(OSError, ValueError, KeyError):
        AVAILABLE["version"] = github_release(RELEASES_URL, RELEASE_TAG)[0]
    return AVAILABLE["version"]


def install(target: str) -> subprocess.CompletedProcess:
    arch = "arm64" if platform.machine() in {"aarch64", "arm64"} else "x64"
    release = github_release(RELEASES_URL, RELEASE_TAG)
    return install_release(ACCOUNT, BINARY, release, f"kimi-code-linux-{arch}.tar.gz", "kimi")


# --------------------------------------------------------------------------- #
# MCP servers
# --------------------------------------------------------------------------- #


def list_mcp() -> list:
    servers = (read_json(MCP_CONFIG_PATH, {}) or {}).get("mcpServers") or {}
    return [
        {
            "name": name,
            "scope": "user",
            "transport": mcp_transport(server),
            "summary": mcp_summary(server),
            "enabled": server.get("enabled", True),
        }
        for name, server in sorted(servers.items())
    ]


def set_mcp_enabled(name: str, enabled: bool) -> dict:
    safe_name(name)
    with SETTINGS_LOCK:
        config = read_object(MCP_CONFIG_PATH)
        server = (config.get("mcpServers") or {}).get(name)
        if server is None:
            raise ApiError(404, f"no such MCP server: {name}")
        if server.get("enabled", True) is enabled:
            return {"name": name, "enabled": enabled, "changed": False}
        server["enabled"] = enabled
        write_json(MCP_CONFIG_PATH, config)
    return {"name": name, "enabled": enabled, "changed": True, "scope": "user"}
