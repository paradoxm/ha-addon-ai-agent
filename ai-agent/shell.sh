#!/usr/bin/env bash
# Interactive shell handed to ttyd. Keeps HOME on the persistent volume so that
# `claude` and `agy` find their sign-ins and the installed skills.
export HOME=/data/home
export TERM=xterm-256color

# Both CLIs are installed here by the add-on.
export PATH="${HOME}/.local/bin:${PATH}"

# The add-on updates agy itself, and never under a running turn.
export AGY_CLI_DISABLE_AUTO_UPDATE=true

cd "${HOME}" || exit 1
exec bash
