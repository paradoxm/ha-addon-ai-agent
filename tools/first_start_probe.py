"""Starts the image the way Home Assistant does the first time: with no API token.

Runs inside the container, as root, and plays the Supervisor as well:

    docker run --rm --network none --add-host supervisor:127.0.0.1 \\
        -e SUPERVISOR_TOKEN=stand-in \\
        -v "$PWD/tools/first_start_probe.py:/probe.py:ro" <image> python3 /probe.py
"""

import json
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

# Saved before the options had sections, as an update finds them.
OLD = {"auto_update": False, "guard_limits": False}
OPTIONS = {"auto_update": False, "limits": {"guard_limits": False}}
SCHEMA = [
    {"name": "auto_update"},
    {"name": "limits", "type": "schema", "schema": [{"name": "guard_limits"}]},
]
saved: dict = {}


class Supervisor(BaseHTTPRequestHandler):
    def answer(self, data: dict) -> None:
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"result": "ok", "data": data}).encode())

    def do_GET(self) -> None:
        self.answer({"options": saved or OLD, "schema": SCHEMA})

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        saved.clear()
        saved.update(json.loads(body)["options"])
        self.answer({})


def health(token: str) -> int:
    request = urllib.request.Request(
        "http://127.0.0.1:7682/health", headers={"Authorization": f"Bearer {token}"}
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as answer:  # noqa: S310 - fixed host
            return answer.status
    except urllib.error.HTTPError as refused:
        return refused.code
    except OSError:
        return 0


def main() -> None:
    Path("/data").mkdir(exist_ok=True)
    Path("/data/options.json").write_text(json.dumps({"auto_update": False}))
    server = HTTPServer(("127.0.0.1", 80), Supervisor)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    subprocess.Popen(["/run.sh"])
    for _ in range(80):
        if health("nobody"):
            break
        time.sleep(0.5)
    token = saved.get("api_token", "")
    found = (health(token), health("nobody"), {**saved, "api_token": ""})
    if not token or found != (200, 401, {**OPTIONS, "api_token": ""}):
        raise SystemExit(f"FAIL first start: {found}, token {'made' if token else 'missing'}")
    print("ok   first start: old options are moved, and a token is made, saved and accepted")


if __name__ == "__main__":
    main()
