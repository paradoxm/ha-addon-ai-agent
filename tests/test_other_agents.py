"""Codex, Qwen Code, Kimi Code and DeepSeek: what is particular to each of them.

What all agents have in common is asked in test_contract.py.
"""

import hashlib
import io
import json
import shutil
import subprocess
import tarfile
import tomllib
from pathlib import Path

import agents
import common
import pytest
from conftest import ADDON_DIR, wait_until

CODEX, QWEN, DEEPSEEK = (agents.AGENTS[name]._module for name in ("codex", "qwen", "deepseek"))
SESSION = "11111111-2222-4333-8444-555555555555"


def ask(client, agent, **more) -> dict:
    asked = {"agent": agent, "prompt": "hi", "start": True, "source": "tv", **more}
    job = client.send_json("POST", "/jobs", asked).json
    return wait_until(
        lambda: (
            (state := client.get(f"/jobs/{job['id']}").json)["status"] in {"done", "failed"}
            and state
        )
    )


def refused(client, agent, **more):
    return client.send_json("POST", "/jobs", {"agent": agent, "prompt": "hi", **more})


@pytest.fixture
def turn_of():
    """The command line and the stdin of a turn asked for in some way."""

    def made(agent, resume=None, **job):
        return agents.AGENTS[agent].turn({"id": "job", "prompt": "hi", **job}, common.DATA, resume)

    yield made
    for path in common.DATA.glob("tmp-*/*-job.*"):
        path.unlink()


@pytest.fixture
def file_kept():
    """Lets a test write one of an agent's files, and puts back what was there."""
    before = {}

    def write(path, text: str | None):
        before.setdefault(path, path.read_text() if path.exists() else None)
        if text is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(text)

    yield write
    for path, text in before.items():
        if text is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(text)


# --------------------------------------------------------------------------- #
# what every one of them has to get right
# --------------------------------------------------------------------------- #

OTHERS = ("codex", "qwen", "kimi", "deepseek")


@pytest.mark.parametrize("agent", OTHERS)
def test_a_failed_turn_says_why(client, stub_behaviour, agent):
    stub_behaviour("STUB_CLI_FAIL", "1")

    done = ask(client, agent, chat=True)

    assert done["status"] == "failed" and "the model is overloaded" in done["error"]


@pytest.mark.parametrize("agent", OTHERS)
def test_the_answer_is_the_last_thing_said_and_the_window_is_known(client, agent):
    done = ask(client, agent)

    assert done["result"] == f"{agent} heard: hi"
    assert done["context"] == {"used": 1200, "window": 10000, "left_percent": 88.0}


@pytest.mark.parametrize("agent", OTHERS)
def test_a_conversation_holds_what_was_said_and_nothing_else(client, agent):
    """No thoughts, no reminders the CLI adds, and no command that is not a message."""
    session = ask(client, agent, chat=True)["session_id"]
    if "compact" in agents.AGENTS[agent].COMMANDS:
        ask(client, agent, chat=True, resume=session, prompt="/compact")

    turns, notices = agents.AGENTS[agent].read_conversation(session)

    said = [(turn["role"], turn["text"]) for turn in turns if turn["text"] != "Looking."]
    assert said[:2] == [("user", "hi"), ("assistant", f"{agent} heard: hi")]
    assert not any("/comp" in text or "Hm." in text or "reminder" in text for _, text in said)
    assert turns[0]["at"].startswith("2026-01-01T00:00:00") and notices == []
    # Listed under its first words until somebody names it.
    assert agents.AGENTS[agent].session_title(session) == "hi"


@pytest.mark.parametrize("agent", OTHERS)
def test_a_conversation_nobody_has_reads_as_empty(agent):
    cli = agents.AGENTS[agent]

    for session in ("..", SESSION):
        assert cli.read_conversation(session) == ([], [])
        assert cli.context_of({"session_id": session}) is None
        assert not cli.has_session(session)


@pytest.mark.parametrize("agent", OTHERS)
def test_an_empty_stream_is_no_outcome(agent, tmp_path):
    """A CLI that died before it said anything: what it left in its log is the reason then."""
    cli = agents.AGENTS[agent]

    assert cli.stream_result(tmp_path) is None
    assert cli.stream_session(tmp_path) is None


@pytest.mark.parametrize(
    ("agent", "path", "text"),
    [
        ("codex", "CONFIG_PATH", ""),
        ("qwen", "SETTINGS_PATH", '{"security": "odd"}'),
        ("kimi", "CONFIG_PATH", "not = [toml"),
        ("deepseek", "KEY_PATH", None),
    ],
)
def test_nobody_signed_in_is_said_at_once(client, file_kept, agent, path, text):
    if agent == "codex":
        file_kept(agents.AGENTS[agent].AUTH_PATH, None)
    file_kept(getattr(agents.AGENTS[agent], path), text)

    answer = refused(client, agent)

    assert (answer.status, answer.json["code"]) == (503, "not_signed_in")
    assert agents.AGENTS[agent].HINTS["sign_in"] in answer.json["error"]
    assert client.get(f"/health?agent={agent}").json["logged_in"] is False


@pytest.mark.parametrize("agent", ["kimi", "deepseek"])
def test_a_model_an_agent_does_not_have_is_refused(client, agent):
    answer = refused(client, agent, model="gpt-stub")

    assert answer.status == 400 and "has no model 'gpt-stub'" in answer.json["error"]


@pytest.mark.parametrize("agent", OTHERS)
def test_a_new_agent_is_told_what_is_not_its_own(agent, file_kept):
    cli = agents.AGENTS[agent]
    memory = cli.EDITABLE_FILES["memory"]["path"]
    file_kept(memory, None)

    cli.prepare()

    told = memory.read_text()
    assert "/home-claude" in told and "options.json" in told and f"/home-{agent}" not in told
    memory.write_text("mine")
    cli.prepare()
    assert memory.read_text() == "mine"


@pytest.mark.parametrize("agent", ["codex", "kimi"])
def test_a_configuration_that_is_not_toml_is_not_saved(client, file_kept, agent):
    path = agents.AGENTS[agent].EDITABLE_FILES["config"]["path"]
    file_kept(path, "a = 1\n")

    wrong = client.request("PUT", f"/files/config?agent={agent}", body=b"a = [")
    right = client.request("PUT", f"/files/config?agent={agent}", body=b"a = 2\n")

    assert wrong.status == 400 and "not valid TOML" in wrong.json["error"]
    assert right.status == 200 and path.read_text() == "a = 2\n"


SERVER = {"command": "npx", "args": ["thing"]}


@pytest.mark.parametrize(
    ("agent", "path", "text"),
    [
        (
            "codex",
            "CONFIG_PATH",
            'model = "x"\n[mcp_servers.lamp] # mine\ncommand = "npx"\nargs = ["thing"]\n'
            '[mcp_servers.lamp.env]\nenabled = "yes"\n[tui]\nnotify = true\n',
        ),
        ("qwen", "SETTINGS_PATH", json.dumps({"mcpServers": {"lamp": SERVER}, "ui": {"a": 1}})),
        ("kimi", "MCP_CONFIG_PATH", json.dumps({"mcpServers": {"lamp": SERVER}, "x": 1})),
        ("deepseek", "MCP_CONFIG_PATH", json.dumps({"mcpServers": {"lamp": SERVER}, "x": 1})),
    ],
)
def test_an_mcp_server_is_switched_off_and_on_and_nothing_else_is_touched(
    client, file_kept, agent, path, text
):
    file = getattr(agents.AGENTS[agent], path)
    file_kept(file, text)
    listing = f"/mcp?agent={agent}"

    def switch(name, on):
        return client.send_json("POST", f"/mcp/{name}?agent={agent}", {"enabled": on})

    def parsed():
        return tomllib.loads(file.read_text()) if agent == "codex" else json.loads(file.read_text())

    first = client.get(listing).json["servers"]
    assert first == [
        {
            "name": "lamp",
            "scope": "user",
            "transport": "stdio",
            "summary": "npx thing",
            "enabled": True,
        }
    ]
    assert switch("lamp", True).json["changed"] is False
    assert switch("lamp", False).json["changed"] is True
    assert client.get(listing).json["servers"][0]["enabled"] is False
    assert switch("lamp", True).json["changed"] is True
    assert client.get(listing).json["servers"] == first
    assert switch("nobody", True).status == 404
    # Everything the user wrote is still there.
    before = tomllib.loads(text) if agent == "codex" else json.loads(text)
    after = parsed()
    servers = after.get("mcp_servers") or after["mcpServers"]
    servers["lamp"].pop("enabled", None)
    after.pop("mcp", None)
    assert after == before


# --------------------------------------------------------------------------- #
# downloading
# --------------------------------------------------------------------------- #


def archive_with(member: str, kind=tarfile.REGTYPE) -> bytes:
    program = b"#!/bin/sh\necho 1.7.0\n"
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        entry = tarfile.TarInfo(member)
        entry.type, entry.size = kind, len(program) if kind == tarfile.REGTYPE else 0
        tar.addfile(entry, io.BytesIO(program))
    return buffer.getvalue()


RELEASES = {
    "codex": ("x86_64", "rust-v1.7.0", "codex-x86_64-unknown-linux-musl"),
    "kimi": ("aarch64", "@moonshot-ai/kimi-code@1.7.0", "kimi"),
}


@pytest.fixture
def github(monkeypatch, tmp_path):
    """GitHub, with one release of an agent; `offer` changes what is wrong with it."""

    def serve(agent, **offer):
        machine, tag, member = RELEASES[agent]
        file = {
            "codex": f"{member}.tar.gz",
            "kimi": "kimi-code-linux-arm64.tar.gz",
        }[agent]
        archive = archive_with(member, offer.get("kind", tarfile.REGTYPE))
        digest = offer.get("digest") or hashlib.sha256(archive).hexdigest()
        asset = {"digest": f"sha256:{digest}", "browser_download_url": "https://x/a"}
        assets = [asset | {"name": file}]
        archives = {"https://x/a": archive}
        if agent == "codex":
            helper = member.replace("codex-", "codex-code-mode-host-", 1)
            archives["https://x/b"] = archive_with(helper)
            digest = hashlib.sha256(archives["https://x/b"]).hexdigest()
            asset = {"digest": f"sha256:{digest}", "browser_download_url": "https://x/b"}
            assets.append(asset | {"name": f"{helper}.tar.gz"})
        release = {"tag_name": offer.get("tag", tag), "assets": assets}
        # Kimi's repository publishes other things in the same list.
        other = {"tag_name": "@moonshot-ai/desktop@9.9.9", "assets": []}
        answer = release if agent == "codex" else [other, release]

        def urlopen(url, timeout):
            return io.BytesIO(archives.get(url) or json.dumps(answer).encode())

        cli = agents.AGENTS[agent]
        monkeypatch.setattr(cli._module.platform, "machine", lambda: machine)
        monkeypatch.setattr(common.urllib.request, "urlopen", urlopen)
        monkeypatch.setattr(cli.ACCOUNT, "local_bin", tmp_path)
        return cli

    return serve


@pytest.mark.parametrize("agent", list(RELEASES))
def test_a_build_is_downloaded_checked_and_swapped_in(github, tmp_path, agent):
    cli = github(agent)

    done = cli.install("latest")

    assert (done.returncode, done.stdout) == (0, "installed 1.7.0")
    # Without its helper, Codex answers but can run no command.
    helpers = {"codex-code-mode-host"} if agent == "codex" else set()
    assert {path.name for path in tmp_path.iterdir()} == {cli.BINARY} | helpers
    assert (tmp_path / cli.BINARY).stat().st_mode & 0o777 == 0o755
    assert cli.refresh_available() == "1.7.0"


@pytest.mark.parametrize("agent", list(RELEASES))
@pytest.mark.parametrize(
    ("offer", "error"),
    [({"digest": "0" * 64}, "sha256"), ({"kind": tarfile.DIRTYPE}, "no program")],
)
def test_a_build_that_is_not_right_replaces_nothing(github, tmp_path, agent, offer, error):
    cli = github(agent, **offer)
    (tmp_path / cli.BINARY).write_text("the old one")

    done = cli.install("latest")

    assert done.returncode == 1 and error in done.stderr
    assert (tmp_path / cli.BINARY).read_text() == "the old one"


def test_a_codex_without_its_helper_counts_as_missing_so_that_it_is_downloaded(github, tmp_path):
    cli = github("codex")
    (tmp_path / "codex").write_text("#!/bin/sh\necho codex-cli 1.6.0\n")
    (tmp_path / "codex").chmod(0o755)

    assert cli.installed_version(force=True) is None

    assert cli.install("latest").returncode == 0
    assert (tmp_path / "codex-code-mode-host").stat().st_mode & 0o777 == 0o755


def test_a_list_without_the_cli_leaves_the_known_version_alone(github):
    cli = github("kimi", tag="@moonshot-ai/kimi-code@2.0.0-canary.1")
    cli.AVAILABLE["version"] = "1.0.0"

    assert cli.refresh_available() == "1.0.0"
    with pytest.raises(ValueError, match="no release"):
        cli.install("latest")
    cli.AVAILABLE["version"] = None


def test_qwen_is_installed_by_its_own_installer(addon, monkeypatch):
    answers = {addon.agent_qwen.VERSION_URL: b"v1.7.0\n", addon.agent_qwen.INSTALLER_URL: b""}
    answers[addon.agent_qwen.INSTALLER_URL] = b'echo "$1 $2 into $HOME"'
    monkeypatch.setattr(
        common.urllib.request, "urlopen", lambda url, timeout: io.BytesIO(answers[url])
    )
    cli = agents.AGENTS["qwen"]

    done = cli.install("latest")

    assert (done.returncode, done.stdout) == (0, f"--version 1.7.0 into {cli.HOME}\n")
    answers[addon.agent_qwen.VERSION_URL] = b"<html>busy</html>"
    assert cli.refresh_available() == "1.7.0"
    cli.AVAILABLE["version"] = None


# --------------------------------------------------------------------------- #
# Codex
# --------------------------------------------------------------------------- #


def test_codex_is_asked_for_a_turn_as_the_caller_wanted_it(turn_of):
    argv, stdin = turn_of(
        "codex",
        resume=SESSION,
        model="gpt-stub",
        effort="high",
        permission_mode="read-only",
        lean=True,
        tools=["WebSearch"],
        system_prompt="Be brief SECRET.",
    )
    line = " ".join(argv)

    assert "--model gpt-stub --effort high" in line and "--sandbox read-only" in line
    assert "--disable shell_tool --web-search live" in line
    assert line.endswith(f"resume {SESSION} -") and stdin == "hi"
    # Every user of the machine can read a command line.
    assert "SECRET" not in line
    file = json.loads(next(each for each in argv if "instructions" in each).split("=", 1)[1])
    with open(file) as handle:
        assert handle.read() == "Be brief SECRET."
    agents.AGENTS["codex"].after_turn({"id": "job"}, common.DATA)
    assert not Path(file).exists()


def test_codex_keeps_its_shell_when_a_turn_names_a_tool_that_needs_it(turn_of):
    line = " ".join(turn_of("codex", tools=["Bash", "Read"])[0])

    assert "shell_tool" not in line and "--web-search disabled" in line


def test_codex_refuses_a_tool_and_a_model_it_does_not_have(client, addon, monkeypatch):
    assert "has no tool Teleport" in refused(client, "codex", tools=["Teleport"]).json["error"]

    monkeypatch.setattr(addon.agent_codex, "MODELS", [])
    assert refused(client, "codex", model="gpt-old").status == 201
    assert addon.agent_codex.refresh_models() is True
    assert "gpt-stub" in client.get("/health?agent=codex").json["models"]
    assert "gpt-secret" not in client.get("/health?agent=codex").json["models"]
    assert refused(client, "codex", model="gpt-old").status == 400


def test_a_command_codex_was_not_let_run_is_reported(client, stub_behaviour):
    stub_behaviour("STUB_CLI_DENY", "1")

    assert ask(client, "codex")["refused"] == ["shell"]


def test_what_codex_does_is_shown_while_it_does_it(tmp_path):
    items = [
        {"type": "command_execution", "command": "ls"},
        {"type": "file_change", "changes": [{"path": "/a/b.py"}, {"path": "/a/c.py"}]},
        {"type": "mcp_tool_call", "tool": "light_on", "server": "lamp"},
        {"type": "web_search", "query": "weather"},
        {"type": "reasoning", "text": "Hm."},
    ]
    lines = [
        json.dumps({"type": "item.started", "item": {"id": f"item_{at}", **item}})
        for at, item in enumerate(items)
    ]
    # Reported again when it ends, and still one step.
    (tmp_path / "stream.jsonl").write_text("\n".join([*lines, lines[0]]))

    assert agents.AGENTS["codex"].stream_activity(tmp_path) == [
        {"tool": "shell", "target": "ls"},
        {"tool": "edit", "target": "b.py, c.py"},
        {"tool": "light_on", "target": "lamp"},
        {"tool": "web_search", "target": "weather"},
    ]


def test_codex_tells_how_much_of_the_plan_is_gone():
    windows = agents.AGENTS["codex"].read_windows()

    assert windows["session"] == {"percent": 25.0, "resets_at": "2030-01-01T00:00:00+00:00"}
    assert windows["week"] == {"percent": 40.0, "resets_at": None}


def test_a_free_plan_of_codex_is_counted_by_the_month(monkeypatch):
    def limits(*windows):
        first, second = (
            each and {"usedPercent": each[0], "windowDurationMins": each[1], "resetsAt": None}
            for each in windows
        )
        answer = {"rateLimits": {"primary": first, "secondary": second}}
        monkeypatch.setattr(CODEX, "ask_server", lambda _method: answer)
        return CODEX.read_windows()

    month = {"percent": 16.0, "resets_at": None, "days": 30}
    assert limits((16, 43200), None) == {"session": None, "week": month}
    # Of two long ones, the one there is less left of.
    assert limits((5, 10080), (16, 43200))["week"] == month
    assert limits((16, 43200), (5, 10080))["week"] == month


@pytest.mark.parametrize(
    ("said", "reason"),
    [
        ("codex account authentication required to read rate limits", "does not report"),
        ("the network is down", "the network is down"),
    ],
)
def test_codex_without_a_plan_to_read_says_so(stub_behaviour, addon, said, reason):
    stub_behaviour("STUB_CODEX_ERROR", said)

    assert reason in addon.agent_codex.read_windows()["reason"]
    assert addon.agent_codex.refresh_models() is False


def test_codex_is_run_now_and_then_only_while_somebody_is_signed_in(addon, monkeypatch, file_kept):
    codex, looks = addon.agent_codex, []
    monkeypatch.setattr(codex, "refresh_models", lambda: looks.append(1) or len(looks) > 1)
    monkeypatch.setitem(codex.KEEP, "due", float("-inf"))

    codex.keep_the_sign_in_warm()
    retry = codex.KEEP["due"]
    codex.keep_the_sign_in_warm()
    assert len(looks) == 1
    codex.KEEP["due"] = float("-inf")
    codex.keep_the_sign_in_warm()
    assert codex.KEEP["due"] - retry > codex.KEEP_RETRY_SEC

    file_kept(codex.AUTH_PATH, None)
    codex.KEEP["due"] = float("-inf")
    codex.keep_the_sign_in_warm()
    assert len(looks) == 2 and codex.read_windows() == {"reason": "not signed in"}


def test_a_provider_of_ones_own_counts_as_signed_in(addon, file_kept):
    file_kept(addon.agent_codex.AUTH_PATH, None)
    file_kept(addon.agent_codex.CONFIG_PATH, 'model_provider = "mine"\n')

    assert addon.agent_codex.signed_in() is True


def test_an_mcp_server_codex_has_on_one_line_is_left_to_the_user(client, file_kept, addon):
    text = 'mcp_servers = { lamp = { command = "npx" } }\n'
    file_kept(addon.agent_codex.CONFIG_PATH, text)

    answer = client.send_json("POST", "/mcp/lamp?agent=codex", {"enabled": False})

    assert answer.status == 409 and "change it there" in answer.json["error"]
    assert addon.agent_codex.CONFIG_PATH.read_text() == text


def test_a_conversation_codex_will_not_delete_stays_listed(addon):
    codex = addon.agent_codex
    codex.CHATS.note(SESSION)

    with pytest.raises(addon.ApiError):
        codex.delete_session(SESSION)

    assert SESSION in codex.CHATS.known()
    # With nothing in it, it is not offered either.
    assert SESSION not in {each["id"] for each in codex.list_sessions()}
    codex.CHATS.forget(SESSION)


# --------------------------------------------------------------------------- #
# Qwen Code
# --------------------------------------------------------------------------- #


def test_qwen_is_asked_for_a_turn_as_the_caller_wanted_it(turn_of):
    lean, stdin = turn_of(
        "qwen",
        resume=SESSION,
        model="qwen-max",
        permission_mode="plan",
        lean=True,
        tools=["WebSearch"],
        system_prompt="Be brief.",
    )
    silent, _ = turn_of("qwen", tools=[])
    usual, _ = turn_of("qwen")

    assert {
        "--approval-mode=plan",
        "--allowed-tools=web_search",
        "--core-tools=web_search",
        "--safe-mode",
        "--model=qwen-max",
        "--system-prompt=Be brief.",
        f"--resume={SESSION}",
    } <= set(lean)
    assert stdin == "hi"
    # No tools has to be said, or it would have them all.
    assert "--core-tools=none" in silent and not any("--allowed" in each for each in silent)
    assert "--allowed-tools=run_shell_command" in usual
    assert not any(each.startswith("--core") or each == "--safe-mode" for each in usual)


def test_qwen_offers_the_models_its_settings_name(client, file_kept, addon):
    providers = {"openai": [{"id": "qwen-max"}, "odd", {}], "broken": 5}
    file_kept(addon.agent_qwen.SETTINGS_PATH, json.dumps({"modelProviders": providers}))

    assert client.get("/health?agent=qwen").json["models"] == ["default", "qwen-max"]


def test_deleting_a_qwen_conversation_leaves_none_of_its_files(client, addon):
    session = ask(client, "qwen", chat=True)["session_id"]
    folder = addon.agent_qwen.transcript_path(session).parent
    assert len(list(folder.glob(f"{session}*"))) == 2

    addon.agent_qwen.delete_session(session)

    assert not list(folder.glob(f"{session}*"))


# --------------------------------------------------------------------------- #
# Kimi Code
# --------------------------------------------------------------------------- #


def test_kimi_is_given_a_prompt_and_tools_when_a_conversation_begins(turn_of):
    argv, stdin = turn_of(
        "kimi", model="stub", lean=True, tools=["WebFetch"], system_prompt="Be brief SECRET."
    )
    file = argv[argv.index("--agent-file") + 1]
    with open(file) as handle:
        described = handle.read()

    assert argv[argv.index("-m") + 1] == "stub" and stdin == "hi"
    assert 'tools: ["FetchURL"]' in described and described.endswith("\nBe brief SECRET.\n")
    assert "SECRET" not in " ".join(argv)

    # With a prompt alone it keeps its tools, and a turn that carries on takes neither.
    turn_of("kimi", system_prompt="Be brief.")
    with open(file) as handle:
        assert "tools:" not in handle.read()
    carried_on, _ = turn_of("kimi", resume=SESSION, system_prompt="Be brief.")
    assert carried_on[-2:] == ["-S", f"session_{SESSION}"]


def test_what_kimi_does_is_shown_while_it_does_it(tmp_path):
    calls = [
        {"function": {"name": "Read", "arguments": '{"path": "/a/b.py"}'}},
        {"function": {"name": "Bash", "arguments": "{half"}},
    ]
    record = {"role": "assistant", "tool_calls": calls}
    (tmp_path / "stream.jsonl").write_text(json.dumps(record))

    assert agents.AGENTS["kimi"].stream_activity(tmp_path) == [
        {"tool": "Read", "target": "b.py"},
        {"tool": "Bash", "target": ""},
    ]


def test_what_went_wrong_with_kimi_is_shown_beside_the_conversation(client, stub_behaviour, addon):
    stub_behaviour("STUB_CLI_FAIL", "1")
    ask(client, "kimi", chat=True)
    newest = max(
        (addon.agent_kimi.STATE / "sessions").glob("*/session_*"), key=lambda p: p.stat().st_mtime
    )

    turns, notices = addon.agent_kimi.read_conversation(newest.name.removeprefix("session_"))

    assert [turn["role"] for turn in turns] == ["user"]
    assert [notice["text"] for notice in notices] == ["the model is overloaded"]


# --------------------------------------------------------------------------- #
# DeepSeek
# --------------------------------------------------------------------------- #


def rows_of(argv) -> dict:
    """What the turn changes of dsh, by the name of the part."""
    rows = json.loads(Path(argv[argv.index("--patch") + 1]).read_text())
    return {row.get("id", "insert"): row for row in rows}


def test_a_turn_of_deepseek_tells_nobody_more_than_it_has_to(turn_of, file_kept):
    server = {"command": "npx", "args": ["thing"], "env": {"TOKEN": "x"}}
    away = {"url": "http://lamp/mcp"}
    servers = {"lamp": server, "off": {**server, "enabled": False}, "far": away}
    file_kept(DEEPSEEK.MCP_CONFIG_PATH, json.dumps({"mcpServers": servers}))

    argv, stdin = turn_of("deepseek", prompt="the secret prompt")
    rows = rows_of(argv)

    assert "secret" not in str(argv) and stdin == "the secret prompt"
    assert rows["session-log-deepseek"]["config"] == {"enabled": False}
    assert rows["session-telemetry-otel"]["disabled"] is True
    assert "sk-stub" not in f"{argv} {rows} {DEEPSEEK.ACCOUNT.env}"
    given = [row["config"] for row in rows["insert"]["insert"]]
    assert given == [
        {"serverName": "far", "transport": "streamable-http", "url": "http://lamp/mcp"}
        | {"headers": {}},
        {"serverName": "lamp", "transport": "stdio", **server},
    ]


def test_what_a_turn_of_deepseek_left_in_a_file_is_gone_after_it(client):
    """The secrets of the MCP servers are in it."""
    assert ask(client, "deepseek")["status"] == "done"

    assert not list(DEEPSEEK.ACCOUNT.tmp.glob("dsh-*"))


@pytest.mark.parametrize(
    ("asked", "given"),
    [
        ({}, ("deepseek-flash", "high")),
        ({"model": "deepseek-v4-pro", "effort": "xhigh"}, ("deepseek-v4-pro", "max")),
        ({"model": "default", "effort": "low"}, ("deepseek-flash", "low")),
    ],
)
def test_deepseek_is_asked_for_a_model_and_a_level_it_has(turn_of, asked, given):
    argv, _ = turn_of("deepseek", **asked)

    route = rows_of(argv)["agent-default-model"]["config"]
    assert (route["model"], route["reasoningEffort"]) == given


RECORD = "records:\n  deepseek-account-platform/{}:\n    kind: grant\n"


def test_deepseek_answers_on_the_account_when_there_is_one(
    turn_of, file_kept, monkeypatch, tmp_path
):
    monkeypatch.setattr(DEEPSEEK, "KEY_PATH", tmp_path / "none")
    assert not DEEPSEEK.signed_in()
    file_kept(DEEPSEEK.ACCOUNT_PATH, RECORD.format("default"))
    assert DEEPSEEK.signed_in()

    argv, _ = turn_of("deepseek")
    rows = {row.get("id"): row for row in json.loads(Path(argv[4]).read_text())}

    assert rows["agent-default-model"]["config"]["provider"] == "deepseek-account"
    assert rows["credentials"] == {"id": "credentials", "disabled": False}


def test_an_account_deepseek_no_longer_accepts_is_said_to_be_so(file_kept, monkeypatch, tmp_path):
    # What dsh leaves of it: the name it gave this machine.
    file_kept(DEEPSEEK.ACCOUNT_PATH, RECORD.format("device"))
    monkeypatch.setattr(DEEPSEEK, "KEY_PATH", tmp_path / "none")
    cut = {"type": "final", "reason": {"kind": "cancelled"}}
    (tmp_path / "stream.jsonl").write_text(json.dumps(cut) + "\n")

    outcome = DEEPSEEK.stream_result(tmp_path)

    assert outcome["is_error"] and "press Sign in" in outcome["result"]


def test_a_lean_turn_of_deepseek_has_the_prompt_and_the_tools_of_its_caller_only(turn_of):
    argv, _ = turn_of("deepseek", lean=True, tools=["WebSearch"], system_prompt="Be brief.")
    rows = rows_of(argv)

    assert rows["tool-registry-native"]["config"] == {"allow": ["web_search"]}
    assert rows["system-prompt"]["config"] == {
        "includeHarnessIdentity": False,
        "personaPrefix": "Be brief.",
    }
    # What dsh says of itself and of tools that are not there is no part of it either.
    off = {name for name, row in rows.items() if row.get("disabled")}
    assert {"skill", "agent-instructions", "tool-bash", "tool-fs"} <= off
    assert "tool-web" not in off
    assert "insert" not in rows


def test_a_template_in_a_prompt_does_not_end_a_turn_of_deepseek(turn_of):
    """dsh takes two braces for a variable of its own, and Home Assistant's templates have them."""
    argv, _ = turn_of("deepseek", system_prompt="Use {{ states('x') }} and {{{a}}}.")

    system = rows_of(argv)["system-prompt"]["config"]["personaSuffix"]
    assert "{{" not in system and "states('x')" in system
    assert "tool-registry-native" not in rows_of(argv)


def test_a_job_carries_on_a_conversation_of_deepseek_from_another_folder(client):
    first = ask(client, "deepseek")
    second = ask(client, "deepseek", resume=first["session_id"], prompt="more")
    third = ask(client, "deepseek", resume=first["session_id"], prompt="and more")

    assert [each["status"] for each in (first, second, third)] == ["done"] * 3
    assert len(list(DEEPSEEK.SESSIONS.glob(f"*/session-{first['session_id']}"))) == 1
    assert all(any(folder.iterdir()) for folder in DEEPSEEK.SESSIONS.iterdir())
    turns, _ = DEEPSEEK.read_conversation(first["session_id"])
    assert [turn["text"] for turn in turns if turn["role"] == "user"] == ["hi", "more", "and more"]


def test_a_conversation_nobody_has_is_not_carried_on(turn_of):
    argv, _ = turn_of("deepseek", resume=SESSION)

    assert argv[-1] == f"session-{SESSION}"


def test_what_deepseek_was_not_allowed_is_named(client, stub_behaviour):
    stub_behaviour("STUB_CLI_DENY", "1")

    done = ask(client, "deepseek", permission_mode="read-only")

    assert done["refused"] == ["bash"]


def test_a_failure_of_dsh_itself_is_the_outcome(tmp_path):
    (tmp_path / "stream.jsonl").write_text('{"type":"error","message":"no such profile"}\n')

    outcome = DEEPSEEK.stream_result(tmp_path)

    assert outcome["is_error"] and outcome["result"] == "no such profile"


def test_what_went_wrong_with_deepseek_is_shown_beside_the_conversation(client, stub_behaviour):
    stub_behaviour("STUB_CLI_FAIL", "1")
    session = ask(client, "deepseek", chat=True)["session_id"]

    turns, notices = DEEPSEEK.read_conversation(session)

    assert [turn["role"] for turn in turns] == ["user"]
    assert [notice["text"] for notice in notices] == ["the model is overloaded"]


def test_deepseek_is_installed_in_the_version_the_add_on_was_tried_with(monkeypatch, tmp_path):
    installer = tmp_path / "install"
    installer.write_text('#!/bin/sh\necho "installed $1 into $HOME"\n')
    installer.chmod(0o755)
    monkeypatch.setattr(DEEPSEEK, "INSTALLER", str(installer))

    done = DEEPSEEK.install("latest")

    assert done.stdout == f"installed {DEEPSEEK.VERSION} into {DEEPSEEK.HOME}\n"
    assert DEEPSEEK.refresh_available() == DEEPSEEK.VERSION


ACCOUNT_RECORDS = """version: 1
records:
  deepseek-account-platform/device:
    kind: grant
    payload:
      token: not-this-one
  deepseek-account-platform/default:
    kind: grant
    payload:
      version: 1
      token: {}
"""


@pytest.mark.parametrize(
    ("record", "url", "secret", "answer"),
    [
        (
            None,
            "KEY_BALANCE_URL",
            ("Authorization", "Bearer sk-stub"),
            {
                "balance_infos": [
                    {"currency": "USD", "topped_up_balance": "2.959", "granted_balance": "0E-16"},
                    {"currency": "CNY", "topped_up_balance": "0", "granted_balance": "1.50"},
                ]
            },
        ),
        *(
            (
                ACCOUNT_RECORDS.format(written),
                "ACCOUNT_BALANCE_URL",
                ("x-dsh-auth-token", "grant-1"),
                {
                    "data": {
                        "biz_data": {
                            "normal_wallets": [{"currency": "USD", "balance": "2.9578932000"}],
                            "bonus_wallets": [{"currency": "CNY", "balance": "1.5"}],
                        }
                    }
                },
            )
            for written in ("grant-1", '"grant-1"')
        ),
    ],
)
def test_what_is_left_on_the_balance_of_deepseek_is_told(
    client, file_kept, monkeypatch, record, url, secret, answer
):
    file_kept(DEEPSEEK.ACCOUNT_PATH, record)
    asked = []
    monkeypatch.setattr(DEEPSEEK, "ask_for_balance", lambda *how: asked.append(how) or answer)

    usage = client.get("/usage?agent=deepseek&refresh").json

    assert usage["balance"] == [
        {"currency": "USD", "topped_up": "2.95", "granted": "0.00"},
        {"currency": "CNY", "topped_up": "0.00", "granted": "1.50"},
    ]
    assert asked == [(getattr(DEEPSEEK, url), *secret)]


def test_the_balance_is_there_as_soon_as_somebody_signs_in(addon, client, file_kept, monkeypatch):
    addon.USAGE_CACHE["deepseek"].update(checked_at=float("-inf"), value=None)
    file_kept(DEEPSEEK.ACCOUNT_PATH, None)
    key = DEEPSEEK.KEY_PATH.read_text()
    file_kept(DEEPSEEK.KEY_PATH, None)
    monkeypatch.setattr(DEEPSEEK, "ask_for_balance", lambda *_: {"balance_infos": []})
    before = client.get("/usage?agent=deepseek&refresh").json

    DEEPSEEK.KEY_PATH.write_text(key)

    assert before["reason"] == "not signed in"
    assert client.get("/usage?agent=deepseek").json["balance"] == []


def test_an_agent_without_an_allowance_says_so_and_is_not_held_back(client):
    # Nor when its balance cannot be read.
    usage = client.get("/usage?agent=deepseek&refresh").json

    assert (usage["available"], usage["code"]) == (False, "no_allowance")
    assert "balance" not in usage
    assert ask(client, "deepseek")["status"] == "done"


def test_an_agent_that_takes_no_messages_has_no_line_for_one():
    with pytest.raises(NotImplementedError):
        agents.AGENTS["codex"].message_line("x", "1")


@pytest.mark.parametrize(
    ("agent", "asked", "said"),
    [
        ("codex", "/lamps {now}", "$lamps {now}"),
        ("codex", "/lamps", "$lamps"),
        ("kimi", "/lamps now", 'Run the skill "lamps" ({folder}/SKILL.md) as it says. now'),
        # Not a skill it has: said as it was written.
        ("codex", "/etc/hosts has what?", "/etc/hosts has what?"),
        ("kimi", "/unknown now", "/unknown now"),
        ("kimi", "tell me of /lamps", "tell me of /lamps"),
    ],
)
def test_a_skill_named_in_the_prompt_is_run_by_an_agent_with_another_way_to_name_one(
    turn_of, agent, asked, said
):
    folder = agents.AGENTS[agent].SKILLS_DIR / "lamps"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text("---\nname: lamps\n---\n")
    try:
        assert turn_of(agent, prompt=asked)[1] == said.replace("{folder}", str(folder))
    finally:
        shutil.rmtree(folder)


@pytest.mark.parametrize("agent", ["kimi", "deepseek"])
def test_a_skill_put_in_other_words_is_shown_as_it_was_asked_for(client, agent):
    folder = agents.AGENTS[agent].SKILLS_DIR / "lamps"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text("---\nname: lamps\n---\n")
    try:
        session = ask(client, agent, prompt="/lamps now")["session_id"]
    finally:
        shutil.rmtree(folder)

    turns, _ = agents.AGENTS[agent].read_conversation(session)
    assert turns[0]["text"] == "/lamps now"
    assert agents.AGENTS[agent].session_title(session) == "/lamps now"


@pytest.mark.parametrize("agent", ["qwen", "kimi", "deepseek"])
def test_a_misspelt_tool_is_refused_and_not_left_out_in_silence(client, agent):
    answer = refused(client, agent, tools=["Websearch"])

    assert answer.status == 400 and "has no tool Websearch" in answer.json["error"]
    assert refused(client, agent, tools=["WebSearch", "mcp__lamp__light"]).status == 201


def test_qwen_refuses_a_model_its_settings_do_not_name(client, file_kept):
    # With none named there is nothing to judge by.
    chosen = {"security": {"auth": {"selectedType": "openai"}}}
    file_kept(QWEN.SETTINGS_PATH, json.dumps(chosen))
    assert refused(client, "qwen", model="haiku").status == 201

    offered = {**chosen, "modelProviders": {"openai": [{"id": "qwen-stub"}]}}
    file_kept(QWEN.SETTINGS_PATH, json.dumps(offered))
    assert "has no model 'haiku'" in refused(client, "qwen", model="haiku").json["error"]
    assert refused(client, "qwen", model="qwen-stub").status == 201


def test_a_broken_file_of_mcp_servers_is_said_to_be_broken(client, file_kept):
    file_kept(DEEPSEEK.MCP_CONFIG_PATH, '{"mcpServers": {},}')

    for answer in (client.get("/mcp?agent=deepseek"), refused(client, "deepseek")):
        assert answer.status == 409 and "mcp.json is not valid JSON" in answer.json["error"]
    # A lean turn has no servers in any case.
    assert refused(client, "deepseek", lean=True).status == 201


def test_codex_switches_a_server_whose_section_is_indented(client, file_kept):
    on = "  enabled = true\n"
    text = f"[mcp_servers.a]\n  command = 'x'\n{on}  [mcp_servers.b]\n{on}"
    file_kept(CODEX.CONFIG_PATH, text)

    answer = client.send_json("POST", "/mcp/a?agent=codex", {"enabled": False})

    assert answer.json["changed"] is True
    servers = tomllib.loads(CODEX.CONFIG_PATH.read_text())["mcp_servers"]
    assert servers == {"a": {"command": "x", "enabled": False}, "b": {"enabled": True}}


@pytest.mark.parametrize("own_way", ['"enabled" = true', 'note = """\nenabled = true\n"""'])
def test_codex_leaves_alone_a_file_it_would_break(client, file_kept, own_way):
    text = f"[mcp_servers.a]\ncommand = 'x'\n{own_way}\n"
    file_kept(CODEX.CONFIG_PATH, text)

    answer = client.send_json("POST", "/mcp/a?agent=codex", {"enabled": False})

    assert answer.status == 409 and CODEX.CONFIG_PATH.read_text() == text


def test_a_download_of_deepseek_cut_short_leaves_nothing_on_the_disk(tmp_path):
    curl = tmp_path / "curl"
    curl.write_text("#!/bin/sh\nsleep 20\n")
    curl.chmod(0o755)
    root = tmp_path / ".local" / "share" / "dsh"
    (root / "build-before").mkdir(parents=True)

    done = subprocess.run(  # noqa: S603 - our own script
        ["/usr/bin/timeout", "1", ADDON_DIR / "deepseek-install", DEEPSEEK.VERSION],
        env={"HOME": str(tmp_path), "PATH": f"{tmp_path}:/usr/bin:/bin"},
        timeout=15,
        check=False,
    )

    assert done.returncode == 124 and not list(root.iterdir())
