"""DeepSeek: Claude Code talking to DeepSeek's address instead of Anthropic's.

That is how DeepSeek itself documents it, their own CLI being an early preview. So this is a
second copy of agent_claude with a user, a home and conversations of its own, and here is only
what differs. Another service that speaks Anthropic's API would be a copy of this file.
"""

import importlib.util
from pathlib import Path
from typing import Any

import agent_claude
from agent_defaults import keep_the_sign_in_warm, must_be_signed_in, read_windows
from common import NO_MODEL, OPTIONS, SETTINGS_LOCK, ApiError, read_object, write_json


def another_claude(whose: str) -> Any:
    spec: Any = importlib.util.spec_from_file_location(f"claude_for_{whose}", agent_claude.__file__)
    module: Any = importlib.util.module_from_spec(spec)
    module.WHOSE = whose
    spec.loader.exec_module(module)
    return module


cli = another_claude("deepseek")
HINTS = {"sign_in": "deepseek-login", "mcp_add": "claude mcp add", "memory": "CLAUDE.md"}
# Written by deepseek-login, and read by Claude Code itself through `apiKeyHelper`: so the key is
# on no command line and in no environment, and a new one works from the next request on.
KEY_PATH: Path = cli.HOME / ".deepseek-key"
# Claude Code's own names for a small and a large model, which ENVIRONMENT points at these.
MODELS = {"deepseek-flash": "sonnet", "deepseek-v4-pro": "opus"}
ENVIRONMENT = {
    "ANTHROPIC_BASE_URL": "https://api.deepseek.com/anthropic",
    # [1m] tells Claude Code how large the window is, and is not sent.
    "ANTHROPIC_MODEL": "deepseek-flash[1m]",
    "ANTHROPIC_DEFAULT_OPUS_MODEL": "deepseek-v4-pro[1m]",
    "ANTHROPIC_DEFAULT_SONNET_MODEL": "deepseek-flash[1m]",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL": "deepseek-flash",
    "CLAUDE_CODE_SUBAGENT_MODEL": "deepseek-flash",
    "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "786432",
}
claude_prepare, claude_turn = cli.prepare, cli.turn


def signed_in(force: bool = False) -> bool:
    return KEY_PATH.is_file()


def prepare() -> None:
    """Where the requests go is put back at every start; the rest of the file is the user's."""
    first = not cli.SETTINGS_PATH.exists()
    claude_prepare()
    with SETTINGS_LOCK:
        try:
            settings = read_object(cli.SETTINGS_PATH)
        except ApiError as exc:
            print(f"[api] DeepSeek's settings left as they are: {exc.message}", flush=True)
            return
        if first:
            settings["permissions"] = {"defaultMode": "acceptEdits"}
        env = settings.get("env")
        settings["env"] = {**(env if isinstance(env, dict) else {}), **ENVIRONMENT}
        settings["apiKeyHelper"] = f"cat {KEY_PATH}"
        write_json(cli.SETTINGS_PATH, settings)


def models() -> list[str]:
    return [NO_MODEL, *MODELS]


def check_job(job: dict) -> None:
    model = job.get("model") or NO_MODEL
    if model not in models():
        raise ApiError(400, f"{cli.NAME} has no model {model!r}; it has {', '.join(models())}")
    must_be_signed_in(cli.NAME, HINTS, signed_in())


def turn(job: dict, workdir: Path, resume: str | None) -> tuple[list, str]:
    model = job.get("model") or NO_MODEL
    return claude_turn({**job, "model": MODELS.get(model, model)}, workdir, resume)


cli.NAME = "DeepSeek"
cli.ABOUT = "DeepSeek's models, run by Claude Code. An API key, paid by use."
cli.HINTS = HINTS
# In `auto` a model of Anthropic's judges each step, and there is none here.
cli.PERMISSION_MODES = tuple(mode for mode in cli.PERMISSION_MODES if mode != "auto")
cli.DEFAULT_MODEL = str(OPTIONS.get("deepseek_model") or NO_MODEL)
cli.DEFAULT_EFFORT = str(OPTIONS.get("deepseek_effort") or "")
cli.DEFAULT_PERMISSION_MODE = str(OPTIONS.get("deepseek_permission_mode") or "manual")
for own in (signed_in, prepare, models, check_job, turn, read_windows, keep_the_sign_in_warm):
    setattr(cli, own.__name__, own)
