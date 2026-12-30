"""What every caller of the API can rely on, whatever route they ask for."""

from concurrent.futures import ThreadPoolExecutor

import common
import pytest
from conftest import API_TOKEN


def test_liveness_probe_answers_without_a_token(client):
    answer = client.get("/ping", token=None)

    assert answer.status == 200
    assert answer.json == {"status": "ok"}


def test_everything_else_without_a_token_is_refused(client):
    answer = client.get("/health", token=None)

    assert answer.status == 401
    assert "token" in answer.json["error"]


def test_a_wrong_token_is_refused(client):
    answer = client.get("/health", token="not-the-configured-token")

    assert answer.status == 401


def test_a_token_that_is_a_prefix_of_the_real_one_is_refused(client):
    answer = client.get("/health", token=API_TOKEN[:-1])

    assert answer.status == 401


def test_a_refused_request_closes_the_connection(client):
    answer = client.get("/health", token="wrong")

    assert answer.headers.get("Connection", "").lower() == "close"


def test_an_unknown_path_answers_404_with_the_route_in_the_message(client):
    answer = client.get("/nothing-here")

    assert answer.status == 404
    assert "GET /nothing-here" in answer.json["error"]


def test_a_known_path_with_the_wrong_method_answers_404(client):
    answer = client.request("DELETE", "/health")

    assert answer.status == 404


def test_a_chunked_body_is_refused_instead_of_read_as_empty(client):
    answer = client.request(
        "PUT",
        "/settings",
        body=b"{}",
        headers={"Transfer-Encoding": "chunked"},
    )

    assert answer.status == 411
    assert "Content-Length" in answer.json["error"]


def test_a_negative_content_length_is_refused(client):
    answer = client.request("POST", "/jobs", body=b"x" * 50, headers={"Content-Length": "-1"})

    assert answer.status == 413


def test_a_content_length_that_is_not_a_number_is_refused(client):
    answer = client.request("POST", "/jobs", body=b"{}", headers={"Content-Length": "twelve"})

    assert answer.status == 400
    assert "Content-Length" in answer.json["error"]


def test_a_body_larger_than_the_upload_limit_is_refused_before_it_is_read(addon, client):
    oversized = str(addon.MAX_UPLOAD + 1)

    answer = client.request("POST", "/skills", headers={"Content-Length": oversized})

    assert answer.status == 413


def test_a_body_that_is_not_json_is_refused(client):
    answer = client.request("POST", "/jobs", body=b"{ truncated")

    assert answer.status == 400
    assert "invalid JSON" in answer.json["error"]


def test_a_json_body_that_is_not_an_object_is_refused(client):
    answer = client.send_json("POST", "/jobs", ["a", "list"])

    assert answer.status == 400
    assert "JSON object" in answer.json["error"]


def test_a_post_with_no_body_at_all_is_treated_as_an_empty_object(client):
    answer = client.request("POST", "/jobs")

    assert answer.status == 400
    assert answer.json["error"] == "'prompt' is required"


def test_an_unexpected_failure_answers_500_rather_than_dropping_the_connection(
    addon, client, monkeypatch
):
    def explode(_agent):
        raise RuntimeError("the disk went away")

    monkeypatch.setattr(addon, "list_skills", explode)

    answer = client.get("/skills")

    assert answer.status == 500
    assert answer.json["error"] == "RuntimeError: the disk went away"


def test_health_reports_the_choices_the_selectors_have_to_offer(addon, client):
    health = client.get("/health").json

    assert health["status"] == "ok"
    assert health["models"] == list(addon.agent_claude.MODEL_ALIASES)
    assert health["efforts"] == list(addon.agent_claude.EFFORTS)
    assert health["permission_modes"] == list(addon.agent_claude.PERMISSION_MODES)
    assert health["default_permission_mode"] in health["permission_modes"]
    assert health["default_model"] == "opus"
    assert health["default_effort"] == "medium"
    assert health["timeout_minutes"] == 5
    assert health["token_required"] is True


@pytest.mark.parametrize(
    ("settings", "ready"),
    [
        ('{"env": {"ANTHROPIC_API_KEY": "stub"}}', True),
        ('{"apiKeyHelper": "/config/key.sh"}', True),
        ('{"env": {"ANTHROPIC_API_KEY": ""}}', False),
        ('{"env": "a mistake"}', False),
        ("[]", False),
    ],
)
def test_claude_code_on_a_key_of_its_own_needs_no_signing_in(
    addon, client, monkeypatch, tmp_path, settings, ready
):
    file = tmp_path / "settings.json"
    file.write_text(settings)
    monkeypatch.setattr(addon.agent_claude, "SETTINGS_PATH", file)
    monkeypatch.setattr(addon.agent_claude, "CREDENTIALS_PATH", tmp_path / "none")

    assert client.get("/health?agent=claude").json["logged_in"] is ready


def test_health_reports_that_nobody_has_signed_in_yet(addon, client):
    credentials = addon.agent_claude.HOME / ".claude" / ".credentials.json"
    assert not credentials.exists()

    health = client.get("/health").json

    assert health["logged_in"] is False


def test_health_reports_a_sign_in_once_the_credentials_are_there(addon, client):
    credentials = addon.agent_claude.HOME / ".claude" / ".credentials.json"
    credentials.write_text("{}")
    try:
        health = client.get("/health").json
    finally:
        credentials.unlink()

    assert health["logged_in"] is True


@pytest.mark.parametrize("path", ["/skills/../etc", "/skills/%2e%2e/etc"])
def test_a_traversing_name_in_the_path_is_refused(client, path):
    answer = client.get(path)

    assert answer.status in (400, 404)


def test_a_token_that_is_not_ascii_is_refused_like_any_other(client):
    assert client.get("/health", headers={"Authorization": "Bearer \xe9"}).status == 401


def test_a_stranger_does_not_end_the_processes_started_ahead(addon, client, monkeypatch):
    ended = []
    monkeypatch.setattr(addon.ready, "clear", ended.append)

    client.request("PUT", "/settings", body=b"{}", token="wrong")

    assert ended == []


def test_an_agent_named_by_something_other_than_a_name_is_refused(client):
    asked = client.send_json("POST", "/jobs", {"prompt": "hi", "agent": ["claude"]})
    chosen = client.send_json("PUT", "/agents", {"enabled": [["claude"]]})

    assert (asked.status, chosen.status) == (400, 400)


def test_the_jobs_of_an_agent_that_is_off_can_still_be_listed(addon, client):
    job = client.send_json("POST", "/jobs", {"prompt": "hi", "agent": "codex"}).json
    client.send_json("POST", f"/jobs/{job['id']}/cancel")
    client.send_json("PUT", "/agents", {"enabled": ["claude"]})
    try:
        listed = client.get("/jobs?agent=codex")
    finally:
        client.send_json("PUT", "/agents", {"enabled": list(addon.AGENTS)})

    assert job["id"] in {each["id"] for each in listed.json["jobs"]}


def test_two_turns_may_save_the_same_file_at_once(tmp_path):
    def save(text):
        for _ in range(200):
            common.write_text_atomic(tmp_path / "prompt.md", text)

    with ThreadPoolExecutor(4) as pool:
        for done in [pool.submit(save, text) for text in "abcd"]:
            done.result()

    assert [each.name for each in tmp_path.iterdir()] == ["prompt.md"]


def test_a_command_of_nothing_but_spaces_has_no_target():
    assert common.tool_target({"command": "  "}) == ""
