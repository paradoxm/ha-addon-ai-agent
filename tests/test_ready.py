"""Processes started ahead: faster, and never a way from one caller to another."""

import os
import time

import pytest
import ready
from conftest import wait_until

ASK = {
    "agent": "antigravity",
    "chat": True,
    "source": "tv",
    "lean": True,
    "system_prompt": "Be brief.",
    "start": True,
}


@pytest.fixture(autouse=True)
def nothing_waiting(addon):
    def reset():
        ready.discard(lambda _each: True)
        gone, ready.DISCARDED[:] = list(ready.DISCARDED), []
        for each in gone:
            ready.end(each)
        ready.LATEST.clear()
        ready.WAYS_PATH.unlink(missing_ok=True)

    agy = addon.agent_antigravity
    agy.SIGNED_IN.update(value=False, checked_at=float("-inf"))
    reset()
    yield
    reset()


def keep(may_start=lambda _agent: True):
    ready.keep(may_start)


def run(client, **more) -> dict:
    answer = client.send_json("POST", "/jobs", {"prompt": "hi", **ASK, **more})
    assert answer.status == 201, answer
    return wait_until(
        lambda: (
            (job := client.get(f"/jobs/{answer.json['id']}").json)["status"] in {"done", "failed"}
            and job
        )
    )


def empty_conversations(addon) -> int:
    brain = addon.agent_antigravity.BRAIN
    return sum(1 for each in brain.iterdir() if not (each / ".system_generated").exists())


def test_a_way_of_asking_that_comes_back_finds_a_process_waiting(client):
    first = run(client)
    ready.LATEST.clear()
    keep()
    assert first["started_ahead"] is False and not ready.WAITING, "once is not a habit"

    run(client)
    ready.LATEST.clear()
    keep()
    waiting = [each.process.pid for each in ready.WAITING]
    third = run(client, prompt="third")

    assert len(waiting) == 1
    assert third["started_ahead"] is True and third["result"] == "agy heard: third"
    assert third["session_id"] not in {first["session_id"], None}
    assert not ready.WAITING, "it serves one turn"
    assert not list(ready.folder_of("antigravity").iterdir())


def test_a_process_is_only_for_its_own_way_of_asking(client):
    run(client)
    run(client)
    keep()

    other = run(client, system_prompt="Be long.")
    assert other["started_ahead"] is False
    assert run(client, source="phone")["started_ahead"] is True, "who asks does not matter"


def test_the_next_question_of_a_conversation_finds_it_loaded(addon, client):
    first = run(client)
    keep()
    assert [each.resume for each in ready.WAITING] == [first["session_id"]]

    stranger = run(client, prompt="somebody else")
    second = run(client, prompt="and then?", resume=first["session_id"])

    assert stranger["started_ahead"] is False
    assert stranger["session_id"] != first["session_id"]
    assert second["started_ahead"] is True and second["session_id"] == first["session_id"]


def test_a_conversation_carried_on_elsewhere_is_loaded_again(addon, client):
    first = run(client)
    keep()
    path = addon.agent_antigravity.transcript_path(first["session_id"])
    os.utime(path, (time.time() + 5, time.time() + 5))

    assert run(client, resume=first["session_id"])["started_ahead"] is False


def test_a_turn_of_a_conversation_ends_whoever_else_has_it_loaded(client):
    first = run(client)
    keep()

    run(client, resume=first["session_id"], system_prompt="Be long.")

    assert not ready.WAITING


def test_a_process_nobody_used_leaves_no_conversation_behind(addon, client):
    run(client)
    run(client)
    ready.LATEST.clear()
    before = empty_conversations(addon)
    keep()
    waiting = ready.WAITING[0]
    wait_until(lambda: empty_conversations(addon) == before + 1)

    ready.clear("claude")
    assert [waiting] == ready.WAITING
    ready.clear("antigravity")
    keep()

    assert waiting.process.poll() is not None and not waiting.folder.exists()
    assert len(ready.WAITING) == 1 and ready.WAITING[0] is not waiting
    wait_until(lambda: empty_conversations(addon) == before + 1)


def test_changed_settings_end_what_was_loaded_with_the_old_ones(client):
    run(client)
    keep()
    assert ready.WAITING

    client.request("PUT", "/files/memory?agent=antigravity", body=b"new rules")

    assert not ready.WAITING


def test_an_old_or_dead_process_is_not_used(client, monkeypatch):
    run(client)
    keep()
    waiting = ready.WAITING[0]
    assert waiting.usable()
    monkeypatch.setattr(ready, "MAX_AGE_SEC", 0)
    assert not waiting.usable()
    monkeypatch.undo()
    waiting.process.kill()
    waiting.process.wait()
    assert not waiting.usable()


def test_one_that_will_not_end_is_killed(client, monkeypatch):
    run(client)
    keep()
    waiting = ready.WAITING.pop()
    real, calls = waiting.process.wait, []

    def stubborn(timeout=None):
        calls.append(timeout)
        if timeout:
            raise ready.subprocess.TimeoutExpired("agy", timeout)
        return real()

    monkeypatch.setattr(waiting.process, "wait", stubborn)
    ready.end(waiting)

    assert calls == [5, None] and waiting.process.poll() is not None


def test_what_is_still_right_is_kept_and_no_request_waits_for_a_check(addon, client):
    run(client)
    keep()
    waiting = list(ready.WAITING)
    agy = addon.agent_antigravity
    agy.SIGNED_IN["checked_at"] = agy.INSTALLED_CACHE["checked_at"] = time.monotonic() - 100
    keep()

    assert waiting == ready.WAITING
    for cache in (agy.SIGNED_IN, agy.INSTALLED_CACHE):
        assert time.monotonic() - cache["checked_at"] < 60


def test_nothing_starts_while_the_program_is_replaced(client):
    run(client)
    keep(lambda _agent: False)

    assert not ready.WAITING


def test_it_can_be_switched_off_and_is_not_for_everything(client, monkeypatch):
    run(client, agent="claude", model="haiku")
    run(client, chat=False)
    assert ready.ways() == []

    monkeypatch.setattr(ready, "LIMIT", 0)
    run(client)
    assert ready.ways() == []


def test_the_loop_clears_up_after_an_earlier_run_and_survives_a_failure(
    addon, client, monkeypatch, capsys
):
    left = ready.folder_of("antigravity") / "left"
    left.mkdir(parents=True)
    monkeypatch.setattr(ready, "keep", lambda _may: 1 / 0)

    class Enough(Exception):
        pass

    passes = []

    def stop(timeout):
        passes.append(timeout)
        if len(passes) == 2:
            raise Enough

    monkeypatch.setattr(ready.CHANGED, "wait", stop)
    with pytest.raises(Enough):
        ready.loop(lambda _agent: True)

    assert not left.exists()
    assert "nothing started ahead: ZeroDivisionError" in capsys.readouterr().out


def test_an_agent_with_broken_settings_does_not_stop_the_rest(addon, client):
    run(client)
    path = addon.agent_antigravity.SETTINGS_PATH
    before = path.read_text() if path.exists() else None
    path.write_text("{,}")
    try:
        keep()
    finally:
        path.unlink() if before is None else path.write_text(before)

    assert not ready.WAITING


def test_a_job_with_files_of_its_own_is_not_given_a_process_of_the_chat(client):
    for _ in range(2):
        run(client, lean=False, system_prompt=None)
    ready.LATEST.clear()
    keep()
    assert ready.WAITING

    assert run(client, lean=False, system_prompt=None, chat=False)["started_ahead"] is False


def test_a_program_that_ends_at_once_is_not_started_over_and_over(client, monkeypatch):
    run(client)
    run(client)
    keep()
    for each in ready.WAITING:
        os.killpg(each.process.pid, 9)
        each.process.wait()
    ready.CHANGED.clear()

    keep()

    assert not ready.CHANGED.is_set(), "or the loop goes round without a pause"


def test_a_deleted_conversation_is_not_kept_loaded(client):
    session = run(client)["session_id"]
    keep()
    assert any(each.resume == session for each in ready.WAITING)

    assert client.send_json("DELETE", f"/chat/sessions/{session}").status == 200

    assert not ready.LATEST and not any(each.resume == session for each in ready.WAITING)
