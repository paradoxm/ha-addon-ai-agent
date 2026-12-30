"""The second agent, and the choice between the two."""

import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

import pytest
from conftest import REPO_ROOT

AGY = "?agent=antigravity"


@pytest.fixture(autouse=True)
def on_claude_afterwards(addon, client):
    """Every other test file talks to the console as it starts: on Claude."""
    agy = addon.agent_antigravity
    forget(addon)
    yield
    client.send_json("POST", "/chat/agent", {"agent": "claude"})
    agy.MODELS.clear()
    agy.KEEP["due"] = float("-inf")


def forget(addon):
    addon.agent_antigravity.SIGNED_IN.update(value=False, checked_at=float("-inf"))
    addon.agent_antigravity.INSTALLED_CACHE.update(version=None, checked_at=float("-inf"))
    addon.USAGE_CACHE["antigravity"].update(checked_at=float("-inf"), value=None)
    addon.USAGE_BACKOFF["antigravity"] = 0.0


def finished(client, job_id):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        job = client.get(f"/jobs/{job_id}").json
        if job["status"] in {"done", "failed"}:
            return job
        time.sleep(0.05)
    raise AssertionError("the job did not finish")


def ask(client, prompt="hello", **more):
    body = {"prompt": prompt, "agent": "antigravity", "start": True, **more}
    answer = client.send_json("POST", "/jobs", body)
    assert answer.status == 201, answer
    return finished(client, answer.json["id"])


# ---------------------------------------------------------------- choosing


def test_a_job_goes_to_the_agent_it_names(client):
    assert ask(client)["result"] == "agy heard: hello"


def test_a_job_that_names_nobody_goes_to_claude(client):
    client.send_json("POST", "/chat/agent", {"agent": "antigravity"})

    answer = client.send_json("POST", "/jobs", {"prompt": "hi", "source": "tv", "chat": True})

    assert answer.json["agent"] == "claude"
    client.request("DELETE", f"/jobs/{answer.json['id']}")


def test_an_agent_nobody_knows_is_refused(client):
    assert client.send_json("POST", "/jobs", {"prompt": "x", "agent": "hal"}).status == 400
    assert client.send_json("POST", "/chat/agent", {"agent": "hal"}).status == 400
    assert client.get("/health?agent=hal").status == 400


def test_a_conversation_is_carried_on_by_the_agent_it_is_with(client):
    first = ask(client, chat=True, source="tv")

    second = client.send_json(
        "POST", "/jobs", {"prompt": "more", "resume": first["session_id"], "start": True}
    ).json
    refused = client.send_json(
        "POST", "/jobs", {"prompt": "x", "resume": first["session_id"], "agent": "claude"}
    )

    assert second["agent"] == "antigravity"
    assert finished(client, second["id"])["session_id"] == first["session_id"]
    assert refused.status == 409


def test_both_agents_work_at_the_same_time(addon, client, monkeypatch, stub_behaviour):
    monkeypatch.setattr(addon, "MAX_PARALLEL", 2)
    stub_behaviour("STUB_SLEEP", "1.5")
    jobs = [
        client.send_json("POST", "/jobs", {"prompt": "x", "agent": name, "start": True}).json["id"]
        for name in ("claude", "antigravity")
    ]
    deadline = time.monotonic() + 10
    while len(addon.turns_running()) < 2 and time.monotonic() < deadline:
        time.sleep(0.02)

    assert len(addon.turns_running("claude")) == len(addon.turns_running("antigravity")) == 1
    assert [finished(client, job)["status"] for job in jobs] == ["done", "done"]


def test_an_update_of_one_agent_does_not_hold_up_the_other(addon, client):
    with addon.CLI_LOCKS["claude"]:
        assert ask(client)["status"] == "done"


# ---------------------------------------------------------------- the console


def test_the_console_keeps_a_conversation_with_each_agent(client):
    client.send_json("POST", "/chat/agent", {"agent": "antigravity"})
    client.send_json("POST", "/chat/new")
    job = client.send_json("POST", "/chat", {"prompt": "to agy"}).json
    session = finished(client, job["id"])["session_id"]
    shown = client.get("/chat").json

    assert job["agent"] == shown["agent"] == "antigravity"
    assert [turn["text"] for turn in shown["turns"]] == ["to agy", "agy heard: to agy"]
    assert shown["title"] == "to agy"

    client.send_json("POST", "/chat/agent", {"agent": "claude"})
    assert client.get("/chat").json["session"] != session
    back = client.send_json("POST", "/chat/agent", {"agent": "antigravity"}).json
    assert back["session"] == session


def test_a_conversation_is_listed_renamed_opened_compacted_and_deleted(client):
    client.send_json("POST", "/chat/agent", {"agent": "antigravity"})
    client.send_json("POST", "/chat/new")
    job = client.send_json("POST", "/chat", {"prompt": "first words"}).json
    session = finished(client, job["id"])["session_id"]

    listed = client.get("/chat/sessions").json["sessions"]
    entry = next(item for item in listed if item["id"] == session)
    assert (entry["title"], entry["custom"], entry["messages"]) == ("first words", False, 2)

    named = client.send_json("POST", "/chat/rename", {"session": session, "title": "Named"})
    assert named.json == {"session": session, "title": "Named"}
    assert client.get("/chat").json["title"] == "Named"

    compacted = client.send_json("POST", "/chat/compact").json
    assert finished(client, compacted["id"])["status"] == "done"
    assert len(client.get("/chat").json["turns"]) == 2

    client.send_json("POST", "/chat/agent", {"agent": "claude"})
    opened = client.send_json("POST", "/chat/resume", {"session": session}).json
    assert opened["agent"] == client.get("/chat").json["agent"] == "antigravity"

    assert client.request("DELETE", f"/chat/sessions/{session}").status == 200
    assert client.get("/chat").json["session"] is None
    assert client.request("DELETE", f"/chat/sessions/{session}").status == 404


def test_a_title_given_with_the_job_names_the_conversation(addon, client):
    job = ask(client, chat=True, source="tv", title="Evening film")

    assert addon.agent_antigravity.session_title(job["session_id"]) == "Evening film"


def test_a_conversation_agy_will_not_delete_stays_listed(addon):
    addon.agent_antigravity.CHATS.note("aaaaaaaa-0000-4000-8000-000000000001")

    with pytest.raises(addon.ApiError):
        addon.agent_antigravity.delete_session("aaaaaaaa-0000-4000-8000-000000000001")

    assert "aaaaaaaa-0000-4000-8000-000000000001" in addon.agent_antigravity.CHATS.known()
    # And one with nothing to show is not offered.
    assert not any(
        item["id"].startswith("aaaaaaaa") for item in addon.agent_antigravity.list_sessions()
    )
    addon.agent_antigravity.CHATS.forget("aaaaaaaa-0000-4000-8000-000000000001")


def test_an_id_that_is_not_one_reads_as_no_conversation(addon):
    assert addon.agent_antigravity.read_conversation("..") == ([], [])


# ---------------------------------------------------------------- a turn


def test_a_refused_command_is_a_failure_although_agy_calls_it_a_success(client, stub_behaviour):
    stub_behaviour("STUB_AGY_DENY", "1")
    client.send_json("POST", "/chat/agent", {"agent": "antigravity"})
    client.send_json("POST", "/chat/new")

    job = client.send_json("POST", "/chat", {"prompt": "do it"}).json
    done = finished(client, job["id"])
    client.send_json("POST", "/chat/resume", {"session": done["session_id"]})

    assert (done["status"], done["error"]) == (
        "failed",
        "the turn was not allowed to use: command (see the option antigravity_allow_commands)",
    )
    assert [n["text"] for n in client.get("/chat").json["notices"]] == ["Step was canceled"]


def test_a_failed_turn_says_why(client, stub_behaviour):
    stub_behaviour("STUB_AGY_FAIL", "1")

    job = ask(client)

    assert (job["status"], job["error"]) == ("failed", "the model is overloaded")


def test_nobody_signed_in_is_said_at_once_and_claude_does_not_step_in(
    addon, client, monkeypatch, stub_behaviour
):
    monkeypatch.setattr(addon, "DEFAULT_AGENT", "antigravity")
    stub_behaviour("STUB_AGY_SIGNED_OUT", "1")
    before = len(client.get("/jobs").json["jobs"])

    answer = client.send_json("POST", "/jobs", {"prompt": "hi", "start": True, "source": "tv"})

    assert answer.status == 503
    assert "Antigravity is not signed in" in answer.json["error"]
    assert "agy login --no-browser" in answer.json["error"]
    assert len(client.get("/jobs").json["jobs"]) == before


def test_the_shipped_defaults_are_helium_at_low(addon, client, monkeypatch, tmp_path):
    shipped = (REPO_ROOT / "ai-agent" / "config.yaml").read_text().split("\noptions:\n")[1]
    options = dict(re.findall(r"^ +(\w+): (\S+)$", shipped.split("\nschema:")[0], re.MULTILINE))
    assert options["default_agent"] == next(iter(addon.AGENTS)) == "claude"
    assert options["antigravity_model"] == addon.agent_antigravity.DEFAULT_MODEL
    assert options["antigravity_effort"] == addon.agent_antigravity.DEFAULT_EFFORT

    monkeypatch.setattr(addon, "DEFAULT_AGENT", "antigravity")
    seen = []
    real = addon.agent_antigravity.turn
    monkeypatch.setattr(
        addon.agent_antigravity, "turn", lambda *given: seen.append(real(*given)) or real(*given)
    )
    job = client.send_json("POST", "/jobs", {"prompt": "hi", "start": True, "source": "tv"}).json
    assert finished(client, job["id"])["status"] == "done"

    argv = seen[0][0]
    assert job["agent"] == "antigravity"
    assert argv[argv.index("--model") + 1] == "gemini-helium"
    assert argv[argv.index("--effort") + 1] == "low"


@pytest.mark.parametrize(
    ("agent", "asked", "message"),
    [
        ("antigravity", {"model": "haiku"}, "Antigravity has no model 'haiku'"),
        ("antigravity", {"model": "gemini-helium-xhigh"}, "Antigravity has no model"),
        ("antigravity", {"effort": "xhigh"}, "gemini-helium has no effort 'xhigh'"),
        ("antigravity", {"model": "gemini-helium-low", "effort": "high"}, "has no effort 'high'"),
        ("claude", {"model": "gemini-helium"}, "Claude Code has no model 'gemini-helium'"),
    ],
)
def test_what_an_agent_does_not_have_is_refused_at_once(client, agent, asked, message):
    answer = client.send_json("POST", "/jobs", {"prompt": "x", "agent": agent, **asked})

    assert answer.status == 400
    assert message in answer.json["error"]


@pytest.mark.parametrize("model", ["default", "gemini-stub", "gemini-stub-low", "gemini-single"])
def test_what_it_has_is_taken(client, model):
    assert ask(client, model=model)["status"] == "done"


def test_a_list_of_models_that_cannot_be_read_refuses_nothing(addon, client, monkeypatch):
    monkeypatch.setattr(addon.agent_antigravity, "refresh_models", lambda: False)

    assert ask(client, model="gemini-new")["status"] == "done"


def test_an_agent_that_is_not_installed_says_so(client, stub_behaviour):
    stub_behaviour("STUB_AGY_VERSION", "")

    answer = client.send_json("POST", "/jobs", {"prompt": "hello", "agent": "antigravity"})

    assert answer.status == 503
    assert "Antigravity is not installed yet" in answer.json["error"]


def turn(addon, tmp_path, **job):
    return addon.agent_antigravity.turn({"id": "j1", "prompt": "p", **job}, tmp_path, None)


def test_the_command_line_of_an_ordinary_turn(addon, tmp_path):
    argv, stdin = turn(addon, tmp_path, model="default", effort="low")

    assert json.loads(stdin) == {"event": "user", "message": {"content": "p"}}
    assert argv[argv.index("--mode") + 1] == "accept-edits"
    assert argv[argv.index("--effort") + 1] == "low"
    assert "--model" not in argv and "--agent" not in argv
    allowed = json.loads(argv[argv.index("--settings") + 1])["permissions"]["allow"]
    assert allowed == ["read_file(*)", "write_file(*)"]


def test_effort_is_left_out_where_the_model_settles_it(addon, tmp_path):
    addon.agent_antigravity.refresh_models()

    assert addon.agent_antigravity.models() == [
        "default",
        "gemini-stub",
        "gemini-single",
        "gemini-helium",
    ]
    assert "--effort" in turn(addon, tmp_path, model="gemini-stub", effort="low")[0]
    assert "--effort" not in turn(addon, tmp_path, model="gemini-stub-low", effort="high")[0]
    assert "--effort" not in turn(addon, tmp_path, model="gemini-single", effort="high")[0]


@pytest.mark.parametrize("allowed", [True, False])
def test_commands_are_for_the_user_to_allow(addon, monkeypatch, tmp_path, allowed):
    """Whether the turn names the tool or not."""
    agy = addon.agent_antigravity
    monkeypatch.setattr(agy, "ALLOW_COMMANDS", allowed)
    argv, _ = turn(addon, tmp_path, tools=["Bash", "Read"])

    rules = json.loads(argv[argv.index("--settings") + 1])["permissions"]["allow"]
    assert rules == (["command(*)"] if allowed else []) + ["read_file(*)"]


def test_the_option_is_what_allows_them():
    code = "import agent_antigravity as a; print(a.ALLOWED_ACTIONS)"
    for value, expected in ((True, True), (False, False), (None, False)):
        with tempfile.TemporaryDirectory() as data:
            (Path(data) / "options.json").write_text(
                json.dumps({"antigravity_allow_commands": value})
            )
            done = subprocess.run(  # noqa: S603 - our own interpreter
                [sys.executable, "-c", code],
                env={**os.environ, "ADDON_DATA": data, "PYTHONPATH": str(REPO_ROOT / "ai-agent")},
                capture_output=True,
                text=True,
                check=True,
            )
        assert ("command(*)" in done.stdout) is expected


def test_the_size_of_a_conversation_is_told_without_a_window(addon, client, tmp_path):
    assert ask(client)["context"] == {"used": 20300, "window": None, "left_percent": None}
    assert addon.agent_antigravity.context_of({}) is None
    assert addon.agent_antigravity.context_of({}, tmp_path) is None


def test_default_mode_is_the_empty_setting(addon, tmp_path):
    argv, _ = turn(addon, tmp_path, permission_mode="default")

    assert "--mode" not in argv
    assert json.loads(argv[argv.index("--settings") + 1])["agentMode"] == ""


def test_saved_permission_rules_survive_the_turn_s_own(addon, tmp_path):
    path = addon.agent_antigravity.SETTINGS_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"permissions": {"allow": ["mcp(*)"], "deny": ["command(rm)"]}}')

    argv, _ = turn(addon, tmp_path)
    rules = json.loads(argv[argv.index("--settings") + 1])["permissions"]
    path.unlink()

    assert rules["allow"] == ["mcp(*)", "read_file(*)", "write_file(*)"]
    assert rules["deny"][0] == "command(rm)"
    assert f"read_file({addon.agent_claude.HOME})" in rules["deny"]


def test_a_lean_turn_is_a_custom_agent_with_the_tools_it_named(addon, tmp_path):
    argv, _ = turn(
        addon, tmp_path, lean=True, tools=["WebSearch", "WebFetch"], system_prompt="Be brief."
    )
    path = next(tmp_path.glob(".agents/agents/turn-*.md"))
    written = path.read_text()

    assert argv[argv.index("--agent") + 1] == path.stem
    assert "--disable-slash-commands" in argv
    assert "excludeDefaultComponents: true" in written and written.endswith("\nBe brief.\n")
    assert "  - search_web\n  - read_url_content\n" in written
    allowed = json.loads(argv[argv.index("--settings") + 1])["permissions"]["allow"]
    assert allowed == ["read_url(*)"]


def test_a_prompt_alone_keeps_the_tools(addon, tmp_path):
    turn(addon, tmp_path, system_prompt="Be brief.")

    written = next(tmp_path.glob(".agents/agents/turn-*.md")).read_text()
    assert "excludeDefaultComponents" not in written and "tools:" not in written


def test_a_turn_without_tools_is_allowed_nothing_and_leaves_nothing_behind(addon, client):
    job = ask(client, lean=True)

    assert job["status"] == "done"
    assert not list((addon.JOBS_DIR / job["id"]).rglob("turn-*.md"))


def test_a_tool_agy_does_not_have_is_refused_before_it_hangs(client):
    answer = client.send_json(
        "POST", "/jobs", {"prompt": "x", "agent": "antigravity", "tools": ["Teleport"]}
    )

    assert answer.status == 400 and "Teleport" in answer.json["error"]


def test_a_stream_is_read_while_it_is_being_written(addon, tmp_path):
    agy = addon.agent_antigravity
    assert agy.stream_result(tmp_path) is None
    assert agy.stream_session(tmp_path) is None
    session = "aaaaaaaa-0000-4000-8000-000000000002"
    call = {"parameters": {"AbsolutePath": "/data/x/notes.md"}}
    steps = [
        {"step_index": 1, "step_type": "agent_response", "text_delta": "one"},
        {"step_index": 2, "step_type": "tool", "tool_name": "view_file", "tool_info": call},
        {"step_index": 2, "step_type": "tool", "tool_name": "view_file", "tool_info": call},
        {"step_index": 3, "step_type": "agent_response", "text_delta": "tw"},
        {"step_index": 3, "step_type": "agent_response", "text_delta": "o"},
    ]
    lines = [{"event": "init", "conversation_id": session}, 5]
    lines += [{"event": "step_update", "step_update": step} for step in steps]
    text = "\n".join(json.dumps(line) for line in lines) + '\n{"event": "resu'
    (tmp_path / "stream.jsonl").write_text(text)

    assert agy.stream_text(tmp_path) == "one\ntwo"
    assert agy.stream_activity(tmp_path) == [{"tool": "view_file", "target": "notes.md"}]
    assert agy.stream_session(tmp_path) == session


# ---------------------------------------------------------------- the account


def test_the_limits_are_a_week_and_nothing_else(client):
    reading = client.get(f"/usage{AGY}").json

    assert reading["available"] is True and reading["enough"] is True
    assert reading["session"] is None
    assert reading["week"]["percent"] == 10.0
    assert reading["worst"]["kind"] == "week"


def test_a_spent_week_stops_agy_and_not_claude(client, stub_behaviour):
    stub_behaviour("STUB_AGY_WEEK_LEFT", "0.05")

    refused = client.send_json(
        "POST", "/jobs", {"prompt": "x", "agent": "antigravity", "start": True}
    )
    other = client.send_json("POST", "/jobs", {"prompt": "x", "start": True})

    assert refused.status == 429 and "week" in refused.json["error"]
    assert other.status == 201


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ((False, "no network"), "no network"),
        ((True, "nonsense"), "unexpected answer"),
        ((True, '{"command": {"data": {"groups": [{"buckets": [{}]}]}}}'), "no windows"),
    ],
)
def test_limits_that_cannot_be_read_stop_nothing(addon, client, monkeypatch, answer, reason):
    agy = addon.agent_antigravity
    monkeypatch.setattr(agy, "signed_in", lambda: True)
    monkeypatch.setattr(agy.ACCOUNT, "run", lambda *_args, **_more: answer)

    reading = addon.read_usage("antigravity", force=True)

    assert reading["available"] is False and reason in reading["reason"]


def test_the_fullest_group_of_models_is_the_one_shown(addon, monkeypatch):
    agy = addon.agent_antigravity
    groups = [
        {"buckets": [{"window": window, "remaining_fraction": left}]}
        for window, left in (("weekly", 0.8), ("weekly", 0.3), ("5h", 0.5))
    ]
    text = json.dumps({"command": {"data": {"groups": groups}}})
    monkeypatch.setattr(agy, "signed_in", lambda: True)
    monkeypatch.setattr(agy.ACCOUNT, "run", lambda *_args, **_more: (True, text))

    found = agy.read_windows()

    assert (found["week"]["percent"], found["session"]["percent"]) == (70.0, 50.0)


def test_nobody_signed_in(client, stub_behaviour):
    stub_behaviour("STUB_AGY_SIGNED_OUT", "1")

    assert client.get(f"/usage{AGY}").json["reason"] == "not signed in"
    assert client.get(f"/health{AGY}").json["logged_in"] is False


def test_agy_is_not_asked_over_and_over_while_nobody_is_signed_in(addon, monkeypatch):
    agy = addon.agent_antigravity
    asked = []
    monkeypatch.setitem(agy.KEEP, "due", float("-inf"))
    monkeypatch.setitem(agy.SIGNED_IN, "checked_at", float("-inf"))
    monkeypatch.setitem(agy.SIGNED_IN, "value", False)
    monkeypatch.setattr(
        type(agy.ACCOUNT), "run", lambda _self, argv, **_: asked.append(argv[1]) or (False, "")
    )

    agy.keep_the_sign_in_warm()
    agy.keep_the_sign_in_warm()
    assert asked == ["login"]

    assert agy.signed_in() is False
    assert len(asked) == 2, "a page that is open still learns of a sign-in at once"


def test_the_sign_in_is_used_now_and_then_so_it_does_not_run_out(addon, monkeypatch, capsys):
    agy = addon.agent_antigravity
    asked = []
    monkeypatch.setattr(agy, "refresh_models", lambda: asked.append(1) or len(asked) > 1)

    agy.keep_the_sign_in_warm()
    agy.keep_the_sign_in_warm()
    assert len(asked) == 1 and "signing in again may be needed" in capsys.readouterr().out
    assert agy.KEEP["due"] <= time.monotonic() + agy.KEEP_RETRY_SEC

    agy.KEEP["due"] = float("-inf")
    agy.keep_the_sign_in_warm()
    assert len(asked) == 2 and agy.KEEP["due"] > time.monotonic() + agy.KEEP_RETRY_SEC


def test_health_describes_the_agent_that_was_asked_about(addon, client):
    health = client.get(f"/health{AGY}").json

    assert (health["agent"], health["agent_name"]) == ("antigravity", "Antigravity")
    assert health["version"] == "1.6.4" and health["logged_in"] is True
    assert [agent["id"] for agent in health["agents"]] == list(addon.AGENTS)
    assert "accept-edits" in health["permission_modes"]


# ---------------------------------------------------------------- installing


@pytest.fixture
def release(addon, monkeypatch, tmp_path):
    """Google's download server, with a build of one line on it."""
    agy = addon.agent_antigravity
    program = b"#!/bin/sh\necho 1.7.0\n"
    offer = {"member": "antigravity", "kind": tarfile.REGTYPE, "sha512": None}
    monkeypatch.setattr(agy.ACCOUNT, "local_bin", tmp_path / "bin")

    def urlopen(url, timeout):
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
            entry = tarfile.TarInfo(offer["member"])
            entry.type, entry.size = offer["kind"], len(program)
            tar.addfile(entry, io.BytesIO(program))
        archive = buffer.getvalue()
        if url != "https://example.test/agy":
            digest = offer["sha512"] or hashlib.sha512(archive).hexdigest()
            manifest = {"version": "1.7.0", "url": "https://example.test/agy", "sha512": digest}
            return io.BytesIO(json.dumps(manifest).encode())
        return io.BytesIO(archive)

    # gzip stamps the time, so both downloads have to happen at one.
    monkeypatch.setattr("gzip.time.time", lambda: 0)
    monkeypatch.setattr(agy.urllib.request, "urlopen", urlopen)
    return offer


def test_a_build_is_checked_and_swapped_in(addon, release, tmp_path):
    done = addon.agent_antigravity.install("latest")

    assert done.returncode == 0, done.stderr
    assert (tmp_path / "bin" / "agy").read_text().endswith("echo 1.7.0\n")
    assert [path.name for path in (tmp_path / "bin").iterdir()] == ["agy"]
    assert addon.agent_antigravity.refresh_available() == "1.7.0"


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"sha512": "0" * 128}, "sha512"),
        ({"kind": tarfile.DIRTYPE}, "no program"),
    ],
)
def test_a_build_that_is_not_right_is_not_installed(addon, release, tmp_path, change, error):
    release.update(change)

    done = addon.agent_antigravity.install("latest")

    assert done.returncode == 1 and error in done.stderr
    assert not (tmp_path / "bin" / "agy").exists()


def test_an_update_is_recorded_for_its_own_agent(addon, monkeypatch):
    agy = addon.agent_antigravity
    done = addon.subprocess.CompletedProcess([], 0, "installed", "")
    monkeypatch.setattr(agy, "install", lambda _target: done)
    monkeypatch.setattr(agy, "refresh_available", lambda: "1.6.4")
    versions = iter(["1.6.3", "1.6.4"])
    monkeypatch.setattr(agy, "installed_version", lambda force=False: next(versions))

    state = addon.start_update("antigravity", "latest", wait=True)

    assert state["status"] == "done" and state["changed"] and state["plugins"] is None
    addon.update_state_path("antigravity").unlink()


def test_only_the_newest_build_can_be_asked_for(client):
    answer = client.send_json("POST", f"/update{AGY}&target=1.6.0")

    assert answer.status == 400 and "Antigravity" in answer.json["error"]


@pytest.mark.parametrize(("status", "outcome"), [("done", "installed"), ("failed", "failed")])
def test_the_first_start_installs_whatever_auto_update_says(addon, monkeypatch, status, outcome):
    agy = addon.agent_antigravity
    monkeypatch.setattr(addon, "AUTO_UPDATE", False)
    monkeypatch.setattr(agy, "installed_version", lambda force=False: None)
    monkeypatch.setattr(agy, "refresh_available", lambda: "1.6.4")
    monkeypatch.setattr(addon, "start_update", lambda *_args, **_more: {"status": status})

    assert addon.auto_update_pass("antigravity") == outcome


# ---------------------------------------------------------------- MCP servers


def test_servers_are_listed_and_switched_where_agy_keeps_them(addon, client):
    path = addon.agent_antigravity.MCP_CONFIG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    servers = {
        "files": {"command": "npx", "args": ["files"]},
        "away": {"serverUrl": "https://example.test/mcp?key=secret", "disabled": True},
        "stuck": {"command": "x", "locked": True},
        "broken": 5,
    }
    path.write_text(json.dumps({"mcpServers": servers}))

    listed = {server["name"]: server for server in client.get(f"/mcp{AGY}").json["servers"]}
    assert set(listed) == {"files", "away", "stuck"}
    assert listed["away"]["enabled"] is False
    assert listed["away"]["summary"] == "https://example.test/mcp"

    def switch(name, enabled):
        return client.send_json("POST", f"/mcp/{name}{AGY}", {"enabled": enabled})

    assert switch("files", True).json["changed"] is False
    assert switch("files", False).json["changed"] is True
    assert json.loads(path.read_text())["mcpServers"]["files"]["disabled"] is True
    assert switch("stuck", False).status == 502
    assert switch("nobody", True).status == 404
    path.unlink()


def test_each_agent_has_its_own_files_and_settings(addon, client):
    ours = client.get(f"/files{AGY}").json["files"]
    theirs = client.get("/files").json["files"]

    assert {entry["path"] for entry in ours}.isdisjoint(entry["path"] for entry in theirs)
    saved = client.send_json("PUT", f"/settings{AGY}", {"permissions": {"allow": ["mcp(*)"]}})
    assert saved.status == 200
    assert client.get(f"/settings{AGY}").json["path"] == str(addon.agent_antigravity.SETTINGS_PATH)
    addon.agent_antigravity.SETTINGS_PATH.unlink()


def test_broken_settings_refuse_the_turn_rather_than_lose_its_rules(addon, client, tmp_path):
    path = addon.agent_antigravity.SETTINGS_PATH
    before = path.read_text() if path.exists() else None
    path.write_text('{"permissions": {"deny": ["command(rm)"]},}')
    try:
        job = ask(client)
    finally:
        path.unlink() if before is None else path.write_text(before)

    assert job["status"] == "failed"
    assert str(path) in job["error"]
