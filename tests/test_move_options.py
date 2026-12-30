"""Options saved before they had sections: an update must not set them back to the defaults."""

import json

import common
import make_token
import move_options
import pytest

SCHEMA = [
    {"name": "api_token", "type": "string"},
    {
        "name": "claude",
        "type": "schema",
        "schema": [{"name": "claude_model"}, {"name": "claude_effort"}],
    },
    {"name": "limits", "type": "schema", "schema": [{"name": "week_threshold"}]},
]
# What the Supervisor makes of the new defaults and the old file together.
MIXED = {
    "api_token": "!secret token",
    "claude_model": "haiku",
    "claude": {"claude_model": "default", "claude_effort": "medium"},
    "limits": {"week_threshold": 90},
}


@pytest.fixture
def supervisor(monkeypatch, tmp_path):
    asked: dict = {"options": MIXED, "sent": []}

    def ask(path, body=None):
        if body is None:
            return {"options": asked["options"], "schema": SCHEMA}
        asked["sent"].append((path, body["options"]))
        return {}

    monkeypatch.setattr(make_token, "ask", ask)
    monkeypatch.setattr(make_token, "OPTIONS", tmp_path / "options.json")
    # The Supervisor drops what the schema does not name before it writes this.
    make_token.OPTIONS.write_text(
        json.dumps({"api_token": "looked-up", "claude": MIXED["claude"], "limits": {}})
    )
    return asked


def test_what_was_chosen_moves_to_its_section_for_good_and_for_this_start(supervisor):
    assert move_options.main() is True

    chosen = {"claude_model": "haiku", "claude_effort": "medium"}
    saved = {"api_token": "!secret token", "claude": chosen, "limits": {"week_threshold": 90}}
    assert supervisor["sent"] == [("options", saved)]
    assert common.read_options(make_token.OPTIONS) == {"api_token": "looked-up", **chosen}


def test_a_secret_stays_a_reference_and_is_not_taken_for_a_value(supervisor):
    supervisor["options"] = {**MIXED, "claude_model": "!secret model"}

    assert move_options.main() is True

    assert supervisor["sent"][0][1]["claude"]["claude_model"] == "!secret model"
    assert common.read_options(make_token.OPTIONS)["claude_model"] == "default"


def test_options_that_have_sections_are_left_alone(supervisor):
    supervisor["options"] = {"api_token": "t", "claude": {"claude_model": "opus"}}
    before = make_token.OPTIONS.read_text()

    assert move_options.main() is False

    assert supervisor["sent"] == [] and make_token.OPTIONS.read_text() == before
