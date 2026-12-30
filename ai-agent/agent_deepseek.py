"""DeepSeek: how `dsh`, DeepSeek Harness, is started, read, signed in, updated and configured.

One of the agent modules, see agents.Agent. Written against dsh 0.4.0-rc.2, a preview that says
of itself that it will change incompatibly: hence VERSION, and not whatever is the newest.
"""

import contextlib
import json
import re
import shutil
import subprocess
import urllib.request
from datetime import UTC, datetime
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from typing import Any

from agent_defaults import (
    COMMANDS,
    NO_ALLOWANCE,
    PERMISSION_ALIASES,
    SPAWN_LOCK,
    UPDATE_CHANNEL,
    UPDATE_TARGET,
    can_wait,
    keep_the_sign_in_warm,
    message_line,
    message_sign,
    must_be_signed_in,
    refresh_plugins,
    takes_messages,
    tool_names,
)
from common import (
    ACTIVITY_KEPT,
    MAX_NOTICE_CHARS,
    MAX_RESULT_CHARS,
    NO_MODEL,
    NOTICES_KEPT,
    OPTIONS,
    SESSION_ID,
    SKILL_IN_WORDS,
    Account,
    ApiError,
    Chats,
    McpFile,
    as_it_was_written,
    cached_version,
    read_lines,
    remembered,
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
    "refresh_plugins",
    "takes_messages",
]

NAME = "DeepSeek"
ABOUT = "DeepSeek's own Harness. An account or an API key, paid by use."
ACCOUNT = Account("deepseek")
HOME = ACCOUNT.home
STATE = HOME / ".dsh"
SKILLS_DIR = STATE / "skills"
BINARY = "dsh"
VERSION = "0.4.0-rc.2"
INSTALLER = "/usr/local/bin/deepseek-install"
# Written by deepseek-login and read by dsh itself: so the key is on no command line.
KEY_PATH = STATE / ".env"
# Where dsh keeps the account it is signed in with, and the name it has there.
ACCOUNT_PATH = STATE / ".credentials.yaml"
ACCOUNT_RECORD = "deepseek-account-platform/default"
# What is left to spend: for a key as its documentation says, for an account as dsh asks.
KEY_BALANCE_URL = "https://api.deepseek.com/user/balance"
ACCOUNT_BALANCE_URL = "https://platform.deepseek.com/api/v0/users/get_user_summary"
# Not dsh's own folder: it compresses what it keeps there, and takes no mixture.
SESSIONS = STATE / "ai-agent-sessions"
MCP_CONFIG_PATH = STATE / "mcp.json"
HINTS = {"sign_in": "deepseek-login", "mcp_add": "~/.dsh/mcp.json", "memory": "AGENTS.md"}
# What it can be set to is put together for each turn, see `patch`.
SETTINGS_PATH = None
MCP_PATHS = (MCP_CONFIG_PATH,)
EDITABLE_FILES: dict[str, dict[str, Any]] = {
    "config": {"path": MCP_CONFIG_PATH, "kind": "json", "busy_conflicts": False},
    "memory": {"path": STATE / "AGENTS.md", "kind": "markdown", "busy_conflicts": False},
}

MODELS = ("deepseek-flash", "deepseek-v4-pro")
# It has three levels; the two between them are taken as the next one up.
LEVELS = {"low": "low", "medium": "high", "high": "high", "xhigh": "max", "max": "max"}
EFFORTS = tuple(LEVELS)
# Its third, writing in one folder only, needs a kernel with Landlock: Home Assistant OS has none.
PERMISSION_MODES = ("danger-full-access", "read-only")
DEFAULT_MODEL = str(OPTIONS.get("deepseek_model") or NO_MODEL)
DEFAULT_EFFORT = str(OPTIONS.get("deepseek_effort") or "")
DEFAULT_PERMISSION_MODE = str(OPTIONS.get("deepseek_access") or PERMISSION_MODES[0])
# Claude Code's names for tools, which is what a caller of the API writes, and its own.
TOOL_ALIASES = {
    "Bash": "bash",
    "Read": "read",
    "Write": "write",
    "Edit": "edit",
    "Glob": "glob",
    "Grep": "grep",
    "WebSearch": "web_search",
    "WebFetch": "web_fetch",
}
TOOLS = (
    *TOOL_ALIASES.values(),
    *("apply_patch", "read_image", "job_list", "job_output", "job_kill", "todo_write", "skill"),
    *("subagent", "subagent_fork", "wait_agent", "list_agents", "send_message"),
    *("create_goal", "get_goal", "update_goal", "list_mcp_resources"),
    *("list_mcp_resource_templates", "read_mcp_resource", "mcp__*"),
)
# Parts of dsh that tell the model of themselves, whether or not it may use them.
EXTRAS = (
    "agent-instructions",
    "skill",
    "skill-filesystem",
    "tool-skill",
    "upstream-skills",
    "goal",
    "goal-round-driver",
    "command-goal",
    "tool-goal",
    "tool-todo",
    "tool-subagent",
    "tool-subagent-fork",
    "tool-subagent-control",
    "agent-team",
    "tool-agent-team",
    "mcp-resources",
    "plan-mode",
)
# The same of parts with tools a caller may ask for: gone when none of theirs is.
TOOL_PARTS = {
    "tool-bash": {"bash"},
    "tool-jobs": {"bash"},
    "tool-fs": {"read", "write", "edit"},
    "tool-fs-search": {"glob", "grep"},
    "tool-web": {"web_search", "web_fetch"},
}
# Its ids are a UUID with this before it, which the rest of the add-on never sees.
PREFIX = "session-"

INSTALLED_CACHE: dict[str, Any] = {"version": None, "checked_at": float("-inf")}
AVAILABLE: dict[str, str | None] = {"version": VERSION}


# --------------------------------------------------------------------------- #
# MCP servers
# --------------------------------------------------------------------------- #

MCP = McpFile(MCP_CONFIG_PATH)
list_mcp = MCP.listed
set_mcp_enabled = MCP.set_enabled


def mcp_row(name: str, server: dict) -> dict:
    config = {key: server[key] for key in ("command", "args", "env", "cwd") if key in server}
    transport = "stdio"
    if server.get("url"):
        config = {"url": server["url"], "headers": server.get("headers") or {}}
        transport = "streamable-http"
    return {
        "id": f"mcp-{name}",
        "name": "@deepseek-ai/dsh-mcp-client",
        "config": {"serverName": name, "transport": transport, **config},
    }


# --------------------------------------------------------------------------- #
# a turn
# --------------------------------------------------------------------------- #


def models() -> list[str]:
    return [NO_MODEL, *MODELS]


def check_job(job: dict) -> None:
    tool_names(NAME, job.get("tools") or [], TOOLS, TOOL_ALIASES)
    must_be_signed_in(NAME, HINTS, signed_in())
    if not job.get("lean"):
        # A broken file is said to be one, and not taken for a file with no servers.
        MCP.servers()
    model = job.get("model") or NO_MODEL
    if model not in models():
        raise ApiError(400, f"{NAME} has no model {model!r}; it has {', '.join(models())}")


def prepare() -> None:
    SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    memory = EDITABLE_FILES["memory"]["path"]
    if not memory.exists():
        memory.write_text(ACCOUNT.note_for_the_agent())


def patch_file(job: dict) -> Path:
    return ACCOUNT.tmp / f"dsh-{safe_name(job['id'])}.json"


def patch(job: dict) -> list[dict]:
    """What this turn changes of dsh, which has few flags: it is put together from rows, and a
    file may replace the settings of any. The file is YAML, of which JSON is a part."""
    model = job.get("model") or NO_MODEL
    route = {
        "provider": "deepseek-account" if has_account() else "deepseek-official",
        "model": MODELS[0] if model == NO_MODEL else model,
        "reasoningEffort": LEVELS.get(job.get("effort") or DEFAULT_EFFORT, "high"),
    }
    # Two braces are a variable of dsh's, and one it does not know ends the turn.
    system = re.sub(r"\{(?=\{)", "{ ", job.get("system_prompt") or "")
    storage = {"root": str(SESSIONS), "compression": "none"}
    rows: list[dict] = [
        {"id": "session-persistence-jsonl", "config": storage},
        # By itself it sends DeepSeek the log of the conversation beside each request, with
        # facts about the machine, and has a model write a title.
        {"id": "session-log-deepseek", "config": {"enabled": False}},
        {"id": "session-telemetry-otel", "disabled": True},
        {"id": "session-title-llm", "disabled": True},
        {"id": "agent-default-model", "config": route},
    ]
    if has_account():
        # A single turn is made for a key, and has these switched off.
        parts = ("credentials", "authorization", "deepseek-account")
        rows += [{"id": part, "disabled": False} for part in parts]
    allowed = tool_names(NAME, job.get("tools") or [], TOOLS, TOOL_ALIASES)
    if job.get("lean"):
        idle = [part for part, tools in TOOL_PARTS.items() if not tools.intersection(allowed)]
        persona = {"includeHarnessIdentity": False, "personaPrefix": system}
        rows += [{"id": name, "disabled": True} for name in (*EXTRAS, *idle)]
    else:
        persona = {"personaPrefix": "You are a coding agent.", "personaSuffix": system}
        rows.append({"insert": [mcp_row(name, server) for name, server in MCP.enabled()]})
    rows.append({"id": "system-prompt", "config": persona})
    if job.get("lean") or job.get("tools") is not None:
        rows.append({"id": "tool-registry-native", "config": {"allow": allowed}})
    return rows


def turn(job: dict, workdir: Path, resume: str | None) -> tuple[list, str]:
    """The command line of one turn, and what goes to its stdin."""
    write_json(patch_file(job), patch(job))
    mode = job.get("permission_mode") or DEFAULT_PERMISSION_MODE
    argv = [BINARY, "--profile", "headless", "--patch", str(patch_file(job)), "--json"]
    argv += ["--permission-mode", mode, "--approval-policy", "never"]
    if resume:
        move_session(resume, workdir)
        argv += ["--session-id", f"{PREFIX}{resume}"]
    return argv, with_the_skill_named(SKILLS_DIR, job["prompt"], SKILL_IN_WORDS)


def move_session(session: str, workdir: Path) -> None:
    """dsh carries a conversation on only in the folder it began in, and a job has its own."""
    path = transcript_path(session)
    if path is None:
        return
    first, rest = path.read_text().split("\n", 1)
    header = json.loads(first)
    if header["cwd"] == str(workdir):
        return
    # Named as dsh does it. No folder of the add-on's needs more of its rules than this.
    folder = SESSIONS / f"--{str(workdir).strip('/').replace('/', '-')}--" / path.parent.name
    folder.parent.mkdir(parents=True, exist_ok=True)
    header["cwd"] = str(workdir)
    changed = path.with_suffix(".new")
    changed.write_text(f"{json.dumps(header, separators=(',', ':'))}\n{rest}")
    changed.replace(path)
    path.parent.rename(folder)
    drop_if_empty(path.parent.parent)


def drop_if_empty(folder: Path) -> None:
    with contextlib.suppress(OSError):
        folder.rmdir()


def after_turn(job: dict, workdir: Path) -> None:
    # It may hold the secrets of MCP servers.
    patch_file(job).unlink(missing_ok=True)
    if job.get("chat") and job.get("session_id"):
        CHATS.note(job["session_id"])


def events(bookkeeping: Path, kind: str) -> list[dict]:
    lines = read_lines(bookkeeping / "stream.jsonl", containing=f'"{kind}"')
    return [record for record in lines if record.get("type") == kind]


def stream_text(bookkeeping: Path) -> str:
    """A message comes whole, when it is finished, and not as it is written."""
    said = [str(record.get("text") or "") for record in events(bookkeeping, "text")]
    return "\n".join(said)[:MAX_RESULT_CHARS]


stream_tail = stream_text


def stream_activity(bookkeeping: Path) -> list:
    calls = [
        {"tool": str(record.get("tool")), "target": tool_target(record.get("input"))}
        for record in events(bookkeeping, "tool_call")
    ]
    return calls[-ACTIVITY_KEPT:]


def stream_result(bookkeeping: Path) -> dict | None:
    """The outcome, in the keys api.py reads."""
    # `error` is a failure of dsh's own; `final` says how the turn ended, and why.
    last = [*events(bookkeeping, "error"), *events(bookkeeping, "final")][-1:]
    if not last:
        return None
    reason = last[0].get("reason") or {}
    failed = reason.get("kind") != "completed"
    failure = last[0].get("message") or (reason.get("error") or {}).get("message")
    if failed and not failure and not signed_in():
        # An account DeepSeek no longer accepts: dsh forgets it, and ends the turn without a word.
        failure = f"{NAME} no longer accepts the sign-in: press Sign in in the console"
    tools = {each.get("callId"): each.get("tool") for each in events(bookkeeping, "tool_call")}
    refused = {
        str(tools.get(each.get("callId")))
        for each in events(bookkeeping, "tool_result")
        if "SANDBOX" in str((each.get("error") or {}).get("code"))
    }
    return {
        "result": str(failure or "the turn was cut short") if failed else last[0].get("text", ""),
        "is_error": failed,
        "session_id": stream_session(bookkeeping),
        "refused": sorted(refused),
    }


def stream_session(bookkeeping: Path) -> str | None:
    for record in events(bookkeeping, "session"):
        session = str(record.get("sessionId")).removeprefix(PREFIX)
        if SESSION_ID.fullmatch(session):
            return session
    return None


def context_of(payload: dict, bookkeeping: Path | None = None) -> dict | None:
    """The last request's prompt against the window dsh notes for the model."""
    used = window = 0
    path = transcript_path(str(payload.get("session_id") or ""))
    for record in read_lines(path) if path else ():
        data = record.get("data") or {}
        if record.get("type") == "request/context":
            window = int(data.get("contextWindow") or 0)
        elif record.get("type") == "assistant/message" and data.get("usage"):
            parts = ("inputTokens", "cacheReadTokens", "cacheWriteTokens")
            used = sum(int(data["usage"].get(part) or 0) for part in parts)
    return share_of_window(used, window)


# --------------------------------------------------------------------------- #
# conversations
# --------------------------------------------------------------------------- #


@remembered
def transcript_path(session: str) -> Path | None:
    if not SESSION_ID.fullmatch(session):
        return None
    return next(SESSIONS.glob(f"*/{PREFIX}{session}/session.v*.jsonl"), None)


def read_conversation(session: str) -> tuple:
    turns: list = []
    notices: list = []
    path = transcript_path(session)
    for record in read_lines(path) if path else ():
        kind, data = record.get("type"), record.get("data") or {}
        at = datetime.fromtimestamp((record.get("time") or 0) / 1000, UTC).isoformat()
        if kind == "turn/end" and (data.get("reason") or {}).get("error"):
            text = str(data["reason"]["error"].get("message"))[:MAX_NOTICE_CHARS]
            notices.append({"kind": "api_error", "level": "error", "text": text, "at": at})
            continue
        # dsh says things of its own as the user too, and marks them as such.
        if kind == "user/message" and (data.get("source") or {}).get("kind") == "user":
            role, parts = "user", data.get("content") or []
        elif kind == "assistant/message":
            role, parts = "assistant", (data.get("message") or {}).get("content") or []
        else:
            continue
        said = [str(part.get("text") or "") for part in parts if part.get("type") == "text"]
        text = "\n".join(said).strip()
        if role == "user":
            text = as_it_was_written(text)
        if text:
            turns.append({"role": role, "text": text[:MAX_RESULT_CHARS], "at": at})
    return turns, notices[-NOTICES_KEPT:]


CHATS = Chats(ACCOUNT, read_conversation, transcript_path)
session_stamp = CHATS.stamp
has_session = CHATS.has
session_title = CHATS.title
set_session_title = CHATS.set_title
list_sessions = CHATS.listed


def delete_session(session: str) -> None:
    path = transcript_path(safe_name(session))
    if path:
        shutil.rmtree(path.parent)
        drop_if_empty(path.parent.parent)
        cache = STATE / "storages" / "session_projcache" / "sessions"
        (cache / f"{PREFIX}{session}.json").unlink(missing_ok=True)
    CHATS.forget(session)


# --------------------------------------------------------------------------- #
# the account
# --------------------------------------------------------------------------- #


def has_account() -> bool:
    """dsh takes the record out by itself when DeepSeek no longer accepts it."""
    return ACCOUNT_PATH.is_file() and ACCOUNT_RECORD in ACCOUNT_PATH.read_text()


def signed_in(force: bool = False) -> bool:
    return has_account() or KEY_PATH.is_file()


def ask_for_balance(url: str, header: str, secret: str) -> dict:
    request = urllib.request.Request(  # noqa: S310 - the module's own
        url, headers={header: secret, "User-Agent": "ai-agent-addon"}
    )
    with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310 - the same
        return json.loads(response.read())


def read_balance() -> list[dict]:
    """What is left in each currency, of what was paid in and of what DeepSeek gave."""
    if has_account():
        record = ACCOUNT_PATH.read_text().split(f"{ACCOUNT_RECORD}:", 1)[1]
        token = re.findall(r"^ +token: *[\"']?([^\s\"']+)", record, re.MULTILINE)[0]
        answer = ask_for_balance(ACCOUNT_BALANCE_URL, "x-dsh-auth-token", token)
        wallets = answer["data"]["biz_data"]
        parts = [
            ("topped_up", each["currency"], each["balance"]) for each in wallets["normal_wallets"]
        ]
        parts += [
            ("granted", each["currency"], each["balance"]) for each in wallets["bonus_wallets"]
        ]
    else:
        key = KEY_PATH.read_text().split("DEEPSEEK_API_KEY=", 1)[1].split()[0]
        answer = ask_for_balance(KEY_BALANCE_URL, "Authorization", f"Bearer {key}")
        parts = [
            (part, each["currency"], each[f"{part}_balance"])
            for each in answer["balance_infos"]
            for part in ("topped_up", "granted")
        ]
    left: dict[str, dict] = {}
    for part, currency, amount in parts:
        row = left.setdefault(
            currency, {"currency": currency, "topped_up": "0.00", "granted": "0.00"}
        )
        # Down, as its own site does: nobody is told of a cent that is not there.
        row[part] = str(Decimal(amount).quantize(Decimal("0.01"), ROUND_DOWN))
    return list(left.values())


def read_windows() -> dict:
    """There are none: it is paid by use, and what there is to know is what is left."""
    try:
        return {**NO_ALLOWANCE, "balance": read_balance()}
    except (OSError, ArithmeticError, LookupError, TypeError, ValueError) as exc:
        # The address may be in the reason, and what was sent to it never is.
        print(f"[api] {NAME} balance not read: {type(exc).__name__}", flush=True)
        return NO_ALLOWANCE


# --------------------------------------------------------------------------- #
# installing
# --------------------------------------------------------------------------- #


def installed_version(force: bool = False) -> str | None:
    return cached_version(ACCOUNT, BINARY, INSTALLED_CACHE, force)


def refresh_available() -> str | None:
    """The one this module was written for: a newer one comes with the add-on."""
    return VERSION


def install(target: str) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 - our own script
        # It ends the download too, and lets the script clean up. subprocess would end neither.
        ["/usr/bin/timeout", "850", INSTALLER, VERSION],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
        **ACCOUNT.spawn(),
    )
