"""OpenAI Codex: how `codex` is started, read, signed in, updated and configured.

One of the agent modules, see agents.Agent. Written against codex 0.180. `exec --json` and the
app server are documented; the transcripts under `sessions/` are not, and are only ever read.
"""

import contextlib
import json
import platform
import re
import subprocess
import threading
import time
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_defaults import (
    COMMANDS,
    NO_ALLOWANCE,
    SPAWN_LOCK,
    UPDATE_CHANNEL,
    UPDATE_TARGET,
    can_wait,
    message_line,
    message_sign,
    must_be_signed_in,
    refresh_plugins,
    takes_messages,
    tool_names,
)
from common import (
    ACTIVITY_KEPT,
    MAX_ERROR_CHARS,
    MAX_RESULT_CHARS,
    NO_MODEL,
    NOT_SIGNED_IN,
    OPTIONS,
    SESSION_ID,
    Account,
    ApiError,
    Chats,
    cached_version,
    github_release,
    install_release,
    mcp_summary,
    mcp_transport,
    read_lines,
    read_toml,
    remembered,
    safe_name,
    share_of_window,
    with_the_skill_named,
    write_text_atomic,
)

__all__ = [
    "COMMANDS",
    "SPAWN_LOCK",
    "UPDATE_CHANNEL",
    "UPDATE_TARGET",
    "can_wait",
    "message_line",
    "message_sign",
    "refresh_plugins",
    "takes_messages",
]

NAME = "Codex"
ABOUT = "OpenAI. A ChatGPT plan or an API key."
ACCOUNT = Account("codex")
HOME = ACCOUNT.home
STATE = HOME / ".codex"
SKILLS_DIR = HOME / ".agents" / "skills"
HINTS = {
    "sign_in": "codex login --device-auth",
    "mcp_add": "codex mcp add",
    "memory": "AGENTS.md",
}
BINARY = "codex"
# What the newer models run commands through. It has to be beside the program, of its release.
HELPER = "codex-code-mode-host"
RELEASE_URL = "https://api.github.com/repos/openai/codex/releases/latest"
RELEASE_TAG = re.compile(r"rust-v([0-9]+(?:\.[0-9]+)*)")
AUTH_PATH = STATE / "auth.json"
CONFIG_PATH = STATE / "config.toml"
# All it can be set to is in its configuration, which is no JSON.
SETTINGS_PATH = None
MCP_PATHS = (CONFIG_PATH,)
EDITABLE_FILES: dict[str, dict[str, Any]] = {
    "config": {"path": CONFIG_PATH, "kind": "toml", "busy_conflicts": True},
    "memory": {"path": STATE / "AGENTS.md", "kind": "markdown", "busy_conflicts": False},
}

EFFORTS = ("low", "medium", "high", "xhigh", "max")
# Codex's names for its sandbox. That needs user namespaces, which a container does not give it,
# and without them it refuses every command in any mode but the first. What keeps it out of
# everything else here is its Unix user, as for the other agents.
PERMISSION_MODES = ("danger-full-access", "read-only")
PERMISSION_ALIASES = {"plan": "read-only"}
DEFAULT_MODEL = str(OPTIONS.get("codex_model") or NO_MODEL)
DEFAULT_EFFORT = str(OPTIONS.get("codex_effort") or "")
DEFAULT_PERMISSION_MODE = str(OPTIONS.get("codex_permission_mode") or PERMISSION_MODES[0])

TOOLS = ("web_search", "shell")
# It has one tool for the machine, whatever another agent calls the parts of it.
TOOL_ALIASES = {
    "WebSearch": "web_search",
    **dict.fromkeys(("Bash", "Read", "Write", "Edit", "Glob", "Grep"), "shell"),
}
# What a turn that only talks is started without.
EXTRAS = ("goals", "multi_agent", "apps", "plugins", "image_generation")

INSTALLED_CACHE: dict[str, Any] = {"version": None, "checked_at": float("-inf")}
AVAILABLE: dict[str, str | None] = {"version": None}
SERVER_TIMEOUT_SEC = 30
# Codex renews its sign-in whenever it runs, and only then; the models are wanted anyway.
KEEP_EVERY_SEC = 3 * 3600
KEEP_RETRY_SEC = 30 * 60
KEEP: dict[str, float] = {"due": float("-inf")}
MODELS: list[str] = []


# --------------------------------------------------------------------------- #
# a turn
# --------------------------------------------------------------------------- #


def models() -> list[str]:
    return list(dict.fromkeys([NO_MODEL, *MODELS, DEFAULT_MODEL]))


def check_job(job: dict) -> None:
    tool_names(NAME, job.get("tools") or [], TOOLS, TOOL_ALIASES)
    must_be_signed_in(NAME, HINTS, signed_in())
    model = job.get("model") or NO_MODEL
    # Empty before the first look, and then there is nothing to judge by.
    if MODELS and model not in models():
        raise ApiError(400, f"{NAME} has no model {model!r}; it has {', '.join(models())}")


def prepare() -> None:
    SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    STATE.mkdir(parents=True, exist_ok=True)
    memory = EDITABLE_FILES["memory"]["path"]
    if not memory.exists():
        memory.write_text(ACCOUNT.note_for_the_agent())


def prompt_file(job: dict) -> Path:
    return ACCOUNT.tmp / f"prompt-{safe_name(job['id'])}.md"


def turn(job: dict, workdir: Path, resume: str | None) -> tuple[list, str]:
    """The command line of one turn, and what goes to its stdin."""
    argv = [BINARY, "exec", "--json", "--skip-git-repo-check"]
    argv += ["--sandbox", job.get("permission_mode") or DEFAULT_PERMISSION_MODE]
    # Nobody is there to be asked.
    argv += ["-c", 'approval_policy="never"']
    # Left out by default, and then the model has only a name to pick a skill by.
    argv += ["-c", "features.omit_skill_descriptions=false"]
    model = job.get("model") or NO_MODEL
    if model != NO_MODEL:
        argv += ["--model", model]
    if job.get("effort"):
        argv += ["--effort", job["effort"]]
    if job.get("lean") or job.get("tools") is not None:
        named = tool_names(NAME, job.get("tools") or [], TOOLS, TOOL_ALIASES)
        off = EXTRAS if job.get("lean") else ()
        for feature in (*off, *(() if "shell" in named else ("shell_tool",))):
            argv += ["--disable", feature]
        argv += ["--web-search", "live" if "web_search" in named else "disabled"]
    if job.get("system_prompt"):
        # From a file, because a command line can be read by every user of the machine.
        path = prompt_file(job)
        path.write_text(job["system_prompt"])
        argv += ["-c", f"model_instructions_file={json.dumps(str(path))}"]
    if resume:
        argv += ["resume", resume]
    return [*argv, "-"], with_the_skill_named(SKILLS_DIR, job["prompt"], "${name}")


def after_turn(job: dict, workdir: Path) -> None:
    prompt_file(job).unlink(missing_ok=True)
    if job.get("chat") and job.get("session_id"):
        CHATS.note(job["session_id"])


def stream_items(bookkeeping: Path) -> list[dict]:
    """The steps of a turn, each as last reported: one comes when it starts and when it ends."""
    items = {
        item.get("id"): item
        for record in read_lines(bookkeeping / "stream.jsonl", containing='"item"')
        if isinstance(item := record.get("item"), dict)
    }
    return list(items.values())


def messages(bookkeeping: Path) -> list[str]:
    return [
        text
        for item in stream_items(bookkeeping)
        if item.get("type") == "agent_message" and (text := str(item.get("text") or "").strip())
    ]


def stream_text(bookkeeping: Path) -> str:
    """Codex gives a message whole, when it is finished, and not as it is written."""
    return "\n".join(messages(bookkeeping))[:MAX_RESULT_CHARS]


stream_tail = stream_text


def stream_activity(bookkeeping: Path) -> list:
    calls: list = []
    for item in stream_items(bookkeeping):
        kind = item.get("type")
        if kind == "command_execution":
            calls.append(("shell", item.get("command")))
        elif kind == "file_change":
            changed = [str(change.get("path")) for change in item.get("changes") or []]
            calls.append(("edit", ", ".join(path.rsplit("/", 1)[-1] for path in changed)))
        elif kind == "mcp_tool_call":
            calls.append((item.get("tool"), item.get("server")))
        elif kind == "web_search":
            calls.append(("web_search", item.get("query")))
    return [
        {"tool": str(tool), "target": str(target or "")[:80]}
        for tool, target in calls[-ACTIVITY_KEPT:]
    ]


def stream_result(bookkeeping: Path) -> dict | None:
    """The outcome, in the keys api.py reads."""
    ended = None
    for record in read_lines(bookkeeping / "stream.jsonl", containing='"turn.'):
        if record.get("type") in {"turn.completed", "turn.failed"}:
            ended = record
    if ended is None:
        return None
    failed = ended["type"] == "turn.failed"
    said = messages(bookkeeping)
    denied = any(
        "denied by sandbox" in str(item.get("aggregated_output"))
        for item in stream_items(bookkeeping)
    )
    return {
        # The last thing said is the answer; the rest was said along the way.
        "result": (ended.get("error") or {}).get("message") if failed else "".join(said[-1:]),
        "is_error": failed,
        "session_id": stream_session(bookkeeping),
        "refused": ["shell"] if denied else [],
    }


def stream_session(bookkeeping: Path) -> str | None:
    for record in read_lines(bookkeeping / "stream.jsonl", containing='"thread_id"'):
        session = record.get("thread_id")
        if isinstance(session, str) and SESSION_ID.fullmatch(session):
            return session
    return None


def context_of(payload: dict, bookkeeping: Path | None = None) -> dict | None:
    """The last request's prompt against the model's window, both from the transcript."""
    path = transcript_path(str(payload.get("session_id") or ""))
    used = window = 0
    for record in read_lines(path, containing='"token_count"') if path else ():
        info = (record.get("payload") or {}).get("info")
        # A reading of the limits alone comes without it.
        if info:
            used = int((info.get("last_token_usage") or {}).get("input_tokens") or 0)
            window = int(info.get("model_context_window") or 0)
    return share_of_window(used, window)


# --------------------------------------------------------------------------- #
# conversations
# --------------------------------------------------------------------------- #


@remembered
def transcript_path(session: str) -> Path | None:
    """`sessions/<year>/<month>/<day>/rollout-<when>-<id>.jsonl`."""
    if not SESSION_ID.fullmatch(session):
        return None
    return next((STATE / "sessions").glob(f"*/*/*/rollout-*-{session}.jsonl"), None)


def read_conversation(session: str) -> tuple:
    turns: list = []
    path = transcript_path(session)
    for record in read_lines(path, containing='"item_completed"') if path else ():
        item = (record.get("payload") or {}).get("item") or {}
        role = {"UserMessage": "user", "AgentMessage": "assistant"}.get(str(item.get("type")))
        if role is None:
            continue
        text = "\n".join(str(part.get("text") or "") for part in item.get("content") or []).strip()
        if text:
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
    ok, text = ACCOUNT.run([BINARY, "delete", "--force", safe_name(session)])
    if not ok:
        raise ApiError(502, f"codex would not delete {session}: {text[-MAX_ERROR_CHARS:]}")
    CHATS.forget(session)


# --------------------------------------------------------------------------- #
# the account
# --------------------------------------------------------------------------- #


def signed_in(force: bool = False) -> bool:
    """A provider of the user's own, named in the configuration, comes with its own key."""
    return AUTH_PATH.is_file() or "model_provider" in read_toml(CONFIG_PATH)


def ask_server(method: str) -> dict:
    """One question to `codex app-server`, which tells a program what the terminal would show."""
    client = {"clientInfo": {"name": "ai-agent-addon", "version": "1"}}
    questions = (
        {"id": 1, "method": "initialize", "params": client},
        {"method": "initialized"},
        {"id": 2, "method": method, "params": {}},
    )
    process: Any
    with subprocess.Popen(  # noqa: S603 - fixed argv, no shell
        [BINARY, "app-server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        **ACCOUNT.spawn(),
    ) as process:
        too_long = threading.Timer(SERVER_TIMEOUT_SEC, process.kill)
        too_long.start()
        try:
            process.stdin.write("".join(json.dumps(each) + "\n" for each in questions))
            process.stdin.flush()
            # It answers in any order, and says other things in between.
            answer: dict = next(
                (a for a in map(json.loads, process.stdout) if a.get("id") == 2), {}
            )
        finally:
            too_long.cancel()
            process.kill()
    if "result" not in answer:
        raise ValueError((answer.get("error") or {}).get("message") or "codex did not answer")
    return answer["result"]


def refresh_models() -> bool:
    try:
        found = [each["model"] for each in ask_server("model/list")["data"] if not each["hidden"]]
    except (OSError, ValueError, KeyError):
        return False
    MODELS[:] = found
    return True


def keep_the_sign_in_warm() -> None:
    if time.monotonic() < KEEP["due"] or not signed_in():
        return
    KEEP["due"] = time.monotonic() + (KEEP_EVERY_SEC if refresh_models() else KEEP_RETRY_SEC)


def read_windows() -> dict:
    if not signed_in():
        return {"reason": NOT_SIGNED_IN}
    windows: dict[str, Any] = {"session": None, "week": None}
    try:
        limits = ask_server("account/rateLimits/read")["rateLimits"]
        for window in filter(None, (limits["primary"], limits["secondary"])):
            resets = window["resetsAt"]
            days = (window["windowDurationMins"] or 0) // (24 * 60)
            # Up to a day it is the short one.
            kind = "session" if days <= 1 else "week"
            read = {
                "percent": round(float(window["usedPercent"]), 1),
                "resets_at": datetime.fromtimestamp(resets, UTC).isoformat() if resets else None,
            }
            # A free plan has a month in place of the week.
            if days > 7:
                read["days"] = days
            if not windows[kind] or windows[kind]["percent"] < read["percent"]:
                windows[kind] = read
    except (OSError, ValueError, KeyError, TypeError) as exc:
        # An API key is paid by use: there is no plan, and so nothing to read.
        return NO_ALLOWANCE if "authentication" in str(exc) else {"reason": str(exc)[:200]}
    return windows


# --------------------------------------------------------------------------- #
# installing
# --------------------------------------------------------------------------- #


def installed_version(force: bool = False) -> str | None:
    """`codex-cli 0.180.0`: the name comes first."""
    if (ACCOUNT.local_bin / BINARY).exists() and not (ACCOUNT.local_bin / HELPER).exists():
        # Half of it, as this add-on once installed it: it answers, and can run no command.
        return None
    return cached_version(ACCOUNT, BINARY, INSTALLED_CACHE, force, word=1)


def refresh_available() -> str | None:
    with contextlib.suppress(OSError, ValueError, KeyError):
        AVAILABLE["version"] = github_release(RELEASE_URL, RELEASE_TAG)[0]
    return AVAILABLE["version"]


def install(target: str) -> subprocess.CompletedProcess:
    arch = "aarch64" if platform.machine() in {"aarch64", "arm64"} else "x86_64"
    release = github_release(RELEASE_URL, RELEASE_TAG)
    # The program last: the version is read from it, so if either fails, this is tried again.
    for binary in (HELPER, BINARY):
        program = f"{binary}-{arch}-unknown-linux-musl"
        done = install_release(ACCOUNT, binary, release, f"{program}.tar.gz", program)
        if done.returncode:
            break
    return done


# --------------------------------------------------------------------------- #
# MCP servers
# --------------------------------------------------------------------------- #


def mcp_servers() -> dict:
    servers = read_toml(CONFIG_PATH).get("mcp_servers")
    return servers if isinstance(servers, dict) else {}


def list_mcp() -> list:
    return [
        {
            "name": name,
            "scope": "user",
            "transport": mcp_transport(server),
            "summary": mcp_summary(server),
            "enabled": server.get("enabled", True),
        }
        for name, server in sorted(mcp_servers().items())
    ]


def set_mcp_enabled(name: str, enabled: bool) -> dict:
    """codex has no command for it, so one line of its file is changed, and nothing else."""
    server = mcp_servers().get(safe_name(name))
    if server is None:
        raise ApiError(404, f"no such MCP server: {name}")
    if server.get("enabled", True) is enabled:
        return {"name": name, "enabled": enabled, "changed": False}
    text = CONFIG_PATH.read_text()
    lines = text.splitlines(keepends=True)
    heads = {f"[mcp_servers.{name}]", f'[mcp_servers."{name}"]'}
    start = next((at for at, line in enumerate(lines) if line.split("#")[0].strip() in heads), None)
    if start is None:
        raise ApiError(409, f"{name} has no section of its own in {CONFIG_PATH}; change it there")
    after = range(start + 1, len(lines))
    end = next((at for at in after if lines[at].lstrip().startswith("[")), len(lines))
    kept = [line for line in lines[start + 1 : end] if not re.match(r"\s*enabled\s*=", line)]
    changed = [*lines[: start + 1], f"enabled = {str(enabled).lower()}\n", *kept, *lines[end:]]
    wanted = tomllib.loads(text)
    wanted["mcp_servers"][name]["enabled"] = enabled
    try:
        as_wanted = tomllib.loads("".join(changed)) == wanted
    except tomllib.TOMLDecodeError:
        as_wanted = False
    if not as_wanted:
        raise ApiError(409, f"{CONFIG_PATH} is written in a way of its own; change {name} there")
    write_text_atomic(CONFIG_PATH, "".join(changed))
    return {"name": name, "enabled": enabled, "changed": True, "scope": "user"}
