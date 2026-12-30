#!/usr/bin/env bash
# The shell of one agent's terminal. run.sh starts it as that agent's user, with HOME set and
# the command that signs in as SIGN_IN. The argument comes from the address of the page, so
# from anybody who can open a terminal here: it may only be the one word.

# The CLI is installed here by the add-on.
export PATH="${HOME}/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

# The add-on updates these itself, and never under a running turn.
export AGY_CLI_DISABLE_AUTO_UPDATE=true KIMI_CODE_NO_AUTO_UPDATE=1

umask 077
cd "${HOME}" || exit 1
if [ "${1:-}" = sign-in ]; then
    if command -v "${SIGN_IN%% *}" > /dev/null; then
        echo "\$ ${SIGN_IN}"
        # Its words are to be split: it is a command with its arguments.
        # shellcheck disable=SC2086
        ${SIGN_IN}
    else
        echo "This agent is still being downloaded. Close this tab and try again in a minute."
    fi
    echo
fi
exec bash
