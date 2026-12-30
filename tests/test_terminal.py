"""The Sign in button: what the terminal behind it runs, and how DeepSeek gets its key."""

import http.server
import subprocess
import sys
import threading

import pytest
from conftest import ADDON_DIR


@pytest.fixture
def shell(tmp_path):
    """The agent's terminal, opened with these arguments in the address."""
    binaries = tmp_path / ".local" / "bin"
    binaries.mkdir(parents=True)

    def run(*arguments, installed=True):
        if installed:
            (binaries / "cli").write_text('#!/bin/sh\necho "signing in: $*"\n')
            (binaries / "cli").chmod(0o755)
        return subprocess.run(  # noqa: S603 - our own script
            [ADDON_DIR / "shell.sh", *arguments],
            env={"HOME": str(tmp_path), "SIGN_IN": "cli login --code"},
            input="echo a shell follows\n",
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        ).stdout

    return run


def test_the_button_starts_the_sign_in_and_leaves_a_shell(shell):
    said = shell("sign-in")

    assert "signing in: login --code" in said and "a shell follows" in said


def test_before_the_download_has_ended_the_terminal_says_so(shell):
    assert "still being downloaded" in shell("sign-in", installed=False)


@pytest.mark.parametrize("arguments", [(), ("rm -rf /",), ("-c", "echo planted")])
def test_no_other_word_of_the_address_is_run(shell, arguments):
    assert shell(*arguments) == "a shell follows\n"


def test_run_sh_is_told_how_each_agent_signs_in(addon):
    told = subprocess.run(  # noqa: S603 - our own script
        [sys.executable, ADDON_DIR / "agents.py"], capture_output=True, text=True, check=True
    ).stdout

    assert dict(line.split("\t") for line in told.splitlines()) == {
        name: agent.HINTS["sign_in"] for name, agent in addon.AGENTS.items()
    }


@pytest.fixture
def deepseek_login(tmp_path):
    """Gives the key to the script, with DeepSeek answering as told."""
    asked = []

    def run(key, answer=200):
        class DeepSeek(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append(self.headers["Authorization"])
                self.send_response(answer)
                self.end_headers()

            def log_message(self, *_args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), DeepSeek)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_port
        if not answer:
            server.shutdown()
            server.server_close()
        done = subprocess.run(  # noqa: S603 - our own script
            [ADDON_DIR / "deepseek-login"],
            env={
                "HOME": str(tmp_path),
                "PATH": "/usr/bin:/bin",
                "DEEPSEEK_BALANCE_URL": f"http://127.0.0.1:{port}/user/balance",
            },
            input=f"{key}\n",
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if answer:
            server.shutdown()
            server.server_close()
        return done, tmp_path / ".dsh" / ".env", asked

    return run


def kept_in(file) -> str:
    """The key, from the one line that DeepSeek Harness looks for."""
    name, _, key = file.read_text().partition("=")
    assert name == "DEEPSEEK_API_KEY" and key.endswith("\n")
    return key.strip()


def test_a_key_that_works_is_kept_where_only_the_agent_reads_it(deepseek_login):
    done, file, asked = deepseek_login("  sk-0123456789abcdef ")

    assert done.returncode == 0 and "The key works" in done.stdout
    assert kept_in(file) == "sk-0123456789abcdef" and file.stat().st_mode & 0o777 == 0o600
    assert asked == ["Bearer sk-0123456789abcdef"]
    assert "sk-0123" not in done.stdout + done.stderr


@pytest.mark.parametrize(
    ("key", "answer", "said"),
    [
        ("sk-0123456789abcdef", 401, "does not know this key"),
        ('sk-1234567"\nurl = "http://elsewhere', 200, "does not look like a key"),
        ("", 200, "does not look like a key"),
    ],
)
def test_a_key_that_is_none_replaces_nothing(deepseek_login, tmp_path, key, answer, said):
    (tmp_path / ".dsh").mkdir()
    (tmp_path / ".dsh" / ".env").write_text("sk-the-old-one")

    done, file, _asked = deepseek_login(key, answer)

    assert done.returncode == 1 and said in done.stdout
    assert file.read_text() == "sk-the-old-one"


def test_without_the_network_the_key_is_kept_and_the_doubt_is_said(deepseek_login):
    done, file, _asked = deepseek_login("sk-0123456789abcdef", answer=0)

    assert done.returncode == 0 and "could not be asked" in done.stdout
    assert kept_in(file) == "sk-0123456789abcdef"
