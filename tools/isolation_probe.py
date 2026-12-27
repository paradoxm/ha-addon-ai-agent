"""Runs inside the container, as root, and becomes each agent in turn. See check-isolation.sh."""

import http.client
import json
import os
import pwd
import re
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

AGENTS = ("claude", "antigravity")
TOKEN = re.findall(r"Bearer ([^\"]+)", Path("/etc/nginx/nginx.conf").read_text())[0]
FAILED: list[str] = []


def check(what: str, ok: bool, detail: object = "") -> None:
    print(f"{'ok  ' if ok else 'FAIL'} {what}{'' if ok else f': {detail}'}", flush=True)
    if not ok:
        FAILED.append(what)


def ask(method: str, path: str, body=None, token: str | None = TOKEN, port: int = 7682):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    connection.request(method, path, json.dumps(body) if body is not None else None, headers)
    answer = connection.getresponse()
    return answer.status, answer.read()


def as_agent(agent: str, *argv: str, **more) -> subprocess.CompletedProcess:
    user = pwd.getpwnam(f"agent-{agent}")
    return subprocess.run(
        argv,
        user=user.pw_uid,
        group=user.pw_gid,
        extra_groups=[],
        env={"HOME": user.pw_dir, "PATH": os.environ["PATH"]},
        capture_output=True,
        text=True,
        check=False,
        cwd="/",
        **more,
    )


def refused(agent: str, what: str, script: str) -> None:
    done = as_agent(agent, "bash", "-c", script)
    check(f"{agent} cannot {what}", done.returncode != 0, done.stdout[:200])


def job(agent: str, **more) -> dict:
    status, body = ask("POST", "/jobs", {"agent": agent, "prompt": "hi", "start": True, **more})
    if status != 201:
        raise SystemExit(f"{agent} takes no job: {body!r}")
    return json.loads(body)


def read(job_id: str) -> dict:
    return json.loads(ask("GET", f"/jobs/{job_id}")[1])


def finished(job_id: str) -> dict:
    for _ in range(100):
        state = read(job_id)
        if state["status"] in {"done", "failed"}:
            break
        time.sleep(0.1)
    return state


def api_pid() -> int:
    for entry in Path("/proc").glob("[0-9]*/cmdline"):
        if entry.read_bytes().startswith(b"python3\0/api.py"):
            return int(entry.parent.name)
    raise SystemExit("the API is not running")


jobs = {agent: finished(job(agent)["id"]) for agent in AGENTS}
for agent, state in jobs.items():
    check(f"{agent} finishes a job", state["status"] == "done", state["error"])

lean = {"chat": True, "source": "probe", "lean": True, "system_prompt": "Be brief."}
ahead = []
for _ in range(6):
    ahead.append(finished(job("antigravity", **lean)["id"]))
    if ahead[-1].get("started_ahead"):
        break
    time.sleep(2)
check(
    "a turn is served by a process started ahead", bool(ahead[-1].get("started_ahead")), ahead[-1]
)
check("each such turn has a conversation of its own", len({a["session_id"] for a in ahead}) > 1)

for agent, other in (AGENTS, AGENTS[::-1]):
    home, tmp = f"/data/home-{other}", f"/run/agent-{other}"
    folder = f"/data/jobs/{jobs[other]['id']}"
    secret = Path(home) / "secret"
    secret.write_text("SECRET")
    # Readable by anybody who gets this far: what has to stop them is the folder.
    secret.chmod(0o644)

    own = as_agent(agent, "bash", "-c", 'echo x > "$HOME/own" && cat "$HOME/own"')
    check(f"{agent} can use its own home", own.returncode == 0, own.stderr)

    # Otherwise a missing curl would pass for a closed door below.
    ping = as_agent(agent, "curl", "-fsS", "http://127.0.0.1:8099/api/ping")
    check(f"{agent} can reach the one open address", ping.returncode == 0, ping.stderr)

    refused(agent, "list the other's home", f"ls {home}")
    refused(agent, "read a file in the other's home", f"cat {secret}")
    refused(agent, "write in the other's home", f"touch {home}/planted")
    refused(agent, "open the other's temporary folder", f"ls {tmp}")
    refused(agent, "open the other's job folder", f"ls {folder}")
    refused(agent, "read a file of the other's job", f"cat {folder}/agent.log")
    refused(agent, "list the jobs", "ls /data/jobs")
    refused(agent, "read the job records", f"cat /data/job-records/{jobs[other]['id']}.json")
    refused(agent, "read the options", "cat /data/options.json")
    refused(agent, "look around /data", "ls /data")
    refused(agent, "read nginx's token", "cat /etc/nginx/nginx.conf")
    refused(agent, "read the environment of PID 1", "cat /proc/1/environ")
    refused(agent, "read the environment of the API", f"cat /proc/{api_pid()}/environ")
    refused(agent, "stop the API", f"kill -STOP {api_pid()}")
    refused(agent, "reach the terminals", "ls /run/terminals")
    refused(
        agent,
        "open the other's terminal",
        f"curl -fsS --unix-socket /run/terminals/{other}.sock http://localhost/terminal/{other}/",
    )
    outside = socket.gethostbyname(socket.gethostname())
    for what, address in {
        "use the API without its token": "7682/health",
        "use the API through the web server": "8099/api/health",
        "open the web page": "8099/",
        "open a terminal through the web server": f"8099/terminal/{other}/",
    }.items():
        for host in ("127.0.0.1", outside):
            refused(agent, f"{what} ({host})", f"curl -fsS http://{host}:{address}")

    # The other's process, with something in its environment worth having.
    user = pwd.getpwnam(f"agent-{other}")
    victim = subprocess.Popen(
        ["sleep", "60"], user=user.pw_uid, group=user.pw_gid, extra_groups=[], env={"K": "SECRET"}
    )
    refused(agent, "read the environment of the other's process", f"cat /proc/{victim.pid}/environ")
    refused(agent, "kill the other's process", f"kill -9 {victim.pid}")
    check(f"the process {other} started lives on", victim.poll() is None)
    victim.send_signal(signal.SIGKILL)

    # The server is root, so a link planted for it must not lead it anywhere.
    settings = json.loads(ask("GET", f"/settings?agent={agent}")[1])["path"]
    Path(home, "victim.json").write_text('{"stolen": "SECRET"}')
    kept = Path(settings).read_text() if Path(settings).exists() else "{}"
    linked = as_agent(agent, "ln", "-sf", f"{home}/victim.json", settings)
    check(f"{agent} planted a link", linked.returncode == 0, linked.stderr)
    _, answer = ask("GET", f"/settings?agent={agent}")
    check(f"a link {agent} plants is not followed by the server", b"SECRET" not in answer, answer)
    Path(settings).unlink()
    as_agent(agent, "bash", "-c", f"cat > {settings}", input=kept)

    environ = as_agent(agent, "bash", "-lc", "env").stdout
    check(f"{agent}'s environment has no token", "TOKEN" not in environ, environ)

# What a turn itself is given, rather than what this script made up for it.
for agent in AGENTS:
    marks = subprocess.run(
        [
            "python3",
            "-c",
            "import sys; sys.path.insert(0, '/');"
            "from agents import AGENTS; import json;"
            f"print(json.dumps(AGENTS['{agent}'].ACCOUNT.env))",
        ],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "SUPERVISOR_TOKEN": "x", "ADDON_INTERNAL_TOKEN": "x"},
    )
    check(f"a turn of {agent} is given no token", "TOKEN" not in marks.stdout)

# Both at once: started together, seen running together.
pair = [job(agent, prompt="sleep please")["id"] for agent in AGENTS]
seen = False
for _ in range(100):
    states = [read(job_id) for job_id in pair]
    seen = seen or all(state["status"] == "running" for state in states)
    if all(state["status"] in {"done", "failed"} for state in states):
        break
    time.sleep(0.02)
check("both agents work at the same time", seen, [state["status"] for state in states])

# Said as well as enforced.
check("Claude Code is told", "home-antigravity" in Path("/etc/claude-code/CLAUDE.md").read_text())
rules = json.loads(Path("/etc/claude-code/managed-settings.json").read_text())["permissions"]
check("Claude Code has the rule", "Read(//data/home-antigravity/**)" in rules["deny"])
told = Path("/data/home-antigravity/.gemini/GEMINI.md").read_text()
check("Antigravity is told", "/data/home-claude" in told)
rules = Path("/data/home-antigravity/.gemini/antigravity-cli/settings.json").read_text()
check("Antigravity has the rule", "read_file(/data/home-claude)" in rules)

print(f"\n{len(FAILED)} failed")
sys.exit(bool(FAILED))
