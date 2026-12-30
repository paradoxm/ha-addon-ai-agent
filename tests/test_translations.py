"""The configuration page: every option is explained in every language there is."""

import re

import pytest
from conftest import REPO_ROOT

FOLDER = REPO_ROOT / "ai-agent" / "translations"


def keys_of(text: str) -> list[str]:
    return re.findall(r"^ *(\w+(?=:$)|\d+/tcp)", text, re.MULTILINE)


@pytest.mark.parametrize("path", sorted(FOLDER.glob("*.yaml")), ids=lambda path: path.stem)
def test_every_option_is_explained(path):
    shipped = (REPO_ROOT / "ai-agent" / "config.yaml").read_text().split("\nschema:\n")[1]
    options = re.findall(r"^ +(\w+):", shipped, re.MULTILINE)
    said = path.read_text()

    assert options
    assert set(options) <= set(keys_of(said))
    assert keys_of(said) == keys_of((FOLDER / "en.yaml").read_text())
