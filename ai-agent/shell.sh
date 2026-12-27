#!/usr/bin/env bash
# The shell of one agent's terminal. run.sh starts it as that agent's user, with HOME set.

# The CLI is installed here by the add-on.
export PATH="${HOME}/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

# The add-on updates agy itself, and never under a running turn.
export AGY_CLI_DISABLE_AUTO_UPDATE=true

umask 077
cd "${HOME}" || exit 1
exec bash
