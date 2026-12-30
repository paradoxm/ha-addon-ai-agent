"""What api.py and the console rely on, asked of every agent there is.

Nothing here names an agent: one more in agents.AGENTS is one more run of these.
"""

import json
import re
import threading
import time
from pathlib import Path

import agents
import pytest
from conftest import tar_skill, wait_until

SHAPE = {"id", "status", "agent", "result", "error", "session_id", "files", "refused", "context"}


@pytest.fixture(params=list(agents.AGENTS))
def name(request, addon) -> str:
    return request.param


def run(client, name, **more) -> dict:
    job = client.send_json(
        "POST", "/jobs", {"agent": name, "prompt": "hi", "start": True, **more}
    ).json
    return wait_until(
        lambda: (
            (state := client.get(f"/jobs/{job['id']}").json)["status"] in {"done", "failed"}
            and state
        )
    )


def test_the_server_knows_no_agent_by_name():
    source = Path(agents.__file__).with_name("api.py").read_text()

    for each in agents.AGENTS:
        assert not re.search(rf"[\"']{each}[\"']|agent_{each}", source)


def test_a_job_ends_in_the_same_shape(client, name):
    done = run(client, name)

    assert done["status"] == "done", done["error"]
    assert done.keys() >= SHAPE
    assert done["agent"] == name and done["result"] and done["refused"] == []


def test_a_turn_streams_can_be_frozen_and_is_stopped(client, name, stub_behaviour):
    stub_behaviour("STUB_SLEEP", "20")
    job = client.send_json("POST", "/jobs", {"agent": name, "prompt": "hi", "start": True}).json
    path = f"/jobs/{job['id']}"
    running = wait_until(lambda: (state := client.get(path).json)["status"] == "running" and state)

    assert isinstance(running["activity"], list) and isinstance(running["partial"], str)
    assert client.send_json("POST", f"{path}/pause").status == 200
    assert client.get(path).json["paused"] is True
    assert client.send_json("POST", f"{path}/resume").status == 200
    assert client.send_json("POST", f"{path}/cancel").status == 200
    stopped = wait_until(lambda: (state := client.get(path).json)["status"] == "failed" and state)
    assert stopped["error"] == "stopped"


def test_a_conversation_is_named_continued_and_deleted(client, name):
    first = run(client, name, chat=True, source="contract", title="From the contract")
    session = first["session_id"]
    second = run(client, name, chat=True, source="contract", resume=session)

    assert second["session_id"] == session
    client.send_json("POST", "/chat/agent", {"agent": name})
    listed = client.get("/chat/sessions").json["sessions"]
    entry = next(each for each in listed if each["id"] == session)
    assert entry["title"] == "From the contract"
    assert entry.keys() >= {"preview", "messages", "updated_at", "custom"}

    renamed = client.send_json("POST", "/chat/rename", {"session": session, "title": "Again"})
    assert (renamed.status, renamed.json["title"]) == (200, "Again")
    wait_until(lambda: not client.get("/chat").json["pending"])
    assert client.request("DELETE", f"/chat/sessions/{session}").status == 200
    assert not agents.AGENTS[name].has_session(session)
    client.send_json("POST", "/chat/agent", {"agent": "claude"})


def test_a_conversation_carried_on_is_noticed(client, name):
    cli = agents.AGENTS[name]
    first = run(client, name, chat=True, source="tv")
    before = cli.session_stamp(first["session_id"])

    run(client, name, chat=True, source="tv", resume=first["session_id"])

    assert before is not None and cli.session_stamp(first["session_id"]) != before
    assert cli.session_stamp("00000000-0000-0000-0000-000000000000") is None


def test_a_conversation_nobody_knows_fails_and_opens_no_other(client, name):
    unknown = "11111111-2222-4333-8444-555555555555"
    done = run(client, name, chat=True, source="tv", resume=unknown)

    assert done["status"] == "failed"
    assert unknown in done["error"] and done["session_id"] in {None, unknown}
    assert agents.AGENTS[name].session_stamp(unknown) is None


def test_compact_typed_as_a_prompt_is_the_command(client, name):
    first = run(client, name, chat=True, source="bot")
    asked = {"chat": True, "source": "bot", "resume": first["session_id"], "prompt": "/compact"}
    if "compact" not in agents.AGENTS[name].COMMANDS:
        refused = client.send_json("POST", "/jobs", {"agent": name, "start": True, **asked})
        assert refused.status == 400 and "has no command 'compact'" in refused.json["error"]
        return
    done = run(client, name, **asked)

    assert (done["status"], done["command"]) == ("done", "compact")


def test_a_full_week_looks_the_same_whoever_is_working(
    addon, client, name, monkeypatch, stub_behaviour
):
    """The guard's fields on a running turn, and the refusal of the next one."""
    stub_behaviour("STUB_SLEEP", "30")
    job = client.send_json("POST", "/jobs", {"agent": name, "prompt": "x", "start": True}).json
    wait_until(lambda: client.get(f"/jobs/{job['id']}").json["status"] == "running")
    soon = (addon.datetime.now(addon.UTC) + addon.timedelta(hours=1)).isoformat()
    monkeypatch.setattr(
        agents.AGENTS[name]._module,
        "read_windows",
        lambda: {"session": None, "week": {"percent": 99.5, "resets_at": soon}},
    )
    addon.USAGE_CACHE[name].update(checked_at=float("-inf"), value=None)
    addon.USAGE_BACKOFF[name] = 0.0
    try:
        usage = client.get(f"/usage?agent={name}").json
        addon.hold_for_limits(job["id"])
        held = client.get(f"/jobs/{job['id']}").json
        refused = client.send_json("POST", "/jobs", {"agent": name, "prompt": "y", "start": True})

        assert usage["enough"] is False
        assert (usage["worst"]["kind"], usage["worst"]["resets_at"]) == ("week", soon)
        assert (held["paused"], held["paused_reason"]) == (True, "limits")
        assert held["resumes_at"] == soon
        assert refused.status == 429 and "week" in refused.json["error"]
    finally:
        client.send_json("POST", f"/jobs/{job['id']}/cancel")
        addon.USAGE_CACHE[name].update(checked_at=float("-inf"), value=None)


def test_a_week_that_is_days_away_holds_nothing_and_queues_nothing(
    addon, client, name, monkeypatch, stub_behaviour
):
    stub_behaviour("STUB_SLEEP", "30")
    job = client.send_json("POST", "/jobs", {"agent": name, "prompt": "x", "start": True}).json
    wait_until(lambda: client.get(f"/jobs/{job['id']}").json["status"] == "running")
    before = len(client.get("/jobs").json["jobs"])
    far = (addon.datetime.now(addon.UTC) + addon.timedelta(days=5)).isoformat()
    monkeypatch.setattr(
        agents.AGENTS[name]._module,
        "read_windows",
        lambda: {"session": None, "week": {"percent": 99.5, "resets_at": far}},
    )
    addon.USAGE_CACHE[name].update(checked_at=float("-inf"), value=None)
    try:
        addon.hold_for_limits(job["id"])
        refused = client.send_json("POST", "/jobs", {"agent": name, "prompt": "y", "start": True})

        assert client.get(f"/jobs/{job['id']}").json["paused"] is False
        assert refused.status == 429
        assert len(client.get("/jobs").json["jobs"]) == before
    finally:
        client.send_json("POST", f"/jobs/{job['id']}/cancel")
        addon.USAGE_CACHE[name].update(checked_at=float("-inf"), value=None)


def test_limits_are_read_as_soon_as_somebody_signs_in(addon, client, name, monkeypatch):
    windows = {"reason": "not signed in"}
    monkeypatch.setattr(agents.AGENTS[name]._module, "read_windows", lambda: dict(windows))
    addon.USAGE_CACHE[name].update(checked_at=float("-inf"), value=None)
    addon.USAGE_BACKOFF[name] = 0.0
    assert client.get(f"/usage?agent={name}").json["reason"] == "not signed in"

    windows.clear()
    windows["week"] = {"percent": 10.0, "resets_at": None}

    assert client.get(f"/usage?agent={name}").json["week"]["percent"] == 10.0
    addon.USAGE_CACHE[name].update(checked_at=float("-inf"), value=None)


def test_a_job_left_unstarted_for_a_day_is_dropped(addon, client, name):
    old = client.send_json("POST", "/jobs", {"agent": name, "prompt": "old"}).json["id"]
    new = client.send_json("POST", "/jobs", {"agent": name, "prompt": "new"}).json["id"]
    addon.update_job(old, created_at="2026-01-01T00:00:00+00:00")

    addon.prune_jobs()

    assert client.get(f"/jobs/{old}").status == 404
    assert client.get(f"/jobs/{new}").status == 200


def test_a_lean_turn_with_its_own_prompt_and_a_tool(client, name):
    done = run(client, name, lean=True, system_prompt="Be brief.", tools=["WebSearch"])

    assert done["status"] == "done", done["error"]


def test_choices_are_offered_and_anything_else_is_refused(client, name):
    health = client.get(f"/health?agent={name}").json

    assert health["default_model"] in health["models"]
    assert health["default_permission_mode"] in health["permission_modes"]
    assert not any("bypass" in mode or "skip" in mode for mode in health["permission_modes"])
    assert health["hints"].keys() == {"sign_in", "mcp_add", "memory"}
    for field in ("effort", "permission_mode", "command"):
        wrong = {"agent": name, "prompt": "hi", field: "no-such-thing"}
        assert client.send_json("POST", "/jobs", wrong).status == 400


def test_settings_files_and_mcp_have_the_same_routes(client, name):
    asked = f"?agent={name}"
    settings = client.get(f"/settings{asked}")
    if client.get(f"/health{asked}").json["has_settings"]:
        assert client.send_json("PUT", f"/settings{asked}", settings.json["settings"]).status == 200
    else:
        assert settings.status == client.send_json("PUT", f"/settings{asked}", {}).status == 404
    assert {each["key"] for each in client.get(f"/files{asked}").json["files"]} == {
        "config",
        "memory",
    }
    assert client.request("PUT", f"/files/memory{asked}", body=b"hello").status == 200
    assert client.get(f"/files/memory{asked}").json["text"] == "hello"
    assert client.get(f"/mcp{asked}").json["servers"] == []


def test_a_skill_goes_to_every_agent_or_to_the_one_named(client, name):
    def listed(agent):
        return {each["name"] for each in client.get(f"/skills?agent={agent}").json["skills"]}

    assert client.request("POST", "/skills", body=tar_skill(name="shared")).status == 201
    archive = tar_skill(name="own")
    assert client.request("POST", f"/skills?agent={name}", body=archive).status == 201

    assert all("shared" in listed(each) for each in agents.AGENTS)
    assert [each for each in agents.AGENTS if "own" in listed(each)] == [name]
    assert client.get(f"/skills/own/archive?agent={name}").status == 200
    assert client.request("DELETE", "/skills/shared").status == 200
    assert client.request("DELETE", "/skills/own").status == 200
    assert client.request("DELETE", "/skills/own").status == 404


def test_first_start_defaults_are_written_once(name):
    agent = agents.AGENTS[name]
    if agent.SETTINGS_PATH is None:
        return
    kept = agent.SETTINGS_PATH.read_text() if agent.SETTINGS_PATH.exists() else None
    agent.SETTINGS_PATH.unlink(missing_ok=True)

    agent.prepare()
    assert json.loads(agent.SETTINGS_PATH.read_text())
    agent.SETTINGS_PATH.write_text('{"mine": true}')
    agent.prepare()
    assert json.loads(agent.SETTINGS_PATH.read_text())["mine"] is True

    agent.SETTINGS_PATH.unlink()
    if kept is not None:
        agent.SETTINGS_PATH.write_text(kept)


def test_what_was_refused_is_said_even_when_the_turn_went_well(addon, tmp_path):
    claude = {"type": "result", "result": "ok", "permission_denials": [{"tool_name": "WebFetch"}]}
    (tmp_path / "stream.jsonl").write_text(json.dumps(claude))
    assert addon.agent_claude.stream_result(tmp_path)["refused"] == ["WebFetch"]

    result = {"status": "SUCCESS", "response": "ok", "denied_actions": [{"action": "command(rm)"}]}
    (tmp_path / "stream.jsonl").write_text(json.dumps({"event": "result", "result": result}))
    found = addon.agent_antigravity.stream_result(tmp_path)
    assert found["refused"] == ["command(rm)"] and not found["is_error"]


# --------------------------------------------------------------------------- #
# the Unix user behind an agent
# --------------------------------------------------------------------------- #


class Recorder:
    """Stands in for libc: these tests are not root and cannot become anybody."""

    def __init__(self):
        self.calls = []

    def setfsuid(self, uid):
        self.calls.append(("uid", uid))
        return 0

    def setfsgid(self, gid):
        self.calls.append(("gid", gid))
        return 0


def test_an_account_acts_and_starts_things_as_its_user(monkeypatch, tmp_path):
    import common

    account = common.Account("nobody-here")
    common.ACCOUNTS.remove(account)
    assert account.ids is None and account.spawn() == {"env": account.env}

    entry = type("Entry", (), {"pw_uid": 4242, "pw_gid": 4243})
    monkeypatch.setattr(common.pwd, "getpwnam", lambda _name: entry)
    account = common.Account("somebody")
    common.ACCOUNTS.remove(account)
    assert account.ids == (4242, 4243) and account.tmp == Path("/run/agent-somebody")

    libc, owned = Recorder(), []
    monkeypatch.setattr(common, "LIBC", libc)
    monkeypatch.setattr(common.os, "chown", lambda path, *ids, **_more: owned.append(str(path)))
    account.home, account.tmp = tmp_path / "home", tmp_path / "tmp"
    account.chat_dir = account.home / "chat"
    account.home.mkdir()
    (account.home / "restored").write_text("from a backup")

    account.prepare()

    assert {str(account.home / "restored"), str(account.home), str(account.tmp)} <= set(owned)
    assert account.home.stat().st_mode & 0o777 == 0o700
    assert libc.calls == [("gid", 4243), ("uid", 4242), ("uid", 0), ("gid", 0)]
    spawn = account.spawn()
    assert (spawn["user"], spawn["group"], spawn["extra_groups"]) == (4242, 4243, [])


def test_as_root_the_data_folder_is_closed(addon, monkeypatch):
    monkeypatch.setattr(addon.os, "geteuid", lambda: 0)

    addon.prepare()

    assert addon.OPTIONS_PATH.stat().st_mode & 0o777 == 0o600
    assert addon.DATA.stat().st_mode & 0o777 == 0o711


def test_an_agent_is_started_without_the_add_on_s_tokens():
    for agent in agents.AGENTS.values():
        assert not {"SUPERVISOR_TOKEN", "HASSIO_TOKEN", "ADDON_INTERNAL_TOKEN"} & set(
            agent.ACCOUNT.env
        )


@pytest.fixture
def aged(monkeypatch, name):
    """Makes conversations look as if nobody had carried them on for that many days."""
    module = agents.AGENTS[name]._module
    real, ages = module.session_stamp, {}

    def stamp(session):
        found = real(session)
        return found and found - ages.get(session, 0) * 24 * 3600 * 10**9

    monkeypatch.setattr(module, "session_stamp", stamp)
    return ages


def test_a_callers_conversation_is_deleted_after_a_month(addon, client, name, aged):
    old, recent = (run(client, name, chat=True, source="tv")["session_id"] for _ in range(2))
    aged.update({old: addon.SESSION_DAYS + 1, recent: addon.SESSION_DAYS - 1})
    addon.create_job({"prompt": "never started, so no conversation"})

    addon.forget_old_sessions()

    assert not agents.AGENTS[name].has_session(old)
    assert agents.AGENTS[name].has_session(recent)
    assert old not in addon.read_json(addon.CALLERS_PATH)


def test_a_conversation_of_the_console_is_never_deleted_for_its_age(addon, client, name, aged):
    client.send_json("POST", "/chat/new")
    own = run(client, name, chat=True)["session_id"]
    taken_over = run(client, name, chat=True, source="tv")["session_id"]
    run(client, name, chat=True, resume=taken_over)
    aged.update({own: 400, taken_over: 400})

    addon.forget_old_sessions()

    assert agents.AGENTS[name].has_session(own)
    assert agents.AGENTS[name].has_session(taken_over)
    client.send_json("POST", "/chat/new")


def test_a_conversation_that_cannot_be_deleted_is_tried_again(
    addon, client, name, aged, monkeypatch
):
    old = run(client, name, chat=True, source="tv")["session_id"]
    aged[old] = 400

    def refuse(_session):
        raise addon.ApiError(502, "the CLI would not")

    with monkeypatch.context() as patched:
        patched.setattr(addon, "forget_session", refuse)
        addon.forget_old_sessions()
    assert old in addon.read_json(addon.CALLERS_PATH)

    addon.forget_old_sessions()
    assert not agents.AGENTS[name].has_session(old)


def test_the_cleanup_outlives_a_failure(addon, monkeypatch):
    class Enough(Exception):
        pass

    def fail():
        raise OSError("no space left on device")

    def sleep(seconds):
        assert seconds == addon.CHECK_INTERVAL_SEC
        raise Enough

    monkeypatch.setattr(addon, "forget_old_sessions", fail)
    monkeypatch.setattr(addon, "time", type("Clock", (), {"sleep": staticmethod(sleep)}))

    with pytest.raises(Enough):
        addon.forget_old_sessions_loop()


# --------------------------------------------------------------------------- #
# asking for a job, waiting for it, sending it again
# --------------------------------------------------------------------------- #


def ask(client, **fields):
    return client.send_json("POST", "/jobs", {"prompt": "hi", "agent": "claude", **fields})


def ended(client, job_id):
    return client.get(f"/jobs/{job_id}?wait=30").json


def test_waiting_answers_as_soon_as_the_job_ends(client, stub_behaviour):
    stub_behaviour("STUB_SLEEP", "1")
    began = time.monotonic()

    job = ended(client, ask(client, start=True).json["id"])

    assert job["status"] == "done"
    assert 0.9 < time.monotonic() - began < 15


def test_waiting_gives_the_job_as_it_stands_when_the_time_is_up(client):
    job = ask(client).json

    assert client.get(f"/jobs/{job['id']}?wait=1").json["status"] == "created"
    client.request("DELETE", f"/jobs/{job['id']}")


@pytest.mark.parametrize("wait", ["61", "-1", "soon", "", "1.5"])
def test_a_wait_that_is_no_number_of_seconds_is_refused(client, wait):
    job = ask(client).json

    assert client.get(f"/jobs/{job['id']}?wait={wait}").status == 400
    client.request("DELETE", f"/jobs/{job['id']}")


def test_the_same_request_twice_is_one_job(client):
    first = ask(client, request_id="order-1", source="tv", start=True).json
    again = ask(client, request_id="order-1", source="tv", start=True)
    other = ask(client, request_id="order-1", source="bot").json

    assert again.status == 201
    assert again.json["id"] == first["id"]
    assert other["id"] != first["id"], "another caller's numbers are its own"
    assert ended(client, first["id"])["status"] == "done"
    client.request("DELETE", f"/jobs/{other['id']}")


def test_the_same_request_twice_at_once_is_one_job(client):
    made = []
    workers = [
        threading.Thread(target=lambda: made.append(ask(client, request_id="at-once").json["id"]))
        for _ in range(6)
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=30)

    assert len(made) == 6
    assert len(set(made)) == 1
    client.request("DELETE", f"/jobs/{made[0]}")


@pytest.mark.parametrize(
    ("fields", "named"),
    [
        ({"effrot": "low"}, "effrot"),
        ({"start": "false"}, "start"),
        ({"chat": 1}, "chat"),
        ({"request_id": ""}, "request_id"),
        ({"request_id": 7}, "request_id"),
    ],
)
def test_a_slip_in_the_request_is_named_rather_than_ignored(client, fields, named):
    answer = ask(client, **fields)

    assert answer.status == 400
    assert named in answer.json["error"]


def test_a_stopped_job_can_be_told_from_a_failed_one(client, stub_behaviour):
    stub_behaviour("STUB_SLEEP", "30")
    running = ask(client, start=True).json["id"]
    wait_until(lambda: client.get(f"/jobs/{running}").json["status"] == "running")
    waiting = ask(client, start=True).json["id"]

    for job_id in (waiting, running):
        client.request("POST", f"/jobs/{job_id}/cancel")
        job = ended(client, job_id)
        assert (job["status"], job["cancelled"]) == ("failed", True)

    stub_behaviour("STUB_SLEEP", "0")
    stub_behaviour("STUB_FAIL", "1")
    job = ended(client, ask(client, start=True).json["id"])
    assert (job["status"], job["cancelled"]) == ("failed", False)


def test_the_list_of_jobs_can_be_narrowed(client):
    ids = [ask(client, source=source).json["id"] for source in ("lists-a", "lists-b", "lists-a")]

    def listed(query):
        return [job["id"] for job in client.get(f"/jobs?{query}").json["jobs"]]

    assert listed("source=lists-a") == [ids[2], ids[0]]
    assert listed("source=lists-a&limit=1") == [ids[2]]
    assert listed("source=lists-a&status=done") == []
    assert listed("source=lists-a&agent=antigravity") == []
    assert set(ids) <= set(listed("status=created&agent=claude"))
    assert client.get("/jobs?limit=0").status == 400
    for job_id in ids:
        client.request("DELETE", f"/jobs/{job_id}")


def test_the_conversations_of_either_agent_can_be_listed(addon, client):
    shown = addon.console_agent()

    for agent in ("claude", "antigravity"):
        assert client.get(f"/chat/sessions?agent={agent}").json["agent"] == agent
    assert client.get("/chat/sessions").json["agent"] == shown == addon.console_agent()
