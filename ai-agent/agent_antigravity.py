"""Google Antigravity: how `agy` is started, read, signed in, updated and configured.

One of the agent modules. api.py calls the same names on each of them; see AGENTS there.
Written against agy 1.6. Its stream, flags and `usage --json` are documented; the transcript
under `brain/` is not, and is only ever read.
"""

import contextlib
import hashlib
import json
import os
import platform
import re
import subprocess
import tarfile
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from common import (
    ACTIVITY_KEPT,
    MAX_ERROR_CHARS,
    MAX_NOTICE_CHARS,
    MAX_RESULT_CHARS,
    NO_MODEL,
    NOT_SIGNED_IN,
    NOTICES_KEPT,
    OPTIONS,
    SESSION_ID,
    Account,
    ApiError,
    cached_version,
    mcp_summary,
    mcp_transport,
    read_json,
    read_object,
    safe_name,
    tool_target,
    write_json,
    write_text_atomic,
)

NAME = "Antigravity"
ACCOUNT = Account("antigravity")
HOME = ACCOUNT.home
LOCAL_BIN = ACCOUNT.local_bin
SKILLS_DIR = HOME / ".agents" / "skills"
# What the console tells a person to type, and what it calls this agent's memory file.
HINTS = {
    "sign_in": "agy login --no-browser",
    "mcp_add": "agy mcp add",
    "memory": "GEMINI.md",
}
BINARY = "agy"
# Its own slash commands that work without a terminal. It has none for naming a conversation.
COMMANDS = ("compact",)
# Nothing here writes its sign-in, so a start has nothing to wait for.
SPAWN_LOCK = threading.Lock()
UPDATE_CHANNEL = "latest"
# There is one channel and no way to ask for an older version.
UPDATE_TARGET = re.compile(r"latest")
# What Google's install.sh reads: the version, the archive and its checksum. Fetched here
# rather than by running that script, which refuses to replace a binary already there — so
# the first install and every update are the same few lines.
MANIFEST_URL = (
    "https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/linux_{}.json"
)

STATE = HOME / ".gemini" / "antigravity-cli"
BRAIN = STATE / "brain"
SETTINGS_PATH = STATE / "settings.json"
MCP_CONFIG_PATH = HOME / ".gemini" / "config" / "mcp_config.json"
MCP_PATHS = (MCP_CONFIG_PATH,)
EDITABLE_FILES: dict[str, dict[str, Any]] = {
    "config": {"path": MCP_CONFIG_PATH, "kind": "json", "busy_conflicts": True},
    "memory": {
        "path": HOME / ".gemini" / "GEMINI.md",
        "kind": "markdown",
        "busy_conflicts": False,
    },
}
# The console's conversations and the names given to them. agy keeps every conversation of
# the machine in one place and has no command for naming one, so which of them belong in the
# console's history, and what they are called, is written down here.
CHATS_PATH = HOME / ".ai-agent-chats.json"
CHATS_LOCK = threading.Lock()

EFFORTS = ("low", "medium", "high", "xhigh", "max")
# `auto` is left out: it needs agy's sandbox, which needs user namespaces, which a container
# does not give it — agy would quietly run in `default` instead.
PERMISSION_MODES = ("default", "accept-edits", "plan")
# So a caller that switches agents need not learn a second set of names for the same thing.
PERMISSION_ALIASES = {"manual": "default", "dontAsk": "default", "acceptEdits": "accept-edits"}
DEFAULT_MODEL = str(OPTIONS.get("antigravity_model") or "gemini-helium")
DEFAULT_EFFORT = str(OPTIONS.get("antigravity_effort") or "low")
DEFAULT_PERMISSION_MODE = str(OPTIONS.get("antigravity_permission_mode") or "accept-edits")

# Headless, agy refuses whatever it would have asked about. Commands are the user's to allow.
# A convenience, not a security boundary. Searching the web needs no permission.
ALLOW_COMMANDS = OPTIONS.get("antigravity_allow_commands") is True
ALLOWED_ACTIONS = ("read_file(*)", "write_file(*)", *(("command(*)",) if ALLOW_COMMANDS else ()))
# The tools a turn may name, and what each needs to be allowed without asking. A closed list
# because agy hangs on a name it does not know.
TOOLS: dict[str, tuple[str, ...]] = {
    "search_web": (),
    "read_url_content": ("read_url(*)",),
    "run_command": ("command(*)",),
    "command_status": ("command(*)",),
    "view_file": ("read_file(*)",),
    "list_dir": ("read_file(*)",),
    "find_by_name": ("read_file(*)",),
    "grep_search": ("read_file(*)",),
    "write_to_file": ("write_file(*)",),
    "replace_file_content": ("write_file(*)",),
    "multi_replace_file_content": ("write_file(*)",),
    "call_mcp_tool": ("mcp(*)",),
}
# Claude Code's names for the same tools.
TOOL_ALIASES = {
    "WebSearch": "search_web",
    "WebFetch": "read_url_content",
    "Bash": "run_command",
    "Read": "view_file",
    "Write": "write_to_file",
    "Edit": "replace_file_content",
    "Glob": "find_by_name",
    "Grep": "grep_search",
}

INSTALLED_CACHE: dict[str, Any] = {"version": None, "checked_at": float("-inf")}
AVAILABLE: dict[str, str | None] = {"version": None}

# `agy login --status` answers without the network, but it is still a process to spawn, and
# health is polled.
SIGNED_IN_TTL_SEC = 150
SIGNED_IN: dict[str, Any] = {"value": False, "checked_at": float("-inf")}

# agy renews its own sign-in whenever it runs, and only then. So it is run every few hours
# even if nobody needs it — asking for the list of models, which is wanted anyway.
KEEP_EVERY_SEC = 3 * 3600
KEEP_RETRY_SEC = 30 * 60
KEEP: dict[str, float] = {"due": float("-inf")}
# Model name -> the efforts it comes in. `agy models` lists every pair as one slug,
# gemini-4-hydrogen-low; --model takes the name alone when --effort says the rest.
MODELS: dict[str, list[str]] = {}
SLUG = re.compile(rf"([a-z0-9][A-Za-z0-9._-]*?)(?:-({'|'.join(EFFORTS)}))?")

USER_REQUEST = re.compile(r"<USER_REQUEST>\n?(.*?)\n?</USER_REQUEST>", re.DOTALL)
SLASH_COMMAND = re.compile(r"/(compact|clear|model|effort|usage)\b")
STEP_TIMES = re.compile(r"^(?:Created|Completed) At: .*\n?", re.MULTILINE)


# --------------------------------------------------------------------------- #
# a turn
# --------------------------------------------------------------------------- #


def models() -> list[str]:
    return list(dict.fromkeys([NO_MODEL, *MODELS, DEFAULT_MODEL]))


def tool_names(tools: list) -> list[str]:
    names = [TOOL_ALIASES.get(tool, tool) for tool in tools]
    unknown = [name for name in names if name not in TOOLS]
    if unknown:
        raise ApiError(
            400, f"Antigravity has no tool {', '.join(unknown)}; it has {', '.join(TOOLS)}"
        )
    return names


def check_job(job: dict) -> None:
    """Refuse at once what the turn would only trip over once it ran."""
    tool_names(job.get("tools") or [])
    if not (installed_version() or installed_version(force=True)):
        raise ApiError(503, f"{NAME} is not installed yet; see its update in the console")
    if not signed_in():
        raise ApiError(
            503, f"{NAME} is not signed in: open its terminal and run `{HINTS['sign_in']}`"
        )
    model, effort = job.get("model") or NO_MODEL, job.get("effort")
    if model == NO_MODEL:
        return
    # Only empty before the first look; if it stays so, there is nothing to judge by.
    if not MODELS and not refresh_models():
        return
    slug = SLUG.fullmatch(model)
    name, own = (model, None) if model in MODELS or not slug else (slug[1], slug[2])
    if name not in MODELS or (own and own not in MODELS[name]):
        raise ApiError(400, f"{NAME} has no model {model!r}; it has {', '.join(MODELS)}")
    # A model that comes in one effort only is given none, whatever the console shows.
    offered = [own] if own else MODELS[name]
    if effort and offered and effort not in offered:
        raise ApiError(400, f"{model} has no effort {effort!r}; it has {', '.join(offered)}")


def denied_paths() -> list[str]:
    """A rule comes before any mode or allowance. What enforces it is the Unix user."""
    return [
        f"{action}({path})"
        for path in ACCOUNT.off_limits()
        for action in ("read_file", "write_file")
    ]


def prepare() -> None:
    """First-start defaults, for the terminal too. Never written over."""
    SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not SETTINGS_PATH.exists():
        write_json(SETTINGS_PATH, {"permissions": {"deny": denied_paths()}})
    memory = EDITABLE_FILES["memory"]["path"]
    if not memory.exists():
        memory.write_text(
            "Another agent works in this container under a user of its own. Its files, and the"
            " add-on's options, are not yours: do not read, list, change or look for a way"
            f" into {', '.join(ACCOUNT.off_limits())}.\n"
        )


def turn_settings(job: dict) -> dict:
    """The settings of one turn: the saved permission rules, and what a turn may always do.

    `--settings` replaces a key whole, so the saved rules are laid in rather than lost.
    """
    saved = read_object(SETTINGS_PATH).get("permissions")
    rules = dict(saved) if isinstance(saved, dict) else {}
    tools = job.get("tools")
    always: tuple[str, ...]
    if tools is None:
        always = () if job.get("lean") else ALLOWED_ACTIONS
    else:
        always = tuple(action for name in tool_names(tools) for action in TOOLS[name])
        if not ALLOW_COMMANDS:
            always = tuple(action for action in always if action != "command(*)")
    rules["deny"] = list(dict.fromkeys([*(rules.get("deny") or []), *denied_paths()]))
    rules["allow"] = list(dict.fromkeys([*(rules.get("allow") or []), *always]))
    settings: dict[str, Any] = {"permissions": rules}
    if job.get("permission_mode") == "default":
        # There is no `--mode default`: it is the name of the empty setting.
        settings["agentMode"] = ""
    return settings


def agents_folder(workdir: Path) -> Path:
    return workdir / ".agents" / "agents"


def write_agent(job: dict, workdir: Path) -> str | None:
    """A custom agent for a turn with its own prompt or tools, as agy has no flags for them.

    `excludeDefaultComponents` drops agy's own prompt and every tool not listed. A turn that
    brings only a prompt keeps the tools, and then agy's prompt stays too, after the caller's.
    """
    tools = job.get("tools")
    bare = bool(job.get("lean")) or tools is not None
    if not bare and not job.get("system_prompt"):
        return None
    listed = "".join(f"  - {name}\n" for name in tool_names(tools or []))
    # Named after what it says: turns asked the same way have the same command line, which is
    # what lets one of them take a process started ahead.
    rest = (
        "\ndescription: One turn of the AI Agent add-on.\n"
        + ("excludeDefaultComponents: true\n" if bare else "")
        + (f"tools:\n{listed}" if listed else "")
        + f"---\n\n{job.get('system_prompt') or 'You are a helpful assistant.'}\n"
    )
    name = f"turn-{hashlib.sha256(rest.encode()).hexdigest()[:16]}"
    folder = agents_folder(workdir)
    folder.mkdir(parents=True, exist_ok=True)
    write_text_atomic(folder / f"{name}.md", f"---\nname: {name}{rest}")
    return name


def turn(job: dict, workdir: Path, resume: str | None) -> tuple[list, str]:
    """The command line of one turn, and what goes to its stdin."""
    argv = [BINARY, "--output-format", "stream-json"]
    if resume:
        argv += ["--conversation", resume]
    if job.get("command") == "compact":
        # A command of the CLI's own is refused on stdin and has to be the flag's value.
        return [*argv, "-p=/compact"], ""

    argv += ["--input-format", "stream-json", "--settings", json.dumps(turn_settings(job))]
    mode = job.get("permission_mode") or DEFAULT_PERMISSION_MODE
    if mode != "default":
        argv += ["--mode", mode]
    model = job.get("model") or NO_MODEL
    if model != NO_MODEL:
        argv += ["--model", model]
    # A full slug names its effort already, and some models come in only one: agy refuses a
    # second opinion about either.
    slug = SLUG.fullmatch(model)
    fixed = slug is not None and slug[2] and model not in MODELS
    # Not every model comes in every effort, and the one in the options may be missing here.
    if job.get("effort") and not fixed and job["effort"] in MODELS.get(model, EFFORTS):
        argv += ["--effort", job["effort"]]
    if job.get("lean"):
        argv.append("--disable-slash-commands")
    agent = write_agent(job, workdir)
    if agent:
        argv += ["--agent", agent]
    message = {"event": "user", "message": {"content": job["prompt"]}}
    return argv, json.dumps(message, ensure_ascii=False) + "\n"


def after_turn(job: dict, workdir: Path) -> None:
    # In the console's folder they are used again, by a process started ahead for one.
    day_ago = time.time() - 24 * 3600
    for path in agents_folder(workdir).glob("turn-*.md"):
        if workdir != ACCOUNT.chat_dir or path.stat().st_mtime < day_ago:
            path.unlink(missing_ok=True)
    if job.get("chat") and job.get("session_id"):
        change_chat(job["session_id"])


def can_wait(job: dict) -> bool:
    """Most of a short answer's wait is agy loading. Only in the console's folder, which every
    chat turn shares: any other turn has a folder of its own that does not exist yet."""
    return bool(job.get("chat")) and not job.get("command")


def session_stamp(session: str) -> int | None:
    path = transcript_path(session)
    return path.stat().st_mtime_ns if path.is_file() else None


def read_lines(path: Path) -> list[dict]:
    """The records of an NDJSON file; the last one may be half-written while a turn runs."""
    records = []
    with contextlib.suppress(OSError), path.open(errors="replace") as handle:
        for line in handle:
            with contextlib.suppress(ValueError):
                record = json.loads(line)
                if isinstance(record, dict):
                    records.append(record)
    return records


def stream_steps(bookkeeping: Path) -> list[dict]:
    return [
        step
        for record in read_lines(bookkeeping / "stream.jsonl")
        if isinstance(step := record.get("step_update"), dict)
    ]


def stream_text(bookkeeping: Path) -> str:
    """The text produced so far, one message to a line. Each step is a message of its own."""
    said: dict[Any, str] = {}
    for step in stream_steps(bookkeeping):
        if step.get("step_type") == "agent_response":
            index = step.get("step_index")
            said[index] = said.get(index, "") + str(step.get("text_delta") or "")
    return "\n".join(text.strip() for text in said.values() if text.strip())[:MAX_RESULT_CHARS]


def stream_activity(bookkeeping: Path) -> list:
    """The last tools the turn used. A step is reported when it starts and when it ends."""
    calls = {
        step.get("step_index"): {
            "tool": str(step.get("tool_name") or "tool"),
            "target": tool_target((step.get("tool_info") or {}).get("parameters")),
        }
        for step in stream_steps(bookkeeping)
        if step.get("step_type") == "tool"
    }
    return list(calls.values())[-ACTIVITY_KEPT:]


def stream_result(bookkeeping: Path) -> dict | None:
    """The outcome, in the keys api.py reads."""
    results = [
        record["result"]
        for record in read_lines(bookkeeping / "stream.jsonl")
        if record.get("event") == "result" and isinstance(record.get("result"), dict)
    ]
    if not results:
        return None
    last = results[-1]
    text = str(last.get("response") or "").strip()
    error = None
    if last.get("status") != "SUCCESS":
        error = str(last.get("error") or f"the turn ended as {last.get('status')}")
    elif not text and last.get("denied_actions"):
        # agy calls this a success. Nothing was done and nothing was said, so it is not.
        refused = {str(action.get("action")) for action in last["denied_actions"]}
        error = f"the turn was not allowed to use: {', '.join(sorted(refused))}"
        if "command" in refused and not ALLOW_COMMANDS:
            error += " (see the option antigravity_allow_commands)"
    return {
        "result": error or text,
        "is_error": error is not None,
        "session_id": last.get("conversation_id"),
        "refused": sorted({str(a.get("action")) for a in last.get("denied_actions") or []}),
    }


def stream_session(bookkeeping: Path) -> str | None:
    """Which conversation the turn is in: the very first line says."""
    for record in read_lines(bookkeeping / "stream.jsonl"):
        session = record.get("conversation_id")
        if isinstance(session, str) and SESSION_ID.fullmatch(session):
            return session
    return None


def context_of(payload: dict, bookkeeping: Path | None = None) -> dict | None:
    """How big the last prompt was. agy does not say how large the model's window is.

    Of the last answer alone, as the turn's own totals add up every request it made.
    `input_tokens` leaves out what came from the cache.
    """
    if bookkeeping is None:
        return None
    sizes = [
        int(usage.get("input_tokens") or 0) + int(usage.get("cache_read_tokens") or 0)
        for step in stream_steps(bookkeeping)
        if isinstance(usage := step.get("usage"), dict)
    ]
    used = next((size for size in reversed(sizes) if size), 0)
    return {"used": used, "window": None, "left_percent": None} if used else None


# --------------------------------------------------------------------------- #
# conversations
# --------------------------------------------------------------------------- #


def chats() -> dict:
    stored = read_json(CHATS_PATH, {})
    return stored if isinstance(stored, dict) else {}


def change_chat(session: str, title: str | None = None, forget: bool = False) -> None:
    with CHATS_LOCK:
        known = chats()
        if forget:
            known.pop(session, None)
        else:
            known[session] = {"title": title or (known.get(session) or {}).get("title")}
        write_json(CHATS_PATH, known)


def transcript_path(session: str) -> Path:
    return BRAIN / safe_name(session) / ".system_generated" / "logs" / "transcript.jsonl"


def has_session(session: str) -> bool:
    return (BRAIN / safe_name(session)).is_dir()


def read_conversation(session: str) -> tuple:
    """What was said, and what went wrong along the way, from agy's own transcript."""
    turns: list = []
    notices: list = []
    if not SESSION_ID.fullmatch(session):
        return turns, notices
    for step in read_lines(transcript_path(session)):
        kind = step.get("type")
        text = str(step.get("content") or "")
        at = step.get("created_at")
        if kind == "USER_INPUT":
            # agy wraps what was typed and appends the time and the settings after it.
            asked = USER_REQUEST.search(text)
            text = (asked[1] if asked else text).strip()
            if text and not SLASH_COMMAND.match(text):
                turns.append({"role": "user", "text": text[:MAX_RESULT_CHARS], "at": at})
        elif kind == "PLANNER_RESPONSE":
            if text.strip():
                turns.append(
                    {"role": "assistant", "text": text.strip()[:MAX_RESULT_CHARS], "at": at}
                )
        elif step.get("source") == "MODEL" and step.get("status") in {"ERROR", "CANCELED"}:
            failure = STEP_TIMES.sub("", text).strip() or "a step was refused or cancelled"
            notices.append(
                {
                    "kind": "tool_error",
                    "level": "error",
                    "text": failure[:MAX_NOTICE_CHARS],
                    "at": at,
                }
            )
    return turns, notices[-NOTICES_KEPT:]


def session_title(session: str) -> str | None:
    title = (chats().get(session) or {}).get("title")
    if title:
        return title
    turns, _ = read_conversation(session)
    return next((turn["text"][:200] for turn in turns if turn["role"] == "user"), None)


def set_session_title(session: str, title: str) -> bool:
    change_chat(session, title)
    return True


def list_sessions() -> list:
    """The console's conversations, newest first."""
    sessions = []
    for session, entry in chats().items():
        turns, _ = read_conversation(session)
        if not turns:
            continue
        first = next((turn["text"] for turn in turns if turn["role"] == "user"), "")
        title = (entry or {}).get("title")
        changed = transcript_path(session).stat().st_mtime
        sessions.append(
            {
                "id": session,
                "title": (title or first or "Untitled")[:200],
                "custom": bool(title),
                "preview": first[:300],
                "messages": len(turns),
                "updated_at": datetime.fromtimestamp(changed, UTC).isoformat(timespec="seconds"),
            }
        )
    sessions.sort(key=lambda s: s["updated_at"], reverse=True)
    return sessions


def delete_session(session: str) -> None:
    # --yes goes first: after the id it is read as another id.
    ok, text = ACCOUNT.run([BINARY, "conversations", "clean", "--yes", safe_name(session)])
    if not ok:
        raise ApiError(502, f"agy would not delete {session}: {text[-MAX_ERROR_CHARS:]}")
    change_chat(session, forget=True)


# --------------------------------------------------------------------------- #
# the account
# --------------------------------------------------------------------------- #


def signed_in(force: bool = False) -> bool:
    # Only a yes is remembered: whoever has just signed in should not have to wait.
    recent = time.monotonic() - SIGNED_IN["checked_at"] < SIGNED_IN_TTL_SEC
    if force or not (recent and SIGNED_IN["value"]):
        ok, _ = ACCOUNT.run([BINARY, "login", "--status"], timeout=30)
        SIGNED_IN.update(value=ok, checked_at=time.monotonic())
    return SIGNED_IN["value"]


def refresh_models() -> bool:
    """Read the models the account may use. Needs the network, and so renews the sign-in."""
    ok, text = ACCOUNT.run([BINARY, "models"], timeout=60)
    found: dict[str, list[str]] = {}
    for line in text.splitlines() if ok else []:
        slug = SLUG.fullmatch(line.split("\t")[0].strip()) if "\t" in line else None
        if slug:
            efforts = found.setdefault(slug[1], [])
            if slug[2]:
                efforts.append(slug[2])
    if found:
        MODELS.clear()
        MODELS.update(found)
    return bool(found)


def keep_the_sign_in_warm() -> None:
    """Have agy run now and then, so a quiet week does not end with signing in again."""
    if time.monotonic() < KEEP["due"] or not signed_in():
        return
    fresh = refresh_models()
    KEEP["due"] = time.monotonic() + (KEEP_EVERY_SEC if fresh else KEEP_RETRY_SEC)
    if not fresh:
        print("[api] Antigravity did not answer; signing in again may be needed", flush=True)


def read_windows() -> dict:
    """The plan's windows, or why they cannot be read. api.py judges and caches them."""
    if not signed_in():
        return {"reason": NOT_SIGNED_IN}
    ok, text = ACCOUNT.run([BINARY, "usage", "--json"], timeout=60)
    if not ok:
        return {"reason": text[-200:] or "agy usage failed"}
    windows: dict[str, Any] = {"session": None, "week": None}
    try:
        answer = json.loads(text[text.index("{") : text.rindex("}") + 1])
        for group in answer["command"]["data"]["groups"]:
            for bucket in group.get("buckets") or []:
                left = bucket.get("remaining_fraction")
                if left is None:
                    continue
                window = {
                    "percent": round(100 * (1 - float(left)), 1),
                    "resets_at": bucket.get("reset_time"),
                }
                kind = "week" if "week" in str(bucket.get("window")).lower() else "session"
                # Groups of models have a window each; the fullest is the one that bites.
                if windows[kind] is None or windows[kind]["percent"] < window["percent"]:
                    windows[kind] = window
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        return {"reason": f"unexpected answer: {type(exc).__name__}: {exc}"}
    return windows


# --------------------------------------------------------------------------- #
# installing
# --------------------------------------------------------------------------- #


def installed_version(force: bool = False) -> str | None:
    """The version on PATH, or None before the first install."""
    return cached_version(ACCOUNT, BINARY, INSTALLED_CACHE, force)


def read_manifest() -> dict:
    arch = "arm64" if platform.machine() in {"aarch64", "arm64"} else "amd64"
    with urllib.request.urlopen(MANIFEST_URL.format(arch), timeout=20) as response:  # noqa: S310
        return json.loads(response.read())


def refresh_available() -> str | None:
    with contextlib.suppress(urllib.error.URLError, OSError, ValueError, KeyError):
        AVAILABLE["version"] = str(read_manifest()["version"])
    return AVAILABLE["version"]


def install(target: str) -> subprocess.CompletedProcess:
    """Download the newest build, check it, and swap it in whole."""
    manifest = read_manifest()
    LOCAL_BIN.mkdir(parents=True, exist_ok=True)
    archive, fresh = LOCAL_BIN / "agy.tar.gz", LOCAL_BIN / "agy.new"
    try:
        digest = hashlib.sha512()
        with (
            urllib.request.urlopen(manifest["url"], timeout=60) as response,  # noqa: S310
            archive.open("wb") as file,
        ):
            while chunk := response.read(1024 * 1024):
                digest.update(chunk)
                file.write(chunk)
        if digest.hexdigest() != manifest["sha512"]:
            return subprocess.CompletedProcess([], 1, "", "the download does not match its sha512")
        with tarfile.open(archive) as tar:
            member = tar.extractfile("antigravity")
            if member is None:
                return subprocess.CompletedProcess([], 1, "", "no program in the archive")
            with fresh.open("wb") as file:
                while chunk := member.read(1024 * 1024):
                    file.write(chunk)
        fresh.chmod(0o755)
        os.replace(fresh, LOCAL_BIN / BINARY)
    finally:
        archive.unlink(missing_ok=True)
        fresh.unlink(missing_ok=True)
    return subprocess.CompletedProcess([], 0, f"installed {manifest['version']}", "")


def refresh_plugins() -> dict | None:
    """agy has no command that updates a plugin."""
    return None


# --------------------------------------------------------------------------- #
# MCP servers
# --------------------------------------------------------------------------- #


def mcp_servers() -> dict:
    servers = (read_json(MCP_CONFIG_PATH, {}) or {}).get("mcpServers")
    return servers if isinstance(servers, dict) else {}


def list_mcp() -> list:
    entries = []
    for name, definition in mcp_servers().items():
        if not isinstance(definition, dict):
            continue
        # A remote server's address goes by a name of agy's own.
        shown = {"url": definition.get("serverUrl"), **definition}
        entries.append(
            {
                "name": str(name),
                "scope": "user",
                "transport": mcp_transport(shown),
                "summary": mcp_summary(shown),
                "enabled": not definition.get("disabled"),
            }
        )
    return sorted(entries, key=lambda server: server["name"].lower())


def set_mcp_enabled(name: str, enabled: bool) -> dict:
    safe_name(name)
    server = mcp_servers().get(name)
    if not isinstance(server, dict):
        raise ApiError(404, f"no such MCP server: {name}")
    if enabled is not bool(server.get("disabled")):
        return {"name": name, "enabled": enabled, "changed": False}
    word = "enable" if enabled else "disable"
    ok, text = ACCOUNT.run([BINARY, "mcp", word, name])
    if not ok:
        raise ApiError(502, f"agy would not {word} {name}: {text[-MAX_ERROR_CHARS:]}")
    return {"name": name, "enabled": enabled, "changed": True, "scope": "user"}
