#!/usr/bin/env python3
"""Puts the stand-in CLIs where the add-on looks for them, each one signed in.

python3 tools/stand_ins.py <the folder to be /data>
"""

import json
import shutil
import sys
from collections.abc import Callable
from pathlib import Path

HERE = Path(__file__).resolve().parent
KIMI_CONFIG = """default_model = "stub"
[models.stub]
max_context_size = 10000
"""
# The agent: its binary, the stand-in for it, and what says that somebody has signed in.
AGENTS = {
    "claude": ("claude", "stub-claude.py", {}),
    "antigravity": ("agy", "stub-agy.py", {}),
    "codex": (
        "codex",
        "stub-codex-qwen-kimi.py",
        {".codex/auth.json": "{}", ".local/bin/codex-code-mode-host": ""},
    ),
    "qwen": (
        "qwen",
        "stub-codex-qwen-kimi.py",
        {".qwen/settings.json": json.dumps({"security": {"auth": {"selectedType": "openai"}}})},
    ),
    "kimi": ("kimi", "stub-codex-qwen-kimi.py", {".kimi-code/config.toml": KIMI_CONFIG}),
    "deepseek": ("dsh", "stub-codex-qwen-kimi.py", {".dsh/.env": "DEEPSEEK_API_KEY=sk-stub\n"}),
}


def stage(data: Path, folder_for: Callable[[str], Path]) -> None:
    for agent, (binary, stand_in, files) in AGENTS.items():
        folder = folder_for(agent)
        folder.mkdir(parents=True, exist_ok=True)
        shutil.copy(HERE / stand_in, folder / binary)
        (folder / binary).chmod(0o755)
        (data / f"home-{agent}").mkdir(parents=True, exist_ok=True)
        for name, text in files.items():
            path = data / f"home-{agent}" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)


if __name__ == "__main__":
    root = Path(sys.argv[1])
    stage(root, lambda agent: root / f"home-{agent}" / ".local" / "bin")
