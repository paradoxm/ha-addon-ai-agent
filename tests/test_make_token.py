"""The API token made up at a start that has none."""

import json
import re
import runpy
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import make_token
import pytest
from conftest import ADDON_DIR


@pytest.fixture
def supervisor(monkeypatch, tmp_path):
    """Answers as the Supervisor does, and keeps what it was sent."""
    saved: dict = {"options": {"claude_model": "!secret model"}, "status": 200}

    class Handler(BaseHTTPRequestHandler):
        def answer(self, data):
            assert self.headers["Authorization"] == "Bearer from-the-supervisor"
            self.send_response(saved["status"])
            self.end_headers()
            self.wfile.write(json.dumps({"result": "ok", "data": data}).encode())

        def do_GET(self):
            assert self.path == "/addons/self/info"
            self.answer({"options": saved["options"]})

        def do_POST(self):
            assert self.path == "/addons/self/options"
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            saved["options"] = body["options"]
            self.answer({})

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("SUPERVISOR_TOKEN", "from-the-supervisor")
    address = f"http://127.0.0.1:{server.server_port}/addons/self"
    monkeypatch.setattr(make_token, "SUPERVISOR", address)
    monkeypatch.setattr(make_token, "OPTIONS", tmp_path / "options.json")
    make_token.OPTIONS.write_text('{"claude_model": "opus"}')
    yield saved
    server.shutdown()
    server.server_close()


def test_the_token_is_saved_where_a_person_and_this_start_find_it(supervisor):
    token = make_token.main()

    # What run.sh accepts.
    assert re.fullmatch(r"[A-Za-z0-9_.~-]{16,}", token)
    assert supervisor["options"] == {"claude_model": "!secret model", "api_token": token}
    written = json.loads(make_token.OPTIONS.read_text())
    assert written == {"claude_model": "opus", "api_token": token}


def test_no_token_is_used_that_could_not_be_saved(supervisor):
    supervisor["status"] = 403

    with pytest.raises(OSError, match="403"):
        make_token.main()

    assert json.loads(make_token.OPTIONS.read_text()) == {"claude_model": "opus"}


def test_outside_home_assistant_it_fails_and_prints_nothing(monkeypatch, capsys):
    """run.sh takes whatever is printed for the token."""
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)

    with pytest.raises(KeyError):
        runpy.run_path(str(ADDON_DIR / "make_token.py"), run_name="__main__")

    assert capsys.readouterr().out == ""
