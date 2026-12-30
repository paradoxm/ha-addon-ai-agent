#!/usr/bin/env python3
"""A stand-in for `codex`, `qwen`, `kimi` and `dsh`, whichever of these names it is copied to.

What each prints and keeps has the shape of codex 0.180, qwen 0.35, kimi 2.11 and dsh 0.4,
taken from real runs against a model that was not real. Steered by the environment:

    STUB_SLEEP        seconds to spend "thinking"
    STUB_CLI_FAIL     end the turn with an error
    STUB_CLI_DENY     refuse the command, the way a turn that may not run one does
    STUB_CLI_VERSION  what --version reports
    STUB_CODEX_ERROR  what the app server answers instead of a result
"""

import json
import os
import sys
import time
import uuid
from pathlib import Path

HOME = Path(os.environ.get("HOME", "/tmp"))
AT = "2026-01-01T00:00:00.000Z"
AT_MS = 1767225600000
FAILURE = "the model is overloaded"
COMMAND = "echo hi"


def emit(record: dict) -> None:
    sys.stdout.write(json.dumps(record) + "\n")
    sys.stdout.flush()


def append(path: Path, *records: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        handle.writelines(json.dumps(record) + "\n" for record in records)


def value_of(argv: list, flag: str) -> str | None:
    return argv[argv.index(flag) + 1] if flag in argv else None


def complain(text: str) -> int:
    print(text, file=sys.stderr)
    return 1


def think() -> None:
    time.sleep(float(os.environ.get("STUB_SLEEP") or 0))


# --------------------------------------------------------------------------- #
# codex
# --------------------------------------------------------------------------- #


def codex(argv: list) -> int:
    if argv[0] == "delete":
        path = rollout(argv[-1])
        if path is None:
            return complain(f"Error: No saved session found with ID {argv[-1]}")
        path.unlink()
        return 0
    if argv[0] == "app-server":
        return codex_server()

    resumed = value_of(argv, "resume")
    session = resumed or str(uuid.uuid4())
    path = rollout(session)
    if resumed and path is None:
        return complain(f"Error: thread/resume: no rollout found for thread id {resumed}")
    path = path or HOME / f".codex/sessions/2026/01/01/rollout-2026-01-01T00-00-00-{session}.jsonl"
    prompt = sys.stdin.read()

    def event(kind: str, **more) -> None:
        payload = {"type": kind, **more}
        append(path, {"timestamp": AT, "type": "event_msg", "payload": payload})

    def item(kind: str, text: str) -> None:
        event("item_completed", item={"type": kind, "content": [{"type": "text", "text": text}]})

    emit({"type": "thread.started", "thread_id": session})
    emit({"type": "turn.started"})
    event("task_started")
    item("UserMessage", prompt)
    think()
    if os.environ.get("STUB_CLI_FAIL"):
        emit({"type": "error", "message": FAILURE})
        emit({"type": "turn.failed", "error": {"message": FAILURE}})
        return 1

    denied = bool(os.environ.get("STUB_CLI_DENY"))
    call = {"id": "item_1", "type": "command_execution", "command": COMMAND}
    emit({"type": "item.started", "item": {**call, "aggregated_output": "", "exit_code": None}})
    output = "Command denied by sandbox" if denied else "hi"
    emit({"type": "item.completed", "item": {**call, "aggregated_output": output}})
    reply = f"codex heard: {prompt}"
    for index, text in enumerate(("Looking.", reply), 2):
        said = {"id": f"item_{index}", "type": "agent_message", "text": text}
        emit({"type": "item.completed", "item": said})
        item("AgentMessage", text)
    usage = {"last_token_usage": {"input_tokens": 1200}, "model_context_window": 10000}
    event("token_count", info=usage)
    # The limits come in a record of the same kind, with no count in it.
    event("token_count", info=None)
    emit({"type": "turn.completed", "usage": {"input_tokens": 1200, "output_tokens": 5}})
    return 0


def rollout(session: str) -> Path | None:
    return next((HOME / ".codex" / "sessions").glob(f"*/*/*/rollout-*-{session}.jsonl"), None)


def codex_server() -> int:
    windows = {
        "primary": {"usedPercent": 25, "windowDurationMins": 300, "resetsAt": 1893456000},
        "secondary": {"usedPercent": 40, "windowDurationMins": 10080, "resetsAt": None},
    }
    results = {
        "initialize": {"userAgent": "stub"},
        "account/rateLimits/read": {"rateLimits": windows},
        "model/list": {
            "data": [
                {"model": "gpt-stub", "hidden": False},
                {"model": "gpt-secret", "hidden": True},
            ]
        },
    }
    emit({"method": "configWarning", "params": {}})
    for line in sys.stdin:
        asked = json.loads(line)
        if "id" not in asked:
            continue
        if asked["id"] != 1 and os.environ.get("STUB_CODEX_ERROR"):
            emit({"id": asked["id"], "error": {"message": os.environ["STUB_CODEX_ERROR"]}})
        else:
            emit({"id": asked["id"], "result": results[asked["method"]]})
    return 0


# --------------------------------------------------------------------------- #
# qwen
# --------------------------------------------------------------------------- #


def qwen(argv: list) -> int:
    flags = dict(each.removeprefix("--").split("=", 1) for each in argv if "=" in each)
    resumed = flags.get("resume")
    session = resumed or str(uuid.uuid4())
    chats = HOME / ".qwen" / "projects" / "-data-chat" / "chats"
    path = chats / f"{session}.jsonl"
    if resumed and not path.is_file():
        return complain(f"No saved session found with ID {resumed}")
    prompt = sys.stdin.read()

    def write(kind: str, provenance: str, parts: list, **more) -> None:
        message = {"role": kind, "parts": parts}
        record = {"type": kind, "provenance": provenance, "timestamp": AT, "message": message}
        append(path, {**record, **more})

    emit({"type": "system", "subtype": "init", "session_id": session})
    write("user", "real_user", [{"text": prompt}])
    write("user", "system", [{"text": "<system-reminder>be good</system-reminder>"}])
    append(chats / f"{session}.title.json", {"title": prompt})
    result: dict = {"type": "result", "session_id": session, "permission_denials": []}
    think()
    if os.environ.get("STUB_CLI_FAIL"):
        emit({**result, "is_error": True, "error": {"message": FAILURE}})
        return 1
    reply = "Context compressed" if prompt == "/compress" else f"qwen heard: {prompt}"
    text = [{"type": "text", "text": reply}]
    emit({"type": "assistant", "session_id": session, "message": {"content": text}})
    usage = {"promptTokenCount": 1200}
    thought = {"text": "Hm.", "thought": True}
    write(
        "assistant",
        "assistant_output",
        [thought, {"text": reply}],
        usageMetadata=usage,
        contextWindowSize=10000,
    )
    emit({**result, "is_error": False, "result": reply})
    return 0


# --------------------------------------------------------------------------- #
# kimi
# --------------------------------------------------------------------------- #


def kimi(argv: list) -> int:
    resumed = value_of(argv, "-S")
    session = resumed or f"session_{uuid.uuid4()}"
    folder = HOME / ".kimi-code" / "sessions" / "wd_chat_1" / session
    if resumed and not folder.is_dir():
        return complain(f'error: failed to run prompt: Session "{resumed}" not found.')
    prompt = sys.stdin.read()
    path = folder / "agents" / "main" / "wire.jsonl"

    def write(kind: str, **more) -> None:
        append(path, {"type": kind, "agentId": "main", "time": AT_MS, **more})

    emit({"role": "meta", "type": "system.version", "version": "2.11.1"})
    append(path, {"type": "metadata", "created_at": AT_MS})
    asked = [{"type": "text", "text": prompt}]
    write("turn.prompt", input=asked, origin={"kind": "user"})
    write("context.append_message", message={"role": "user", "content": asked})
    think()
    if os.environ.get("STUB_CLI_FAIL"):
        write("turn.ended", reason="failed", error={"message": FAILURE})
        return complain(f"error: failed to run prompt: {FAILURE}\nSee log: /tmp/kimi.log")

    function = {"name": "Bash", "arguments": json.dumps({"command": COMMAND})}
    emit({"role": "assistant", "tool_calls": [{"id": "call_1", "function": function}]})
    emit({"role": "tool", "tool_call_id": "call_1", "content": "hi"})
    reply = f"kimi heard: {prompt}"
    emit({"role": "assistant", "content": reply})
    for part in ({"type": "think", "think": "Hm."}, {"type": "text", "text": reply}):
        write("context.append_loop_event", event={"type": "content.part", "part": part})
    write("usage.record", model="stub", usage={"inputOther": 200, "inputCacheRead": 1000})
    write("turn.ended", reason="completed")
    emit({"role": "meta", "type": "session.resume_hint", "session_id": session})
    return 0


# --------------------------------------------------------------------------- #
# dsh
# --------------------------------------------------------------------------- #


def dsh(argv: list) -> int:
    rows = json.loads(Path(value_of(argv, "--patch") or "").read_text())
    root = next(Path(row["config"]["root"]) for row in rows if "root" in row.get("config", {}))
    resumed = value_of(argv, "--session-id")
    session = resumed or f"session-{uuid.uuid4()}"
    folder = root / f"--{os.getcwd().strip('/').replace('/', '-')}--" / session
    path = folder / "session.v4.jsonl"
    if resumed and not path.is_file():
        # It looks in the folder it runs in, and nowhere else.
        emit({"type": "error", "message": f'session "{resumed}" was recorded elsewhere'})
        return 1
    prompt = sys.stdin.read()

    def write(kind: str, **data) -> None:
        append(path, {"type": kind, "seq": 1, "time": AT_MS, "data": data})

    def said(text: str) -> list:
        return [{"type": "text", "text": text}]

    if not resumed:
        append(path, {"type": "session", "version": 4, "id": session, "cwd": os.getcwd()})
    emit({"type": "session", "sessionId": session, "cwd": os.getcwd()})
    write("user/message", content=said(prompt), source={"kind": "user"})
    write("user/message", content=said("<system-reminder>"), source={"kind": "runtime-context"})
    write("request/context", contextWindow=10000)
    think()
    final = {"type": "final", "sessionId": session}
    if os.environ.get("STUB_CLI_FAIL"):
        reason = {"kind": "error", "error": {"message": FAILURE, "code": "SERVER"}}
        write("turn/end", turn=1, reason=reason)
        emit({**final, "reason": reason, "text": ""})
        return 1
    emit({"type": "tool_call", "callId": "1", "tool": "bash", "input": {"command": COMMAND}})
    denied = {"status": "error", "error": {"code": "SANDBOX_UNAVAILABLE"}}
    outcome = denied if os.environ.get("STUB_CLI_DENY") else {"status": "completed"}
    emit({"type": "tool_result", "callId": "1", **outcome})
    reply = f"deepseek heard: {prompt}"
    emit({"type": "text", "text": reply})
    thought = {"type": "thinking", "text": "Hm."}
    usage = {"inputTokens": 200, "cacheReadTokens": 1000, "outputTokens": 5}
    write("assistant/message", message={"content": [thought, *said(reply)]}, usage=usage)
    write("turn/end", turn=1, reason={"kind": "completed"})
    emit({**final, "reason": {"kind": "completed"}, "text": reply})
    return 0


def main() -> int:
    name = Path(sys.argv[0]).name
    if sys.argv[1:] == ["--version"]:
        version = os.environ.get("STUB_CLI_VERSION", "1.0.0")
        print(f"codex-cli {version}" if name == "codex" else version)
        return 0
    return {"codex": codex, "qwen": qwen, "kimi": kimi, "dsh": dsh}[name](sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
