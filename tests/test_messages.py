"""Saying something more to a job that is under way."""

import json

import pytest
from conftest import wait_until


def start(client, prompt="count the lamps", **fields):
    job = client.send_json("POST", "/jobs", {"prompt": prompt, "start": True, **fields}).json
    reach(client, job["id"], "running")
    return job["id"]


def reach(client, job_id, *statuses):
    def there():
        job = client.get(f"/jobs/{job_id}").json
        return job if job["status"] in statuses else None

    return wait_until(there, description=f"{job_id} to be {statuses}")


def say(client, job_id, text="and the doors"):
    return client.send_json("POST", f"/jobs/{job_id}/messages", {"text": text})


def test_a_message_is_read_and_answered_in_the_same_turn(client, stub_behaviour):
    stub_behaviour("STUB_SLEEP", "2")
    job_id = start(client)

    answer = say(client, job_id, " and {job_dir}/in/plan.png ")

    assert answer.status == 200
    message = answer.json["message"]
    assert (answer.json["job"], answer.json["status"]) == (job_id, "running")
    assert message["text"].endswith(f"{job_id}/in/plan.png") and message["heard"] is False
    assert client.get(f"/jobs/{job_id}").json["messages"] == [message]
    done = reach(client, job_id, "done", "failed")
    assert done["status"] == "done"
    assert "and to: and /" in done["result"]
    assert done["messages"] == [{**message, "heard": True}]


def test_a_message_that_came_at_the_very_end_is_answered_too(client, stub_behaviour):
    """The result the CLI has already written by then is not the last one."""
    stub_behaviour("STUB_SLEEP", "1")
    stub_behaviour("STUB_DEAF", "1")
    job_id = start(client)

    assert say(client, job_id, "one more thing").status == 200

    done = reach(client, job_id, "done", "failed")
    assert (done["status"], done["result"]) == ("done", "stub reply to: one more thing")
    assert done["messages"][0]["heard"] is True


def test_messages_to_a_job_that_waits_are_given_to_it_when_it_starts(client, stub_behaviour):
    stub_behaviour("STUB_SLEEP", "1")
    first = start(client)
    waiting = client.send_json("POST", "/jobs", {"prompt": "second", "start": True}).json["id"]
    held = client.send_json("POST", "/jobs", {"prompt": "third"}).json["id"]

    assert say(client, waiting, "queued word").json["status"] == "queued"
    assert say(client, held, "early word").json["status"] == "created"
    client.send_json("POST", f"/jobs/{held}/start")

    assert "queued word" in reach(client, waiting, "done", "failed")["result"]
    assert "early word" in reach(client, held, "done", "failed")["result"]
    reach(client, first, "done")


def test_a_job_that_has_ended_says_so(client):
    job_id = client.send_json("POST", "/jobs", {"prompt": "x", "start": True}).json["id"]
    reach(client, job_id, "done")

    answer = say(client, job_id)

    assert (answer.status, answer.json["code"]) == (409, "not_running")


def test_a_job_that_is_just_ending_or_being_stopped_says_so(addon, client, stub_behaviour):
    stub_behaviour("STUB_SLEEP", "20")
    job_id = start(client)
    turn = addon.turn_of(job_id)

    turn.open = False
    assert say(client, job_id).json["code"] == "not_running"
    turn.open = True
    addon.CANCELLED.add(job_id)
    assert say(client, job_id).json["code"] == "not_running"
    addon.CANCELLED.discard(job_id)
    assert client.get(f"/jobs/{job_id}").json["messages"] == []

    assert say(client, job_id).status == 200
    stopped = client.send_json("POST", f"/jobs/{job_id}/cancel").json
    assert (stopped["cancelled"], stopped["messages"][0]["heard"]) == (True, False)


def test_a_lean_job_with_tools_takes_a_message_and_the_file_it_speaks_of(client, stub_behaviour):
    stub_behaviour("STUB_SLEEP", "2")
    stub_behaviour("STUB_TOOLS", "1")
    asked = {
        "prompt": "draw {job_dir}/in/a.html",
        "lean": True,
        "tools": ["Read", "Write", "Edit", "Glob", "Grep"],
        "permission_mode": "acceptEdits",
        "system_prompt": "You draw dashboards.",
        "source": "dashboard",
    }
    job_id = client.send_json("POST", "/jobs", asked).json["id"]
    files = f"/jobs/{job_id}/files"
    assert client.request("PUT", f"{files}/a.html", body=b"<p>").status == 201
    client.send_json("POST", f"/jobs/{job_id}/start")
    wait_until(lambda: client.get(f"/jobs/{job_id}").json.get("activity"))

    assert client.request("PUT", f"{files}/b.png", body=b"png").status == 201
    assert say(client, job_id, "like b.png").status == 200

    done = reach(client, job_id, "done", "failed")
    assert (done["status"], done["messages"][0]["heard"]) == ("done", True)
    assert done["result"].endswith("and to: like b.png")


@pytest.mark.parametrize("fields", [{"agent": "antigravity"}, {"lean": True}])
def test_what_cannot_be_told_more_says_so(client, stub_behaviour, fields):
    stub_behaviour("STUB_SLEEP", "1")
    job_id = start(client, **fields)

    answer = say(client, job_id)

    assert (answer.status, answer.json["code"]) == (409, "not_supported")
    assert reach(client, job_id, "done", "failed")["status"] == "done"


@pytest.mark.parametrize(
    ("body", "status"),
    [({}, 400), ({"text": " "}, 400), ({"text": 5}, 400), ({"text": "x" * 100_001}, 413)],
)
def test_a_message_has_to_be_text_of_a_sane_length(client, body, status):
    job_id = client.send_json("POST", "/jobs", {"prompt": "x"}).json["id"]

    assert client.send_json("POST", f"/jobs/{job_id}/messages", body).status == status


def test_a_message_reaches_a_paused_job_once_it_goes_on(client, stub_behaviour):
    stub_behaviour("STUB_SLEEP", "2")
    job_id = start(client)
    client.send_json("POST", f"/jobs/{job_id}/pause")

    assert say(client, job_id, "while asleep").status == 200
    client.send_json("POST", f"/jobs/{job_id}/resume")

    assert "while asleep" in reach(client, job_id, "done", "failed")["result"]


def test_a_cli_that_ends_without_reading_a_message_is_not_a_success(
    addon, client, tmp_path, monkeypatch
):
    result = {"type": "result", "subtype": "success", "result": "half", "session_id": "s"}
    cli = tmp_path / "claude"
    cli.write_text(f"#!/bin/sh\nread -r a\nread -r b\necho '{json.dumps(result)}'\n")
    cli.chmod(0o755)
    monkeypatch.setattr(addon.agent_claude, "installed_version", lambda force=False: "9.9.9")
    monkeypatch.setattr(addon.agent_claude, "BINARY", str(cli))
    job_id = start(client)

    assert say(client, job_id).status == 200

    done = reach(client, job_id, "done", "failed")
    assert (done["status"], done["result"]) == ("failed", "half")
    assert "before it had read every message" in done["error"]


def test_the_consoles_message_joins_the_answer_under_way(fresh_conversation, stub_behaviour):
    client = fresh_conversation
    stub_behaviour("STUB_SLEEP", "2")
    running = client.send_json("POST", "/chat", {"prompt": "first"}).json
    reach(client, running["id"], "running")

    joined = client.send_json("POST", "/chat", {"prompt": "second"})

    assert (joined.status, joined.json["id"]) == (201, running["id"])
    chat = client.get("/chat").json
    assert [each["text"] for each in chat["pending"][0]["messages"]] == ["second"]
    reach(client, running["id"], "done")
    said = [turn["text"] for turn in client.get("/chat").json["turns"] if turn["role"] == "user"]
    assert said == ["first", "second"]


def test_the_consoles_message_has_a_turn_of_its_own_when_it_cannot_join(
    addon, fresh_conversation, stub_behaviour
):
    client = fresh_conversation
    stub_behaviour("STUB_SLEEP", "20")
    running = client.send_json("POST", "/chat", {"prompt": "first"}).json["id"]
    reach(client, running, "running")
    others = []
    for more in ({"source": "bot"}, {"effort": "low"}):
        others.append(client.send_json("POST", "/chat", {"prompt": "x", **more}).json["id"])
        client.send_json("POST", f"/jobs/{others[-1]}/cancel")
    addon.turn_of(running).open = False
    others.append(client.send_json("POST", "/chat", {"prompt": "x"}).json["id"])

    assert running not in others
    for job_id in (others[-1], running):
        client.send_json("POST", f"/jobs/{job_id}/cancel")


def test_only_what_was_said_after_the_last_message_is_partial(addon, tmp_path):
    def words(text):
        content = [{"type": "text", "text": text}]
        return {"type": "assistant", "message": {"content": content}}

    records = [words("one"), {"type": "user", "isReplay": True, "uuid": "u"}, words("two")]
    log = tmp_path / "stream.jsonl"
    log.write_text("".join(json.dumps(record) + "\n" for record in records))

    assert addon.agent_claude.stream_tail(tmp_path) == "two"
    assert addon.agent_claude.stream_text(tmp_path) == "one\ntwo"
    assert addon.agent_claude.message_sign(b'{"type": "result"') is None


def test_antigravity_has_no_sign_of_a_message_read(addon, tmp_path):
    step = {"type": "step_update", "step_type": "agent_response", "text_delta": "hi"}
    (tmp_path / "stream.jsonl").write_text(json.dumps(step) + "\n")

    assert addon.agent_antigravity.message_sign(b'{"type": "result"}') is None
    assert addon.agent_antigravity.stream_tail(tmp_path) == addon.agent_antigravity.stream_text(
        tmp_path
    )
