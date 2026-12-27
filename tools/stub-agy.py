#!/usr/bin/env python3
"""A stand-in for the `agy` binary, so the add-on can be tested without a Google account.

Its answers have the shape of agy 1.6.4's, taken from real runs. Steered by the environment:

    STUB_SLEEP           seconds to spend "thinking"
    STUB_AGY_DENY        refuse a command, the way a headless run does
    STUB_AGY_FAIL        end the turn with an error
    STUB_AGY_SIGNED_OUT  behave as if nobody had signed in
    STUB_AGY_WEEK_LEFT   how much of the week is left, 0..1 (default 0.9)
    STUB_AGY_VERSION     what --version reports (default 1.6.4)
"""

import json
import os
import shutil
import sys
import time
import uuid
from pathlib import Path

HOME = Path(os.environ.get("HOME", "/tmp"))
BRAIN = HOME / ".gemini" / "antigravity-cli" / "brain"
MCP = HOME / ".gemini" / "config" / "mcp_config.json"
AT = "2026-01-01T00:00:00Z"


def emit(event: str, session: str, body: dict) -> None:
    if event != "init":
        body = {"conversation_id": session, **body}
    record = {"event": event, event: body}
    if event == "init":
        record["conversation_id"] = session
    sys.stdout.write(json.dumps(record) + "\n")
    sys.stdout.flush()


def step(session: str, index: int, state: str, kind: str, **more) -> None:
    body = {"step_index": index, "state": state, "step_type": kind, **more}
    emit("step_update", session, body)


def value_of(argv: list, flag: str) -> str | None:
    return argv[argv.index(flag) + 1] if flag in argv else None


def run(argv: list) -> int:
    session = value_of(argv, "--conversation") or str(uuid.uuid4())
    if os.environ.get("STUB_AGY_SIGNED_OUT"):
        error = "authentication failed or timed out"
        emit("result", "", {"status": "ERROR", "response": "", "error": error})
        return 1

    if "--conversation" in argv and not (BRAIN / session).is_dir():
        error = f'conversation "{session}" not found'
        emit("result", session, {"status": "ERROR", "response": "", "error": error})
        return 1
    # Before the first prompt, as the real one: the conversation, and the line that names it.
    (BRAIN / session).mkdir(parents=True, exist_ok=True)
    emit("init", session, {"cwd": os.getcwd(), "tools": [], "agent": value_of(argv, "--agent")})
    if "-p=/compact" in argv:
        prompt = "/compact"
    else:
        line = sys.stdin.readline()
        if not line:
            return 0
        prompt = json.loads(line)["message"]["content"]

    log = BRAIN / session / ".system_generated" / "logs" / "transcript.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)

    def write(source: str, kind: str, content: str, status: str = "DONE") -> None:
        record = {"source": source, "type": kind, "status": status, "created_at": AT}
        with log.open("a") as handle:
            handle.write(json.dumps({**record, "content": content}) + "\n")

    step(session, 0, "DONE", "user_input")
    write(
        "USER_EXPLICIT",
        "USER_INPUT",
        f"<USER_REQUEST>\n{prompt}\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nThe time is now.",
    )
    if prompt == "/compact":
        emit("result", session, {"status": "SUCCESS", "response": ""})
        return 0
    time.sleep(float(os.environ.get("STUB_SLEEP") or 0))

    if os.environ.get("STUB_AGY_FAIL"):
        error = "the model is overloaded"
        emit("result", session, {"status": "ERROR", "response": "", "error": error})
        return 1

    call = {"name": "run_command", "parameters": {"CommandLine": "echo hi"}}
    step(session, 1, "ACTIVE", "tool", tool_name="run_command", tool_info=call)
    step(session, 1, "DONE", "tool", tool_name="run_command", tool_info=call)
    if os.environ.get("STUB_AGY_DENY"):
        write("MODEL", "GENERIC", f"Created At: {AT}\nStep was canceled", "CANCELED")
        denied = [{"action": "command", "display_name": "Bash"}]
        emit("result", session, {"status": "SUCCESS", "response": "", "denied_actions": denied})
        return 0

    # The arguments are given back, which is how a test sees what the add-on asked for.
    reply = f"agy heard: {prompt}"
    tokens = {"input_tokens": 300, "cache_read_tokens": 20000, "output_tokens": 9}
    step(session, 2, "ACTIVE", "agent_response", text_delta=reply[:9])
    step(session, 2, "DONE", "agent_response", text_delta=reply[9:] + "\n", usage=tokens)
    write("MODEL", "PLANNER_RESPONSE", reply)
    emit("result", session, {"status": "SUCCESS", "response": reply + "\n"})
    return 0


def usage() -> int:
    bucket = {
        "id": "gemini-weekly",
        "window": "weekly",
        "remaining_fraction": float(os.environ.get("STUB_AGY_WEEK_LEFT") or 0.9),
        "reset_time": "2030-01-01T00:00:00Z",
    }
    data = {"groups": [{"name": "Gemini Models", "buckets": [bucket]}]}
    print(json.dumps({"status": "SUCCESS", "command": {"name": "usage", "data": data}}))
    return 0


def main(argv: list) -> int:
    if argv == ["--version"]:
        print(os.environ.get("STUB_AGY_VERSION", "1.6.4"))
        return 0
    if argv == ["login", "--status"]:
        return 1 if os.environ.get("STUB_AGY_SIGNED_OUT") else 0
    if argv == ["models"]:
        print("Fetching available models...", file=sys.stderr)
        print("gemini-stub-high\tGemini Stub (High)\ngemini-stub-low\tGemini Stub (Low)")
        print("gemini-single\tGemini Single")
        print("gemini-helium-high\tGemini Helium (High)\ngemini-helium-low\tGemini Helium (Low)")
        return 0
    if argv == ["usage", "--json"]:
        return usage()
    if argv[:3] == ["conversations", "clean", "--yes"]:
        if not (BRAIN / argv[3]).is_dir():
            print(f'Error: conversation "{argv[3]}" not found', file=sys.stderr)
            return 1
        shutil.rmtree(BRAIN / argv[3])
        return 0
    if argv[:1] == ["mcp"] and argv[1] in {"enable", "disable"}:
        config = json.loads(MCP.read_text())
        if config["mcpServers"][argv[2]].get("locked"):
            print("refused", file=sys.stderr)
            return 1
        config["mcpServers"][argv[2]]["disabled"] = argv[1] == "disable"
        MCP.write_text(json.dumps(config))
        return 0
    return run(argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
