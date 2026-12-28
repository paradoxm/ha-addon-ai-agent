"""Claude Code: how it is started, read, signed in, updated and configured.

One of the agent modules. api.py calls the same names on each of them; see AGENTS there.
"""

import contextlib
import json
import os
import re
import shutil
import subprocess
import tempfile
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
    SAFE_MODEL,
    SAFE_NAME,
    SESSION_ID,
    SETTINGS_LOCK,
    USAGE_TTL_SEC,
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
)

NAME = "Claude Code"
ACCOUNT = Account("claude")
HOME = ACCOUNT.home
CHAT_DIR = ACCOUNT.chat_dir
SKILLS_DIR = HOME / ".claude" / "skills"
# Slash commands of its own that work without a terminal; the value form needs 2.1.205+.
COMMANDS = ("compact",)
# What the console tells a person to type, and what it calls this agent's memory file.
HINTS = {"sign_in": "claude", "mcp_add": "claude mcp add", "memory": "CLAUDE.md"}

# `claude install` writes here, on the persistent volume, so an update outlives a
# restart. Nothing is packaged in the image: the first start installs it.
BINARY = "claude"
# Anthropic's own installer, used once, when there is no CLI yet to install itself.
INSTALLER_URL = "https://claude.ai/install.sh"

# The channel path returns a bare version string, so the available version can be
# read without downloading anything.
RELEASES_URL = "https://downloads.claude.ai/claude-code-releases"

# What the account's own clients read to draw the usage bars: how much of the
# five-hour window and of the week is gone, and when each resets. Undocumented, so it
# is treated as best-effort throughout — a caller is told "unavailable" rather than
# being handed a guess, and nothing here refuses to run because this could not be
# read. The credentials are the CLI's own, which is what makes the answer this
# account's own usage.
USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
CREDENTIALS_PATH = HOME / ".claude" / ".credentials.json"

# The access token in that file lives about eight hours. The CLI renews it from the
# refresh token beside it whenever one of its own requests comes back 401 — but nothing
# here runs the CLI, so an add-on left alone overnight woke up with a spent token, read
# 401 from then on, and the guard went blind with it. So the same renewal is done here,
# with the CLI's own endpoint and its own file written back whole.
TOKEN_URL = "https://platform.claude.com/v1/oauth/token"  # noqa: S105 - an address, not a secret
# The CLI's public client. Taken from the file when it records one, because the file is
# the account's own truth and this constant is only a last resort.
OAUTH_CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
# Renewed a little early, so a reading is not spent discovering the token died.
TOKEN_MARGIN_SEC = 5 * 60
# Two renewals racing spend the same refresh token twice, and the loser is signed out
# rather than renewed. This one keeps the add-on's own threads to one renewal at a time;
# the CLI is kept out by the file lock below, which is the one it takes itself.
CREDENTIALS_LOCK = threading.Lock()
# Held only across the start of a turn, so a renewal of ours that is under way finishes
# writing before the CLI reads the file. Once it runs, the two keep out of each other's
# renewals through the CLI's file lock.
SPAWN_LOCK = CREDENTIALS_LOCK
# What the CLI holds while it renews: a directory made with mkdir, which either succeeds
# or finds somebody else there — proper-lockfile's scheme, and a second, older one next to
# `~/.claude` itself. Both are taken, because the CLI takes both. A holder refreshes the
# directory's mtime every few seconds, so one left alone for a minute is a dead holder's.
CLI_REFRESH_LOCKS = (
    HOME / ".claude" / ".oauth_refresh.lock",
    Path(f"{HOME / '.claude'}.lock"),
)
CLI_LOCK_STALE_SEC = 60
# The CLI's own patience with a lock somebody else holds: five tries a second or two apart.
CLI_LOCK_TRIES = 5
# `[0-9]`, not `\d`: `\d` matches other scripts' digits, which int() then accepts.
UPDATE_TARGET = re.compile(r"latest|stable|[0-9]+(\.[0-9]+)*")
MODEL_ALIASES = (NO_MODEL, "opus", "sonnet", "haiku", "fable")
# Exactly what `claude --effort` documents. Anything else is refused rather than
# handed to the CLI, where an unknown value aborts the run.
EFFORTS = ("low", "medium", "high", "xhigh", "max")
# The modes Claude Code documents. bypassPermissions is deliberately absent: it
# removes every check, and this container holds the account credentials.
#
# `manual` rather than `default`: that is the name the CLI, the extensions and the
# apps all use for the review-everything mode. `default` remains its config value
# and the CLI accepts either, so it stays valid for an API caller — but only one of
# the two is offered, since a list showing both names for one mode is worse than
# either name alone. The alias needs Claude Code 2.1.200+.
PERMISSION_MODES = ("manual", "plan", "acceptEdits", "auto", "dontAsk")
PERMISSION_ALIASES = {"default": "manual"}
VERSION_ONLY = re.compile(r"[0-9]+(\.[0-9]+)*")
DEFAULT_MODEL = str(OPTIONS.get("claude_model") or NO_MODEL)
UPDATE_CHANNEL = str(OPTIONS.get("update_channel") or "latest")
DEFAULT_EFFORT = str(OPTIONS.get("claude_effort") or "")
# Plugins claude.ai hands an account — an organisation's, typically — come switched on, and
# each carries skills into every turn. Off unless asked for: see keep_synced_plugins_off.
SYNCED_PLUGINS = bool(OPTIONS.get("synced_plugins", False))
DEFAULT_PERMISSION_MODE = str(OPTIONS.get("claude_permission_mode") or "manual")
# Claude Code's own MCP configuration. Read from the files the CLI writes, because
# `claude mcp list` prints a health-checked table rather than anything parseable, and
# written through the CLI, because the format is its own.
#
#   ~/.claude.json      mcpServers                     -> every conversation ("user")
#                       projects/<cwd>/mcpServers      -> this folder only ("local")
#   <cwd>/.mcp.json     mcpServers                     -> shared with the folder ("project")
CLI_CONFIG_PATH = HOME / ".claude.json"
PROJECT_MCP_PATH = CHAT_DIR / ".mcp.json"
# Ours, and the reason a switch is a switch: a server turned off is lifted out of the
# CLI's config and kept here whole, so turning it back on restores it as it was
# rather than asking for the command and the secrets again.
MCP_OFF_PATH = HOME / ".ai-agent-mcp-off.json"
MCP_PATHS = (CLI_CONFIG_PATH, PROJECT_MCP_PATH)
MCP_SCOPES = ("user", "local", "project")

# The two files this add-on will show and let you edit, by key. A fixed list rather
# than a path parameter: the point is these files, not a file browser rooted at /data.
EDITABLE_FILES: dict[str, dict[str, Any]] = {
    "config": {
        "path": CLI_CONFIG_PATH,
        "kind": "json",
        # The CLI rewrites this itself, so a save while it is working could land on
        # top of its own change. Refused rather than risked.
        "busy_conflicts": True,
    },
    "memory": {
        "path": HOME / ".claude" / "CLAUDE.md",
        "kind": "markdown",
        "busy_conflicts": False,
    },
}
# Claude Code's own user settings, which is where permission rules live.
SETTINGS_PATH = HOME / ".claude" / "settings.json"
# The built-in tools every turn may use without asking. Skills run their own scripts, so
# Bash has to be among them — a convenience for the agent, not a security boundary; see
# the module docstring.
ALLOWED_TOOLS = ["Bash", "Read", "Write", "Edit", "Glob", "Grep", "WebSearch"]
SLASH_COMMAND = re.compile(r"/(compact|rename|clear|model|effort)\b")

# Claude Code records far more than the conversation. A slash command, its output,
# an injected reminder, the `!` bash mode, a subagent's notifications and a failed
# tool all arrive as ordinary `user` records — so `/rename` alone puts three of
# them in the transcript. None is anything the person typed, and none belongs in
# the chat window. The list comes from reading real transcripts, not from guessing.
MACHINERY = re.compile(
    r"\s*<(?:local-command-caveat|command-name|command-message|command-args"
    r"|local-command-stdout|local-command-stderr|persisted-output|system-reminder"
    r"|bash-input|bash-stdout|bash-stderr|task-notification|tool_use_error)>"
)
# A real message can carry one of these appended to it, so the span is cut out and
# whatever the person actually wrote is kept.
REMINDER_SPAN = re.compile(r"<system-reminder>.*?</system-reminder>\s*", re.DOTALL)
TOOL_ERROR = re.compile(r"</?tool_use_error>", re.DOTALL)
# What Claude Code puts in `message.model` for a message it wrote itself rather
# than one the model produced. In headless mode a slash command is answered with a
# synthetic "No response requested.", which is bookkeeping and not a reply; the API
# errors among them are worth seeing, but beside the conversation rather than in it.
SYNTHETIC_MODEL = "<synthetic>"
# The CLI's own notices carry a severity; `info` is bookkeeping such as turn
# timings, which is not worth anyone's attention.
NOTICE_LEVELS = {"warning", "error"}


def synced_plugin_ids() -> set[str]:
    """`<name>@synced` for every plugin claude.ai has synced into this home.

    Named from the manifest rather than the directory, which can carry a generation suffix
    (`figma~g2`) the plugin's id does not.
    """
    ids = set()
    for manifest in (HOME / ".claude" / "plugins" / "synced").glob("*/manifest.json"):
        plugins = (read_json(manifest, {}) or {}).get("plugins")
        for plugin in plugins if isinstance(plugins, list) else []:
            name = plugin.get("name") if isinstance(plugin, dict) else None
            if isinstance(name, str) and SAFE_NAME.fullmatch(name):
                ids.add(f"{name}@synced")
    return ids


def keep_synced_plugins_off() -> list[str]:
    """Switch off synced plugins nobody has decided about yet; the ids switched off.

    A plugin already named in `enabledPlugins` is left as it is, whichever way: switching
    one back on by hand is a decision, and this only fills in the default. Called before
    every turn, because the CLI syncs new ones while it runs — a plugin that arrives during
    one turn is off from the next.
    """
    if SYNCED_PLUGINS:
        return []
    with SETTINGS_LOCK:
        try:
            settings = read_object(SETTINGS_PATH)
        except ApiError as exc:
            print(f"[api] synced plugins left as they are: {exc.message}", flush=True)
            return []
        enabled = settings.get("enabledPlugins")
        enabled = enabled if isinstance(enabled, dict) else {}
        new = sorted(synced_plugin_ids() - set(enabled))
        if new:
            settings["enabledPlugins"] = {**enabled, **dict.fromkeys(new, False)}
            SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
            write_json(SETTINGS_PATH, settings)
            print(f"[api] synced plugins switched off: {', '.join(new)}", flush=True)
    return new


def sessions_dir() -> Path | None:
    """Where Claude Code keeps this directory's transcripts.

    It derives the folder name from the working directory, replacing everything
    that is not alphanumeric with a dash. Rather than rely on that rule, the
    computed name is checked first and the whole projects folder scanned as a
    fallback, so a change in the CLI's naming cannot silently empty the history.
    """
    root = HOME / ".claude" / "projects"
    guess = root / re.sub(r"[^A-Za-z0-9]", "-", str(CHAT_DIR))
    if guess.is_dir():
        return guess
    if not root.is_dir():
        return None
    for path in root.iterdir():
        if path.is_dir() and path.name.endswith(re.sub(r"[^A-Za-z0-9]", "-", CHAT_DIR.name)):
            return path
    return None


def block_text(content) -> str:
    """The visible text of a transcript message, without thinking or tool calls."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = [
        block.get("text", "")
        for block in content
        if isinstance(block, dict) and block.get("type") == "text"
    ]
    return "\n".join(part for part in parts if part).strip()


def block_errors(content) -> list:
    """The text of any failed tool call in one message.

    A tool failure is not a text block, so it never reaches `block_text`: the CLI
    records it as a tool result carrying `is_error`. These are worth showing, but
    beside the conversation rather than in it — they are about the run, not about
    what was said.
    """
    if not isinstance(content, list):
        return []
    errors = []
    for block in content:
        if not isinstance(block, dict) or not block.get("is_error"):
            continue
        body = block.get("content")
        if isinstance(body, list):
            body = "\n".join(part.get("text", "") for part in body if isinstance(part, dict))
        text = TOOL_ERROR.sub("", str(body or "")).strip()
        if text:
            errors.append(text)
    return errors


def notice_of(record: dict) -> dict | None:
    """One of the CLI's own warnings, if this record is one.

    Claude Code reports things like a refused request or an unknown command as
    `system` records with a `level`, which is how the add-on can surface them
    without inventing a channel of its own.
    """
    if record.get("type") != "system" or record.get("level") not in NOTICE_LEVELS:
        return None
    text = str(record.get("content") or "").strip()
    explanation = str(record.get("apiRefusalExplanation") or "").strip()
    text = "\n\n".join(part for part in (text, explanation) if part)
    if not text:
        return None
    return {
        "kind": str(record.get("subtype") or "notice"),
        "level": record.get("level"),
        "text": text[:MAX_NOTICE_CHARS],
        "at": record.get("timestamp"),
    }


def read_conversation(session: str) -> tuple:
    """One conversation, read from Claude Code's own transcript.

    Returns what was said and, separately, what went wrong along the way. One pass
    for both: this is re-read on every poll of the chat, and a long conversation's
    transcript is not small.
    """
    directory = sessions_dir()
    checked = SESSION_ID.fullmatch(session)
    if not directory or not checked:
        return [], []
    # The id is checked here and not only at the routes, because it is about to be
    # joined onto a path.
    path = directory / f"{checked.group()}.jsonl"
    if not path.is_file():
        return [], []

    turns: list = []
    notices: list = []
    with path.open(errors="replace") as handle:
        for line in handle:
            try:
                record = json.loads(line)
            except ValueError:
                continue

            notice = notice_of(record)
            if notice:
                notices.append(notice)
                continue

            if record.get("type") not in {"user", "assistant"}:
                continue
            # Subagent chatter belongs to the run, not to the conversation.
            if record.get("isSidechain"):
                continue
            message = record.get("message") or {}
            content = message.get("content")

            # A message the CLI wrote itself is not a reply. `/rename` in headless
            # mode is answered with "No response requested.", which was showing up
            # as something Claude had said. An API error is synthetic too, and that
            # one is worth keeping — as a notice.
            if message.get("model") == SYNTHETIC_MODEL:
                if record.get("isApiErrorMessage"):
                    notices.append(
                        {
                            "kind": "api_error",
                            "level": "error",
                            "text": block_text(content)[:MAX_NOTICE_CHARS],
                            "at": record.get("timestamp"),
                        }
                    )
                continue

            for failure in block_errors(content):
                notices.append(
                    {
                        "kind": "tool_error",
                        "level": "error",
                        "text": failure[:MAX_NOTICE_CHARS],
                        "at": record.get("timestamp"),
                    }
                )

            text = REMINDER_SPAN.sub("", block_text(content)).strip()
            if not text:
                continue
            # A slash command and everything the CLI wraps in a tag of its own are
            # instructions and machinery, not lines of the conversation.
            if message.get("role") == "user" and (
                SLASH_COMMAND.match(text) or MACHINERY.match(text)
            ):
                continue
            turns.append(
                {
                    "role": message.get("role") or record["type"],
                    "text": text[:MAX_RESULT_CHARS],
                    "at": record.get("timestamp"),
                }
            )
    return turns, notices[-NOTICES_KEPT:]


def scan_session(path: Path) -> dict | None:
    """Title, first prompt and message count for one transcript.

    Shared by the history list and by the header, so a title is picked the same way
    in both: one the user set with /rename wins over the one Claude generated.
    """
    title = ai_title = first_prompt = None
    messages = 0
    try:
        with path.open(errors="replace") as handle:
            for line in handle:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                kind = record.get("type")
                if kind == "custom-title":
                    title = record.get("customTitle") or title
                elif kind == "ai-title":
                    ai_title = record.get("aiTitle") or ai_title
                elif kind in {"user", "assistant"} and not record.get("isSidechain"):
                    message = record.get("message") or {}
                    if message.get("model") == SYNTHETIC_MODEL:
                        continue
                    text = block_text(message.get("content"))
                    text = REMINDER_SPAN.sub("", text or "").strip()
                    # A slash command, its output and the CLI's other machinery are
                    # not messages: counting them made a conversation holding only a
                    # /rename look like one worth listing, and previewing them showed
                    # "<command-name>/rename</command-name>" as the first thing said.
                    if not text or (
                        kind == "user" and (SLASH_COMMAND.match(text) or MACHINERY.match(text))
                    ):
                        continue
                    messages += 1
                    if kind == "user" and first_prompt is None:
                        first_prompt = text
        stat = path.stat()
    except OSError:
        return None

    return {
        "id": path.stem,
        "title": (title or ai_title or first_prompt or "Untitled")[:200],
        "custom": bool(title),
        "preview": (first_prompt or "")[:300],
        "messages": messages,
        "updated_at": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(timespec="seconds"),
    }


def session_title(session: str) -> str | None:
    """The name of one conversation, for the header."""
    directory = sessions_dir()
    if not directory or not session:
        return None
    path = directory / f"{session}.jsonl"
    if not path.is_file():
        return None
    scanned = scan_session(path)
    return scanned["title"] if scanned and scanned["messages"] else None


def set_session_title(session: str, title: str) -> bool:
    """Name a conversation without spending a turn on it.

    The name lives in the transcript, as the `custom-title` record `/rename` writes — so
    writing that record is all renaming is, and `scan_session` above reads it back. Doing
    it here rather than by asking the CLI is what lets a conversation be named while its
    first turn is still running: a `/rename` turn would queue behind that turn and arrive
    hours later, and would spend a request from the plan's allowance saying something the
    file already holds.

    False when there is no transcript to name — a job that is not a chat turn keeps its
    conversation somewhere else entirely, and naming it would mean nothing.
    """
    directory = sessions_dir()
    path = directory / f"{safe_name(session)}.jsonl" if directory else None
    if path is None or not path.is_file():
        return False
    # Written as the CLI writes it: one line, and not ascii-escaped. The title arrives
    # already collapsed and capped — see `create_job`, which is where it is let in.
    record = {"type": "custom-title", "customTitle": title, "sessionId": session}
    with path.open("a") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return True


def list_sessions() -> list:
    """Every conversation in this directory, newest first, with Claude's own title."""
    directory = sessions_dir()
    if not directory:
        return []

    sessions = []
    for path in directory.glob("*.jsonl"):
        if not SESSION_ID.fullmatch(path.stem):
            continue
        scanned = scan_session(path)
        if scanned and scanned["messages"]:
            sessions.append(scanned)
    sessions.sort(key=lambda s: s["updated_at"], reverse=True)
    return sessions


def prompt_size(usage) -> int:
    """The size of one request's prompt: everything the model was sent to read."""
    if not isinstance(usage, dict):
        return 0
    return sum(
        int(usage.get(key) or 0)
        for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    )


def last_prompt_size(bookkeeping: Path) -> int:
    """How big the conversation had grown by the last thing the CLI said.

    The turn's own totals cannot answer this: they add up every request it made, so a
    turn that asked twenty times reports twenty prompts' worth and sails past the
    window — 1.1M of 1M, as the console showed. What fills the window is the *last*
    prompt, which is the last assistant record's usage. Subagents are skipped: they
    read their own context, not this conversation's.
    """
    path = bookkeeping / "stream.jsonl"
    if not path.is_file():
        return 0

    size = 0
    try:
        with path.open(errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue  # half-written while the turn runs
                if record.get("type") != "assistant" or record.get("parent_tool_use_id"):
                    continue
                found = prompt_size((record.get("message") or {}).get("usage"))
                if found:
                    size = found
    except OSError:
        return 0
    return size


def context_of(payload: dict, bookkeeping: Path | None = None) -> dict | None:
    """How much of the context window the conversation fills.

    The limit comes from the CLI's own report — `modelUsage[...].contextWindow` — so
    nothing is hardcoded per model, and the smaller helper models it uses for side
    tasks are ignored. The size comes from the last request rather than from the
    turn's totals; see last_prompt_size.
    """
    usage = payload.get("usage")
    models = payload.get("modelUsage")
    if not isinstance(usage, dict) or not isinstance(models, dict):
        return None

    used = (last_prompt_size(bookkeeping) if bookkeeping else 0) or prompt_size(usage)
    main = max(
        (m for m in models.values() if isinstance(m, dict)),
        key=lambda m: int(m.get("cacheReadInputTokens") or 0) + int(m.get("inputTokens") or 0),
        default=None,
    )
    window = int((main or {}).get("contextWindow") or 0)
    if not used or not window:
        return None
    return {
        "used": used,
        "window": window,
        "left_percent": round(max(0.0, 100.0 * (1 - used / window)), 1),
    }


def stream_text(bookkeeping: Path) -> str:
    """The assistant text produced so far, one message to a line.

    A long turn says several things — a run of two hours reported its progress every
    couple of minutes — and each of those is a message of its own. A finished one arrives
    as an `assistant` record; the one still being produced exists only as deltas, which is
    what makes a reply appear word by word. Both are kept, in order, and the line break
    between them is the point: glued into one 2400-character run of text, "the last thing
    said" could not be told from the first, and a caller showing progress had nothing to
    show. Subagents are left out — their words are their own conversation.
    """
    path = bookkeeping / "stream.jsonl"
    if not path.is_file():
        return ""

    said: list[str] = []
    streaming: list[str] = []
    try:
        with path.open(errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    # The last line may be half-written while the turn runs.
                    continue
                kind = record.get("type")
                if kind == "stream_event":
                    delta = (record.get("event") or {}).get("delta") or {}
                    if delta.get("type") == "text_delta":
                        streaming.append(delta.get("text") or "")
                elif kind == "assistant" and not record.get("parent_tool_use_id"):
                    # The record carries the whole message the deltas were building, so
                    # they have done their work and the next ones belong to the next one.
                    said.append(block_text((record.get("message") or {}).get("content")))
                    streaming = []
    except OSError:
        return ""

    parts = [part.strip() for part in [*said, "".join(streaming)]]
    return "\n".join(part for part in parts if part)[:MAX_RESULT_CHARS]


def stream_activity(bookkeeping: Path) -> list:
    """What the run has been doing lately, from the tool calls it made.

    A long run can go minutes without producing a word — reading files, running
    something — and a caller with nothing to show would look stuck. This is what it
    shows instead: the tools, in order, with the thing each one was pointed at.
    """
    path = bookkeeping / "stream.jsonl"
    if not path.is_file():
        return []

    activity: list = []
    try:
        with path.open(errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line or '"tool_use"' not in line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if record.get("type") != "assistant":
                    continue
                content = (record.get("message") or {}).get("content")
                if not isinstance(content, list):
                    continue
                for block in content:
                    if not isinstance(block, dict) or block.get("type") != "tool_use":
                        continue
                    activity.append(
                        {
                            "tool": str(block.get("name") or "tool"),
                            "target": tool_target(block.get("input")),
                        }
                    )
    except OSError:
        return []
    return activity[-ACTIVITY_KEPT:]


def stream_result(bookkeeping: Path) -> dict | None:
    """The final `result` record, which carries the outcome, session and usage."""
    path = bookkeeping / "stream.jsonl"
    if not path.is_file():
        return None
    found = None
    try:
        with path.open(errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if record.get("type") == "result":
                    found = record
    except OSError:
        return None
    if found is not None:
        denials = found.get("permission_denials") or []
        found["refused"] = sorted({str(denial.get("tool_name")) for denial in denials})
    return found


def stream_session(bookkeeping: Path) -> str | None:
    """Which conversation the turn is in, as soon as the CLI has said which.

    Every record the CLI streams carries the session id, starting with the `init` one it
    writes before doing any work — so the answer is in the first line of the file, seconds
    after the turn starts. Taken from the final `result` record instead, as the outcome is,
    it arrives only when the turn ends: a turn that runs for hours could not be named, and
    one that died without a result record — a timeout, a restart — left nothing to carry
    the conversation on with.
    """
    path = bookkeeping / "stream.jsonl"
    if not path.is_file():
        return None
    try:
        with path.open(errors="replace") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue  # the last line may be half-written while the turn runs
                session = record.get("session_id")
                if isinstance(session, str) and SESSION_ID.fullmatch(session):
                    return session
    except OSError:
        return None
    return None


# The sign-in is kept alive rather than only repaired. A token lives about eight hours, and
# one with less than this left is renewed — so a renewal happens every six hours or so
# whether or not anybody is looking, the sign-in never dies of silence, and the first turn
# after a quiet week does not wait on a renewal it could have had for nothing. The margin is
# generous on purpose: it leaves hours of chances to get it done if the network is out.
TOKEN_KEEP_SEC = 2 * 3600
# A renewal that failed is not tried again at once: a refresh token that really is spent
# would otherwise have this asking every few minutes for the rest of the day.
KEEP_BACKOFF_SEC = 30 * 60
# `looked` is the last time the token's own clock was consulted, and `until` how long a
# failed renewal is left alone. The watcher ticks every half minute so it can notice a turn
# starting and ending — nothing to do with Anthropic — but nothing hung on that tick may run
# at that pace: `usage_check_seconds` is the one setting that governs how often this add-on
# touches anything of theirs, and it governs this too.
TOKEN_KEEP: dict[str, float] = {"until": 0.0, "looked": float("-inf")}


def keep_the_sign_in_warm() -> None:
    """Renew the account's token before it runs out, rather than after.

    Nothing else does it while the add-on sits idle: the CLI renews its own only while it is
    running, and a reading is only taken when somebody is looking. So a token would quietly
    die every night, and — since a refresh token has a life of its own — a long enough
    silence would end with a sign-in that has to be done by hand again. This costs a file
    and a clock reading on each tick, and a request once every few hours.
    """
    ticks = time.monotonic()
    if ticks < TOKEN_KEEP["until"]:
        return
    # No faster than the one setting that governs how often anything of Anthropic's is
    # touched, even though a look is only a file and a clock. Two hours of margin against a
    # three-minute pace is forty chances an hour; nothing is lost by keeping to it.
    if ticks - TOKEN_KEEP["looked"] < USAGE_TTL_SEC:
        return
    TOKEN_KEEP["looked"] = ticks
    oauth = credentials().get("claudeAiOauth") or {}
    expires_at = oauth.get("expiresAt")
    if not isinstance(expires_at, int | float) or isinstance(expires_at, bool):
        return
    if expires_at / 1000 - time.time() > TOKEN_KEEP_SEC:
        return
    # A running turn may get there first; then its token is the renewal, and this is done.
    if renew_access_token(oauth.get("accessToken")):
        TOKEN_KEEP["until"] = 0.0
        print("[api] the sign-in was renewed before it ran out", flush=True)
    else:
        TOKEN_KEEP["until"] = ticks + KEEP_BACKOFF_SEC
        print("[api] the sign-in could not be renewed; signing in again may be needed", flush=True)


AVAILABLE: dict[str, str | None] = {"version": None}
# One entry is a version and the other a clock reading, so the values are of no
# one type; naming that beats pretending otherwise.
INSTALLED_CACHE: dict[str, Any] = {"version": None, "checked_at": float("-inf")}


def installed_version(force: bool = False) -> str | None:
    """The version on PATH, or None before the first install."""
    return cached_version(ACCOUNT, BINARY, INSTALLED_CACHE, force)


def usage_window(payload, key: str) -> dict | None:
    """One window of the plan's allowance, as a percentage and a reset time."""
    window = payload.get(key)
    if not isinstance(window, dict):
        return None
    percent = window.get("utilization")
    if percent is None:
        return None
    return {"percent": round(float(percent), 1), "resets_at": window.get("resets_at")}


# Asked too often, the endpoint says so — 429 — and asking again immediately is how a
# refusal becomes a ban. So a 429 is taken at its word: nothing is asked for a good while,
# and a refresh by hand cannot shorten that, because the button being pressed is exactly
# how the wall was hit in the first place.
BACKOFF_SEC = 15 * 60


def write_credentials(stored: dict) -> None:
    """Written the way the CLI keeps it: whole, atomic, and readable by nobody else.

    `write_json` would do the first two, but a fresh file takes the umask's mode, and a
    world-readable copy of the account's tokens is not a detail to leave to chance.
    """
    tmp = CREDENTIALS_PATH.with_name(CREDENTIALS_PATH.name + ".tmp")
    handle = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(handle, "w") as file:
        os.fchmod(file.fileno(), 0o600)
        json.dump(stored, file, indent=2)
    os.replace(tmp, CREDENTIALS_PATH)


def credentials() -> dict:
    """What the CLI has written where it keeps the sign-in. Any other shape is no sign-in."""
    stored = read_json(CREDENTIALS_PATH, {})
    return stored if isinstance(stored, dict) else {}


def take_cli_lock(path: Path) -> bool:
    """mkdir the lock directory, clearing it first if its holder has stopped tending it."""
    try:
        path.mkdir()
        return True
    except FileExistsError:
        pass
    try:
        idle = time.time() - path.stat().st_mtime
    except OSError:
        idle = 0.0  # gone in the meantime: the next try takes it
    if idle > CLI_LOCK_STALE_SEC:
        shutil.rmtree(path, ignore_errors=True)
    return False


@contextlib.contextmanager
def cli_refresh_lock():
    """The CLI's own renewal lock, held across ours — True if it was had, False if not.

    Held for one request with a twenty-second timeout, well inside the minute after which
    the CLI would call it stale, so the mtime is never tended. Not had means somebody else
    is renewing right now, and the caller is better off reading what they write.
    """
    taken: list[Path] = []
    try:
        for attempt in range(CLI_LOCK_TRIES):
            for path in CLI_REFRESH_LOCKS:
                if not take_cli_lock(path):
                    break
                taken.append(path)
            else:
                break
            # Half a pair is no lock at all: let go and try for both again.
            for path in taken:
                shutil.rmtree(path, ignore_errors=True)
            taken.clear()
            if attempt < CLI_LOCK_TRIES - 1:
                time.sleep(1 + attempt * 0.5)
        yield bool(taken)
    finally:
        for path in taken:
            shutil.rmtree(path, ignore_errors=True)


def renew_access_token(seen: str | None = None) -> str | None:
    """Trade the refresh token for a fresh access token, and write it back.

    `seen` is the access token the caller judged spent. Read again under the lock, a token
    that is no longer that one was renewed by somebody else while we waited — a turn, most
    likely — and is used as it stands: the same check the CLI makes, which is what lets any
    number of them and this add-on share one sign-in.

    Best-effort like everything around it: a file with no refresh token in it, an endpoint
    that has moved on, a refusal — all answer None, and the caller reports the allowance as
    unreadable rather than failing.
    """
    with CREDENTIALS_LOCK, cli_refresh_lock() as held:
        if not held:
            return None
        stored = credentials()
        oauth = stored.get("claudeAiOauth")
        if not isinstance(oauth, dict) or not isinstance(oauth.get("refreshToken"), str):
            return None
        current = oauth.get("accessToken")
        if seen is not None and isinstance(current, str) and current and current != seen:
            return current
        body: dict[str, Any] = {
            "grant_type": "refresh_token",
            "refresh_token": oauth["refreshToken"],
            "client_id": str(oauth.get("clientId") or OAUTH_CLIENT_ID),
        }
        scopes = oauth.get("scopes")
        if isinstance(scopes, list) and scopes:
            body["scope"] = " ".join(str(scope) for scope in scopes)
        request = urllib.request.Request(
            TOKEN_URL,
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "User-Agent": "ai-agent-addon"},
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310
                answer = json.loads(response.read())
            token = answer["access_token"]
            lifetime = int(answer.get("expires_in") or 0)
        except (urllib.error.URLError, OSError, ValueError, TypeError, KeyError, IndexError):
            return None
        if not isinstance(token, str) or not token:
            return None
        renewed = {
            **oauth,
            "accessToken": token,
            # A renewal may hand back a new refresh token, and when it does the old one is
            # spent — keeping it would make the next renewal the last.
            "refreshToken": answer.get("refresh_token") or oauth["refreshToken"],
        }
        if lifetime:
            renewed["expiresAt"] = int(time.time() * 1000) + lifetime * 1000
        else:
            # A renewal that does not say how long the token lasts leaves nothing to judge
            # it by, and keeping the old expiry would have this renewing on every reading.
            renewed.pop("expiresAt", None)
        if isinstance(answer.get("scope"), str) and answer["scope"]:
            renewed["scopes"] = answer["scope"].split()
        # The rest of the file belongs to somebody else — every MCP server keeps its own
        # tokens in here — so it goes back untouched. And a token that could not be saved is
        # still a good token: the next reading simply renews again.
        with contextlib.suppress(OSError):
            write_credentials({**stored, "claudeAiOauth": renewed})
        return token


def signed_in_token() -> tuple[str | None, str]:
    """The CLI's access token, renewed first if it is spent — and why not, when there is none.

    The reason travels with the answer so a token known to be dead is never spent on a
    request that can only come back 401.
    """
    oauth = credentials().get("claudeAiOauth")
    if not isinstance(oauth, dict):
        return None, NOT_SIGNED_IN
    token = oauth.get("accessToken")
    token = token if isinstance(token, str) and token else None
    expires_at = oauth.get("expiresAt")
    # No expiry recorded means nothing can be said about the token, so it is used as it is
    # and a 401 settles the question.
    spent = (
        isinstance(expires_at, int | float)
        and not isinstance(expires_at, bool)
        and expires_at / 1000 - time.time() < TOKEN_MARGIN_SEC
    )
    if spent:
        return (renew_access_token(token), "the sign-in has expired")
    if not token:
        return None, NOT_SIGNED_IN
    return token, ""


def ask_for_usage(token: str) -> dict:
    request = urllib.request.Request(
        USAGE_URL,
        headers={
            "Authorization": f"Bearer {token}",
            "anthropic-beta": "oauth-2025-04-20",
            "User-Agent": "ai-agent-addon",
        },
    )
    with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310 - constant https url
        return json.loads(response.read())


def refresh_available() -> str | None:
    """Only the configured channel is ever compared, so only it is fetched."""
    try:
        with urllib.request.urlopen(  # noqa: S310 - fixed https host
            f"{RELEASES_URL}/{UPDATE_CHANNEL}", timeout=20
        ) as response:
            value = response.read(64).decode().strip()
    except (urllib.error.URLError, OSError, UnicodeDecodeError):
        return AVAILABLE["version"]
    if VERSION_ONLY.fullmatch(value):
        AVAILABLE["version"] = value
    return AVAILABLE["version"]


def run_cli(argv: list, timeout: int = 300, cwd: Path | None = None) -> tuple:
    """A short `claude` call whose output we want. Returns (ok, text).

    `cwd` matters for the mcp commands: the CLI resolves the local and project scopes
    against the directory it is run in.
    """
    return ACCOUNT.run([BINARY, *argv], timeout, cwd)


def installed_plugins() -> list:
    """Plugin names from `claude plugin list --json`, tolerant of its shape."""
    ok, text = run_cli(["plugin", "list", "--json"], timeout=120)
    if not ok:
        return []
    try:
        data = json.loads(text)
    except ValueError:
        return []
    if isinstance(data, dict):
        data = data.get("plugins", data)
    names = []
    if isinstance(data, dict):
        names = [str(key) for key in data]
    elif isinstance(data, list):
        for item in data:
            if isinstance(item, str):
                names.append(item)
            elif isinstance(item, dict):
                name = item.get("name") or item.get("id")
                if name:
                    names.append(str(name))
    return [n for n in names if SAFE_MODEL.fullmatch(n)]


def refresh_plugins() -> dict:
    """After the CLI moves, bring marketplaces and plugins along with it.

    A plugin is built against a CLI version, so leaving them behind is how a
    working setup quietly rots. `marketplace update` with no name updates them all;
    plugins have no --all, so they are listed and updated one by one.
    """
    report: dict[str, Any] = {"marketplaces": None, "plugins": {}}

    ok, text = run_cli(["plugin", "marketplace", "update"], timeout=600)
    report["marketplaces"] = "ok" if ok else (text[-500:] or "failed")
    print(f"[api] marketplace update: {report['marketplaces']}", flush=True)

    for name in installed_plugins():
        ok, text = run_cli(["plugin", "update", name], timeout=600)
        report["plugins"][name] = "ok" if ok else (text[-300:] or "failed")
        print(f"[api] plugin {name}: {report['plugins'][name]}", flush=True)

    return report


def _servers_from(section, scope: str) -> dict:
    if not isinstance(section, dict):
        return {}
    found = {}
    for name, definition in section.items():
        if isinstance(definition, dict) and SAFE_NAME.fullmatch(str(name)):
            found[str(name)] = {"scope": scope, "definition": definition}
    return found


def live_mcp_servers() -> dict:
    """Every MCP server the CLI is currently configured with, by name."""
    cli_config = read_json(CLI_CONFIG_PATH, {}) or {}
    projects = cli_config.get("projects")
    here = (projects or {}).get(str(CHAT_DIR)) if isinstance(projects, dict) else None
    project_file = read_json(PROJECT_MCP_PATH, {}) or {}

    servers = {}
    # Later scopes win the name, which is the order the CLI itself resolves them in.
    servers.update(_servers_from(cli_config.get("mcpServers"), "user"))
    servers.update(_servers_from((here or {}).get("mcpServers"), "local"))
    servers.update(_servers_from(project_file.get("mcpServers"), "project"))
    return servers


def list_mcp() -> list:
    """The servers that are on, and the ones being kept aside, in one list."""
    off = read_json(MCP_OFF_PATH, {}) or {}
    entries = []
    for name, entry in live_mcp_servers().items():
        entries.append(
            {
                "name": name,
                "scope": entry["scope"],
                "transport": mcp_transport(entry["definition"]),
                "summary": mcp_summary(entry["definition"]),
                "enabled": True,
            }
        )
    for name, entry in off.items():
        if not isinstance(entry, dict) or not isinstance(entry.get("definition"), dict):
            continue
        entries.append(
            {
                "name": str(name),
                "scope": entry.get("scope") if entry.get("scope") in MCP_SCOPES else "user",
                "transport": mcp_transport(entry["definition"]),
                "summary": mcp_summary(entry["definition"]),
                "enabled": False,
            }
        )
    entries.sort(key=lambda server: (server["scope"], server["name"].lower()))
    return entries


def set_mcp_enabled(name: str, enabled: bool) -> dict:
    """Switch one server on or off, through the CLI's own commands.

    The definition is moved between the CLI's config and this add-on's store rather
    than edited in place: `claude mcp add-json` and `claude mcp remove` own that file
    and validate what goes into it.
    """
    safe_name(name)
    off = read_json(MCP_OFF_PATH, {}) or {}
    live = live_mcp_servers()

    if enabled:
        if name in live:
            return {"name": name, "enabled": True, "changed": False}
        entry = off.get(name)
        if not isinstance(entry, dict) or not isinstance(entry.get("definition"), dict):
            raise ApiError(404, f"no server is being kept aside under that name: {name}")
        scope = entry.get("scope") if entry.get("scope") in MCP_SCOPES else "user"
        ok, text = run_cli(
            ["mcp", "add-json", name, json.dumps(entry["definition"]), "-s", scope],
            cwd=CHAT_DIR,
        )
        if not ok:
            raise ApiError(502, f"the CLI would not add {name}: {text[-MAX_ERROR_CHARS:]}")
        off.pop(name, None)
        write_json(MCP_OFF_PATH, off)
        print(f"[api] mcp {name} on ({scope})", flush=True)
        return {"name": name, "enabled": True, "changed": True, "scope": scope}

    if name in off and name not in live:
        return {"name": name, "enabled": False, "changed": False}
    entry = live.get(name)
    if entry is None:
        raise ApiError(404, f"no such MCP server: {name}")

    # Stored before it is removed: a definition lost here would have to be typed in
    # again, secrets and all.
    off[name] = entry
    write_json(MCP_OFF_PATH, off)
    ok, text = run_cli(["mcp", "remove", name, "-s", entry["scope"]], cwd=CHAT_DIR)
    if not ok:
        off.pop(name, None)
        write_json(MCP_OFF_PATH, off)
        raise ApiError(502, f"the CLI would not remove {name}: {text[-MAX_ERROR_CHARS:]}")
    print(f"[api] mcp {name} off ({entry['scope']})", flush=True)
    return {"name": name, "enabled": False, "changed": True, "scope": entry["scope"]}


# --------------------------------------------------------------------------- #
# what api.py calls
# --------------------------------------------------------------------------- #


def models() -> list[str]:
    return list(MODEL_ALIASES)


def signed_in(force: bool = False) -> bool:
    return CREDENTIALS_PATH.is_file()


def prepare() -> None:
    """First-start defaults: no artifacts, the terminal acts without asking, small workflows,
    and a conversation compacted at half the 1M window rather than near its end. Written
    once, so later edits to the file are preserved."""
    SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    if not SETTINGS_PATH.exists():
        write_json(
            SETTINGS_PATH,
            {
                "permissions": {"defaultMode": "auto"},
                "enableArtifact": False,
                "workflowSizeGuideline": "small",
                "autoCompactWindow": 500000,
            },
        )
    keep_synced_plugins_off()


def prompt_file(job: dict) -> Path:
    return ACCOUNT.tmp / f"prompt-{safe_name(job['id'])}.md"


def turn(job: dict, workdir: Path, resume: str | None) -> tuple[list, str]:
    """The command line of one turn, and what goes to its stdin."""
    # A settings file that cannot be written is not a reason to refuse the turn.
    with contextlib.suppress(OSError):
        keep_synced_plugins_off()

    # A turn that names its tools is allowed those and nothing else.
    allowed = ALLOWED_TOOLS if job.get("tools") is None else job["tools"]
    argv = [
        BINARY,
        "-p",
        "--permission-mode",
        job.get("permission_mode") or DEFAULT_PERMISSION_MODE,
        *(["--allowedTools", ",".join(allowed)] if allowed else []),
        # Streaming so the reply can be shown as it is produced. --verbose is
        # required alongside --include-partial-messages, and the final `result`
        # record carries everything the single-shot json format did.
        "--output-format",
        "stream-json",
        "--include-partial-messages",
        "--verbose",
    ]
    # Named last because `default` is a name for not naming one: the CLI has no such
    # model, and with the flag left off it uses whatever it recommends at the time.
    if job.get("model") and job["model"] != NO_MODEL:
        argv += ["--model", job["model"]]
    if job.get("effort"):
        argv += ["--effort", job["effort"]]
    if job.get("lean") or job.get("tools") is not None:
        argv += ["--tools", ",".join(job.get("tools") or [])]
    if job.get("lean"):
        # No built-in tools but the ones named, no skills or slash commands, and no MCP
        # server but the ones named on the command line — of which there are none.
        argv += ["--disable-slash-commands", "--strict-mcp-config"]
    if job.get("system_prompt"):
        # From a file, because a command line can be read by every user of the machine, the
        # other agent's included.
        path = prompt_file(job)
        path.write_text(job["system_prompt"])
        argv += ["--system-prompt-file", str(path)]
    if resume:
        # Without --fork-session this keeps the same session id, so a conversation
        # stays one conversation however many turns it runs to.
        argv += ["--resume", resume]
    # stdin rather than argv because `-p` is a boolean flag and the prompt is a
    # positional: a prompt beginning with `--` would be parsed as an option.
    return argv, job["prompt"]


def check_job(job: dict) -> None:
    """Refuse a model of somebody else's; an unknown tool name does Claude Code no harm."""
    model = job.get("model") or NO_MODEL
    if model not in MODEL_ALIASES and not model.startswith("claude-"):
        raise ApiError(
            400,
            f"{NAME} has no model {model!r}; it has {', '.join(MODEL_ALIASES)} and full names"
            " that begin with claude-",
        )


def can_wait(job: dict) -> bool:
    """It reads its prompt to the end of stdin and loads fast enough not to need it."""
    return False


def session_stamp(session: str) -> int | None:
    directory = sessions_dir()
    path = directory / f"{safe_name(session)}.jsonl" if directory else None
    return path.stat().st_mtime_ns if path and path.is_file() else None


def after_turn(job: dict, workdir: Path) -> None:
    prompt_file(job).unlink(missing_ok=True)


def has_session(session: str) -> bool:
    directory = sessions_dir()
    return directory is not None and (directory / f"{safe_name(session)}.jsonl").is_file()


def delete_session(session: str) -> None:
    """The transcript is the only place a conversation lives."""
    (sessions_dir() or CHAT_DIR).joinpath(f"{safe_name(session)}.jsonl").unlink()


def read_windows() -> dict:
    """The plan's windows, or why they cannot be read. api.py judges and caches them."""
    token, no_token = signed_in_token()
    if not token:
        return {"reason": no_token}
    try:
        try:
            payload = ask_for_usage(token)
        except urllib.error.HTTPError as refused:
            # 401 here means one thing: the token is spent. The CLI answers it by renewing
            # and asking again, and so does this — otherwise the first stale token ends the
            # readings for good.
            if refused.code != 401:
                raise
            renewed = renew_access_token(token)
            if not renewed:
                return {"reason": "the sign-in has expired"}
            payload = ask_for_usage(renewed)
    except urllib.error.HTTPError as exc:
        if exc.code != 429:
            return {"reason": f"HTTP {exc.code}"}
        # Its own Retry-After if it gave one, and a quarter of an hour otherwise.
        try:
            wait = max(int(exc.headers.get("Retry-After") or 0), BACKOFF_SEC)
        except ValueError:
            wait = BACKOFF_SEC
        return {"reason": "asked too often; leaving it alone for a while", "wait": wait}
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return {"reason": f"{type(exc).__name__}: {exc}"}

    try:
        return {
            "session": usage_window(payload, "five_hour"),
            "week": usage_window(payload, "seven_day"),
        }
    except (AttributeError, TypeError, ValueError) as exc:
        return {"reason": f"unexpected answer: {type(exc).__name__}: {exc}"}


def install(target: str) -> subprocess.CompletedProcess:
    """`claude install`, or Anthropic's installer when there is no working `claude` to ask."""
    if installed_version(force=True):
        argv = [BINARY, "install", target]
    else:
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "install.sh"
            # Asked for as urllib by default, claude.ai answers 403.
            request = urllib.request.Request(
                INSTALLER_URL, headers={"User-Agent": "ai-agent-addon"}
            )
            with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
                script.write_bytes(response.read())
            return subprocess.run(  # noqa: S603 - target gated by UPDATE_TARGET
                ["bash", str(script), target],  # noqa: S607
                capture_output=True,
                text=True,
                timeout=900,
                check=False,
                **ACCOUNT.spawn(),
            )
    return subprocess.run(  # noqa: S603 - target gated by UPDATE_TARGET
        argv, capture_output=True, text=True, timeout=900, check=False, **ACCOUNT.spawn()
    )
