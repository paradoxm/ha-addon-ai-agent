"""Which agents are on: the first start, the choice, and what a switched-off one refuses."""

import json

import agents
import pytest
from conftest import tar_skill, wait_until

ALL = list(agents.AGENTS)


@pytest.fixture(autouse=True)
def everyone_on(addon):
    yield
    addon.write_json(addon.AGENTS_PATH, {"enabled": ALL, "chosen": True})
    for event in addon.SWITCHED_ON.values():
        event.clear()


@pytest.fixture
def only(addon):
    def switch(*names, chosen=True):
        addon.write_json(addon.AGENTS_PATH, {"enabled": list(names), "chosen": chosen})

    return switch


def choose(client, *names):
    return client.send_json("PUT", "/agents", {"enabled": list(names)})


# --------------------------------------------------------------------------- #
# the first start
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("homes", "enabled", "chosen"),
    [
        # Nothing there: a new add-on has one agent, and the console asks about the others.
        ([], ["claude"], False),
        # Installed before there was a choice: nothing it has goes away, and nothing is asked.
        (["claude", "antigravity"], ["claude", "antigravity"], True),
    ],
)
def test_a_new_add_on_has_one_agent_and_an_older_one_keeps_its_own(
    addon, monkeypatch, tmp_path, homes, enabled, chosen
):
    addon.AGENTS_PATH.unlink()
    for name, agent in addon.AGENTS.items():
        home = tmp_path / name
        monkeypatch.setattr(agent.ACCOUNT, "home", home)
        if name in homes:
            home.mkdir()

    addon.first_agents()

    assert json.loads(addon.AGENTS_PATH.read_text()) == {"enabled": enabled, "chosen": chosen}


def test_a_choice_outlives_a_restart(addon, only):
    only("codex")

    addon.first_agents()

    assert addon.enabled_agents() == ["codex"]


def test_the_console_is_told_that_nobody_has_chosen_yet(client, only):
    only("claude", chosen=False)
    assert client.get("/health").json["agents_chosen"] is False
    assert client.get("/agents").json["chosen"] is False

    assert choose(client, "claude").json["chosen"] is True
    assert client.get("/health").json["agents_chosen"] is True


# --------------------------------------------------------------------------- #
# choosing
# --------------------------------------------------------------------------- #


def test_every_agent_is_offered_with_what_it_takes_to_use_it(client, only):
    only("claude", "codex")

    listed = {each["id"]: each for each in client.get("/agents").json["agents"]}

    assert list(listed) == ALL
    assert all(each["name"] and each["about"] for each in listed.values())
    assert (listed["codex"]["enabled"], listed["codex"]["version"]) == (True, "1.0.0")
    assert listed["codex"]["logged_in"] is True and listed["codex"]["error"] is None
    # Nothing is run to find out about one that is off.
    assert (listed["qwen"]["enabled"], listed["qwen"]["version"]) == (False, None)


def test_an_agent_switched_on_is_downloaded_at_once_and_its_loop_is_woken(
    addon, client, only, monkeypatch
):
    only("claude")
    kimi, started = addon.agent_kimi, []
    monkeypatch.setattr(kimi, "installed_version", lambda force=False: None)
    monkeypatch.setattr(
        addon, "start_update", lambda name, target: started.append((name, target)) or {}
    )

    answer = choose(client, "claude", "kimi")

    assert answer.status == 200 and started == [("kimi", "latest")]
    assert addon.SWITCHED_ON["kimi"].is_set() and not addon.SWITCHED_ON["claude"].is_set()
    assert [each["id"] for each in client.get("/health").json["agents"]] == ["claude", "kimi"]


def test_a_download_that_failed_is_told_beside_the_agent(addon, client, only, monkeypatch):
    only("claude", "kimi")
    monkeypatch.setattr(addon.agent_kimi, "installed_version", lambda force=False: None)
    addon.write_json(
        addon.update_state_path("kimi"), {"status": "failed", "error": "no space left"}
    )

    kimi = next(each for each in client.get("/agents").json["agents"] if each["id"] == "kimi")

    assert (kimi["version"], kimi["error"], kimi["updating"]) == (None, "no space left", False)
    addon.update_state_path("kimi").unlink()


def test_an_agent_switched_on_gets_the_skills_all_others_have(client, only):
    only("claude", "codex")
    for name, query in (("common", ""), ("claudes", "?agent=claude")):
        body = tar_skill(name=name)
        assert client.request("POST", f"/skills{query}", body=body).status == 201
    # As if it had been installed before Qwen Code could have a copy.
    assert agents.AGENTS["qwen"].ACCOUNT.home.is_dir()
    qwen = agents.AGENTS["qwen"].SKILLS_DIR
    (qwen / "common" / "SKILL.md").unlink()
    (qwen / "common").rmdir()

    choose(client, "claude", "codex", "qwen")

    assert (qwen / "common" / "SKILL.md").is_file() and not (qwen / "claudes").exists()
    for name in ("common", "claudes"):
        assert client.request("DELETE", f"/skills/{name}").status == 200


def test_a_skill_that_cannot_be_copied_does_not_undo_the_choice(client, only, addon, capsys):
    only("claude")
    broken = addon.agent_claude.SKILLS_DIR / "no-description"
    broken.mkdir(parents=True)

    assert choose(client, "claude", "qwen").status == 200

    assert "qwen" in addon.enabled_agents()
    assert "no-description was not copied to qwen" in capsys.readouterr().out
    broken.rmdir()


@pytest.mark.parametrize("wanted", [[], None, "claude", ["claude", "hal"]])
def test_a_choice_that_makes_no_sense_changes_nothing(addon, client, wanted):
    assert client.send_json("PUT", "/agents", {"enabled": wanted}).status == 400
    assert addon.enabled_agents() == ALL


# --------------------------------------------------------------------------- #
# switched off
# --------------------------------------------------------------------------- #


def test_an_agent_at_work_is_not_switched_off(client, stub_behaviour):
    stub_behaviour("STUB_SLEEP", "20")
    asked = {"agent": "codex", "prompt": "hi", "start": True}
    job = client.send_json("POST", "/jobs", asked).json["id"]

    answer = choose(client, "claude")

    assert answer.status == 409 and "Codex is working" in answer.json["error"]
    client.send_json("POST", f"/jobs/{job}/cancel")
    wait_until(lambda: choose(client, "claude").status == 200)


def test_a_switched_off_agent_keeps_its_conversations_and_refuses_everything(client):
    asked = {"agent": "codex", "prompt": "hi", "start": True, "chat": True, "source": "tv"}
    first = client.send_json("POST", "/jobs", asked).json["id"]
    done = wait_until(
        lambda: (job := client.get(f"/jobs/{first}").json)["status"] == "done" and job
    )
    waiting = client.send_json("POST", "/jobs", {"agent": "codex", "prompt": "later"}).json["id"]
    client.send_json("POST", "/chat/agent", {"agent": "codex"})
    assert choose(client, "claude", "qwen").status == 200

    carried_on = {"prompt": "hi", "chat": True, "source": "tv", "resume": done["session_id"]}
    for answer in (
        client.send_json("POST", "/jobs", {"agent": "codex", "prompt": "hi"}),
        client.send_json("POST", "/jobs", carried_on),
        client.send_json("POST", f"/jobs/{waiting}/start"),
        client.send_json("POST", "/chat/agent", {"agent": "codex"}),
        client.get("/settings?agent=codex"),
    ):
        assert (answer.status, answer.json["code"]) == (409, "agent_off")
        assert "Codex is switched off" in answer.json["error"]
    # The console was on it, and is on one that works now.
    assert client.get("/chat").json["agent"] == "claude"

    choose(client, *ALL)
    assert agents.AGENTS["codex"].has_session(done["session_id"])


def test_a_request_that_names_nobody_goes_to_one_that_is_on(addon, client, only, monkeypatch):
    monkeypatch.setattr(addon, "DEFAULT_AGENT", "antigravity")
    assert client.get("/health").json["default_agent"] == "antigravity"

    only("codex", "qwen")

    assert client.get("/health").json["default_agent"] == "codex"
    assert client.send_json("POST", "/jobs", {"prompt": "hi"}).json["agent"] == "codex"
