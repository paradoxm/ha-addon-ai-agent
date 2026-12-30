"""Brings options saved before 2.0.0, when they were one flat list, into the sections they are in.

The Supervisor keeps such options as they were saved, but gives the add-on none it does not find
in the schema: without this an update would quietly set them all back to the defaults.
"""

import copy
import json

import make_token


def moved(options: dict, sections: dict[str, str]) -> dict:
    """The same options, each in its section. `sections` says which that is, by name."""
    result = copy.deepcopy(options)
    for name in [name for name in result if name in sections]:
        result.setdefault(sections[name], {})[name] = result.pop(name)
    return result


def main() -> bool:
    """Whether there was anything to move."""
    info = make_token.ask("info")
    sections = {
        field["name"]: section["name"]
        for section in info["schema"]
        for field in section.get("schema") or []
    }
    options = moved(info["options"], sections)
    if options == info["options"]:
        return False
    make_token.ask("options", {"options": options})
    # Written by the Supervisor before the start, so this one would run on the defaults yet. What
    # it looks up in the secrets is left to the next start: here it is only a reference.
    given = json.loads(make_token.OPTIONS.read_text())
    for name, section in sections.items():
        value = info["options"].get(name)
        if value is not None and not str(value).startswith("!secret "):
            given.setdefault(section, {})[name] = value
    make_token.OPTIONS.write_text(json.dumps(given))
    return True


if __name__ == "__main__":
    print("moved" if main() else "")
