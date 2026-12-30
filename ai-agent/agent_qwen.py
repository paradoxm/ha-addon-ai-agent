"""Qwen Code: how `qwen` is started, read, signed in, updated and configured.

One of the agent modules, see agents.Agent. Written against qwen 0.35. Its stream is the one
Claude Code writes, so Claude Code's readers are used; its transcripts are of its own kind.
"""

import contextlib
import re
import subprocess
import urllib.request
from pathlib import Path
from typing import Any

import agent_claude
from agent_claude import stream_activity, stream_session, stream_tail, stream_text
from agent_defaults import (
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
    tool_names,
)
from common import (
    MAX_RESULT_CHARS,
    NO_MODEL,
    OPTIONS,
    SESSION_ID,
    SETTINGS_LOCK,
    Account,
    ApiError,
    Chats,
    cached_version,
    mcp_summary,
    mcp_transport,
    read_json,
    read_lines,
    read_object,
    remembered,
    safe_name,
    share_of_window,
    write_json,
)

__all__ = [
    "SPAWN_LOCK",
    "UPDATE_CHANNEL",
    "UPDATE_TARGET",
    "can_wait",
    "keep_the_sign_in_warm",
    "message_line",
    "message_sign",
    "read_windows",
    "refresh_plugins",
    "stream_activity",
    "stream_session",
    "stream_tail",
    "stream_text",
    "takes_messages",
]

NAME = "Qwen Code"
ABOUT = "Alibaba. A Qwen plan, or an API key of any service like OpenAI's."
ACCOUNT = Account("qwen")
HOME = ACCOUNT.home
STATE = HOME / ".qwen"
SKILLS_DIR = STATE / "skills"
HINTS = {"sign_in": "qwen -i /auth", "mcp_add": "qwen mcp add", "memory": "QWEN.md"}
BINARY = "qwen"
COMMANDS = ("compact",)
SETTINGS_PATH = STATE / "settings.json"
MCP_PATHS = (SETTINGS_PATH,)
EDITABLE_FILES: dict[str, dict[str, Any]] = {
    "config": {"path": SETTINGS_PATH, "kind": "json", "busy_conflicts": True},
    "memory": {"path": STATE / "QWEN.md", "kind": "markdown", "busy_conflicts": False},
}
# Its own installer brings the Node it needs, picks the nearer mirror and checks the sums.
RELEASES = "https://qwen-code-assets.oss-cn-hangzhou.aliyuncs.com"
INSTALLER_URL = f"{RELEASES}/installation/install-qwen-standalone.sh"
VERSION_URL = f"{RELEASES}/releases/qwen-code/latest/VERSION"
VERSION = re.compile(r"v?([0-9]+(?:\.[0-9]+)*)\s*")

# How hard it thinks is one of its settings and no flag, so a turn has nothing to choose.
EFFORTS: tuple[str, ...] = ()
# `auto` is left out, as it refuses commands that were allowed by name, and `yolo`, as it
# checks nothing.
PERMISSION_MODES = ("auto-edit", "default", "plan")
PERMISSION_ALIASES = {"acceptEdits": "auto-edit", "manual": "default", "dontAsk": "default"}
DEFAULT_MODEL = str(OPTIONS.get("qwen_model") or NO_MODEL)
DEFAULT_EFFORT = ""
DEFAULT_PERMISSION_MODE = str(OPTIONS.get("qwen_permission_mode") or PERMISSION_MODES[0])
# Allowed without asking, as nobody is there to be asked. Reading needs no permission.
ALLOWED_TOOLS = ["run_shell_command", "edit", "write_file", "web_search"]
# Claude Code's names for the same tools.
TOOL_ALIASES = {
    "WebSearch": "web_search",
    "WebFetch": "web_fetch",
    "Bash": "run_shell_command",
    "Read": "read_file",
    "Write": "write_file",
    "Edit": "edit",
    "Glob": "glob",
    "Grep": "grep_search",
}
TOOLS = (
    *TOOL_ALIASES.values(),
    *("list_directory", "notebook_edit", "lsp", "zoom_image", "image_gen", "video_gen"),
    *("agent", "list_agents", "send_message", "skill", "workflow", "monitor", "todo_write"),
    *("task_create", "task_update", "task_list", "task_stop", "tool_search", "tool_call"),
    *("save_memory", "manage_memory", "search_memory", "read_mcp_resource", "get_goal"),
    *("update_goal", "cron_create", "cron_list", "cron_delete", "mcp__*"),
)

INSTALLED_CACHE: dict[str, Any] = {"version": None, "checked_at": float("-inf")}
AVAILABLE: dict[str, str | None] = {"version": None}


# --------------------------------------------------------------------------- #
# a turn
# --------------------------------------------------------------------------- #


def saved(*keys: str) -> dict:
    """A part of its settings, {} when it is not there or the file is broken."""
    value = read_json(SETTINGS_PATH, {})
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return value if isinstance(value, dict) else {}


def named_models() -> list[str]:
    return [
        str(model["id"])
        for offered in saved("modelProviders").values()
        for model in (offered if isinstance(offered, list) else ())
        if isinstance(model, dict) and model.get("id")
    ]


def models() -> list[str]:
    """The ones its settings name: which there are depends on whose key it was given."""
    return list(dict.fromkeys([NO_MODEL, *named_models(), DEFAULT_MODEL]))


def check_job(job: dict) -> None:
    tool_names(NAME, job.get("tools") or [], TOOLS, TOOL_ALIASES)
    must_be_signed_in(NAME, HINTS, signed_in())
    model = job.get("model") or NO_MODEL
    # Its settings may name none, and then there is nothing to judge by.
    if named_models() and model not in models():
        raise ApiError(400, f"{NAME} has no model {model!r}; it has {', '.join(models())}")


def prepare() -> None:
    """First-start defaults: the add-on updates it, between turns, and it makes no requests of
    its own to remember what was talked about."""
    SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    if not SETTINGS_PATH.exists():
        write_json(
            SETTINGS_PATH,
            {
                "general": {"enableAutoUpdate": False},
                "memory": {"enableManagedAutoMemory": False, "enableManagedAutoDream": False},
            },
        )
    memory = EDITABLE_FILES["memory"]["path"]
    if not memory.exists():
        memory.write_text(ACCOUNT.note_for_the_agent())


def turn(job: dict, workdir: Path, resume: str | None) -> tuple[list, str]:
    """The command line of one turn, and what goes to its stdin."""
    argv = [BINARY, "--output-format=stream-json", "--include-partial-messages"]
    argv.append(f"--approval-mode={job.get('permission_mode') or DEFAULT_PERMISSION_MODE}")
    limited = bool(job.get("lean")) or job.get("tools") is not None
    named = tool_names(NAME, job.get("tools") or [], TOOLS, TOOL_ALIASES)
    argv += [f"--allowed-tools={tool}" for tool in (named if limited else ALLOWED_TOOLS)]
    if limited:
        # An empty list would be no list, and mean all of them.
        argv += [f"--core-tools={tool}" for tool in named or ["none"]]
    if job.get("lean"):
        # No skills, no MCP servers, no memory.
        argv.append("--safe-mode")
    if job.get("model") and job["model"] != NO_MODEL:
        argv.append(f"--model={job['model']}")
    if job.get("system_prompt"):
        # shortcut: a command line can be read by the other agents while the turn runs; it takes
        # no file for this, use one as soon as it does.
        argv.append(f"--system-prompt={job['system_prompt']}")
    if resume:
        argv.append(f"--resume={resume}")
    return argv, "/compress" if job.get("command") == "compact" else job["prompt"]


def after_turn(job: dict, workdir: Path) -> None:
    if job.get("chat") and job.get("session_id"):
        CHATS.note(job["session_id"])


def stream_result(bookkeeping: Path) -> dict | None:
    """Claude Code's, but for where the reason of a failure is."""
    found = agent_claude.stream_result(bookkeeping)
    if found and found.get("error"):
        found["result"] = found["error"].get("message")
    return found


def context_of(payload: dict, bookkeeping: Path | None = None) -> dict | None:
    """The last request's prompt against the model's window, both from the transcript."""
    path = transcript_path(str(payload.get("session_id") or ""))
    used = window = 0
    for record in read_lines(path, containing='"usageMetadata"') if path else ():
        used = int((record.get("usageMetadata") or {}).get("promptTokenCount") or 0)
        window = int(record.get("contextWindowSize") or 0)
    return share_of_window(used, window)


# --------------------------------------------------------------------------- #
# conversations
# --------------------------------------------------------------------------- #


@remembered
def transcript_path(session: str) -> Path | None:
    if not SESSION_ID.fullmatch(session):
        return None
    return next((STATE / "projects").glob(f"*/chats/{session}.jsonl"), None)


def read_conversation(session: str) -> tuple:
    turns: list = []
    path = transcript_path(session)
    # What it tells the model in the user's name, and what a tool answered, is marked as such.
    roles = {"real_user": "user", "assistant_output": "assistant"}
    for record in read_lines(path) if path else ():
        role = roles.get(str(record.get("provenance")))
        if role is None:
            continue
        parts = (record.get("message") or {}).get("parts") or []
        said = [str(part.get("text") or "") for part in parts if not part.get("thought")]
        text = "\n".join(said).strip()
        if text and text != "/compress":
            at = record.get("timestamp")
            turns.append({"role": role, "text": text[:MAX_RESULT_CHARS], "at": at})
    return turns, []


CHATS = Chats(ACCOUNT, read_conversation, transcript_path)
session_stamp = CHATS.stamp
has_session = CHATS.has
session_title = CHATS.title
set_session_title = CHATS.set_title
list_sessions = CHATS.listed


def delete_session(session: str) -> None:
    """The transcript, and the small files it keeps beside it under the same name."""
    path = transcript_path(safe_name(session))
    for each in list(path.parent.glob(f"{session}.*")) if path else ():
        each.unlink(missing_ok=True)
    CHATS.forget(session)


# --------------------------------------------------------------------------- #
# the account
# --------------------------------------------------------------------------- #


def signed_in(force: bool = False) -> bool:
    """Its settings say how it signs in, once somebody has chosen."""
    return bool(saved("security", "auth").get("selectedType"))


# --------------------------------------------------------------------------- #
# installing
# --------------------------------------------------------------------------- #


def installed_version(force: bool = False) -> str | None:
    return cached_version(ACCOUNT, BINARY, INSTALLED_CACHE, force)


def refresh_available() -> str | None:
    with contextlib.suppress(OSError, ValueError):
        with urllib.request.urlopen(VERSION_URL, timeout=20) as response:  # noqa: S310
            found = VERSION.fullmatch(response.read(64).decode())
        if found:
            AVAILABLE["version"] = found[1]
    return AVAILABLE["version"]


def install(target: str) -> subprocess.CompletedProcess:
    with urllib.request.urlopen(INSTALLER_URL, timeout=60) as response:  # noqa: S310
        script = response.read().decode()
    if target == "latest":
        # By its number: what GitHub calls the latest release there may be one of a library.
        target = refresh_available() or target
    return subprocess.run(  # noqa: S603 - target gated by UPDATE_TARGET
        ["bash", "-s", "--", "--version", target],  # noqa: S607
        input=script,
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
        **ACCOUNT.spawn(),
    )


# --------------------------------------------------------------------------- #
# MCP servers
# --------------------------------------------------------------------------- #


def list_mcp() -> list:
    off = saved("mcp").get("excluded") or []
    entries = []
    for name, server in sorted(saved("mcpServers").items()):
        # A server spoken to over HTTP has its address under a name of its own.
        shown = {"url": server.get("httpUrl"), **server}
        entries.append(
            {
                "name": name,
                "scope": "user",
                "transport": mcp_transport(shown),
                "summary": mcp_summary(shown),
                "enabled": name not in off,
            }
        )
    return entries


def set_mcp_enabled(name: str, enabled: bool) -> dict:
    safe_name(name)
    with SETTINGS_LOCK:
        settings = read_object(SETTINGS_PATH)
        if name not in (settings.get("mcpServers") or {}):
            raise ApiError(404, f"no such MCP server: {name}")
        section = settings.setdefault("mcp", {})
        off = section.get("excluded") or []
        if enabled is (name not in off):
            return {"name": name, "enabled": enabled, "changed": False}
        section["excluded"] = [each for each in off if each != name] if enabled else [*off, name]
        write_json(SETTINGS_PATH, settings)
    return {"name": name, "enabled": enabled, "changed": True, "scope": "user"}
