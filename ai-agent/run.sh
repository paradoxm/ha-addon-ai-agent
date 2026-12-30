#!/usr/bin/with-contenv bashio
# shellcheck shell=bash
set -e

# Options are read from the file the Supervisor writes rather than through
# bashio::config, which goes over the Supervisor API: a slow or unavailable API
# there yields empty strings, and an empty value would be acted on silently.
OPTIONS=/data/options.json

# Options from before they had sections. Without the Supervisor there are none to move.
if [ -n "${SUPERVISOR_TOKEN:-}" ]; then
    if ! moved="$(python3 /move_options.py)"; then
        bashio::log.warning "Could not look for options saved by an older version; those are not used."
    elif [ -n "${moved}" ]; then
        bashio::log.info "Moved the options of an older version into the sections they are in now."
    fi
fi

API_TOKEN="$(jq -r '.api_token // empty' "${OPTIONS}")"

# The first start, or somebody emptied the field to have a new one. Without the Supervisor
# there is nowhere to show it, and the add-on starts as it always did without a token.
if [ -z "${API_TOKEN}" ] && [ -n "${SUPERVISOR_TOKEN:-}" ]; then
    if API_TOKEN="$(python3 /make_token.py)"; then
        bashio::log.info "Made an API token: it is in the add-on's Configuration tab."
    else
        API_TOKEN=""
        bashio::log.warning "Could not save a new API token in the add-on's configuration."
    fi
fi

# The token is substituted into nginx.conf with sed below, where '&' expands to
# the match and '|' or a backslash aborts the substitution. Rejecting anything
# outside a safe alphabet is the difference between a clear message here and a
# token that silently does not match, or an add-on that will not start.
if [ -n "${API_TOKEN}" ] && ! printf '%s' "${API_TOKEN}" | grep -qE '^[A-Za-z0-9_.~-]{16,}$'; then
    bashio::log.fatal "api_token must be at least 16 characters of A-Z a-z 0-9 . _ ~ -"
    bashio::log.fatal "Or empty the field and start again: the add-on makes one itself."
    exit 1
fi

# The API and nginx always share a token, whatever the options say: the agents run on this
# very machine, and an open door on localhost would be open to each of them.
UI_TOKEN="${API_TOKEN:-$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')}"

# Ingress traffic arrives from the Supervisor. Its addresses are resolved rather than
# hardcoded: a wrong literal would answer every ingress request with 403. All of them are
# let in, because `getent hosts` alone names only the IPv6 one where there are both, and
# ingress comes over IPv4.
# `|| true` is load-bearing: getent exits 2 when the name is unknown, and bashio
# runs with `set -o pipefail`, so without it the add-on would die here silently.
SUPERVISOR_IPS="$({
    getent ahostsv4 supervisor
    getent ahostsv6 supervisor
    getent hosts supervisor
} 2>/dev/null | awk '$1 !~ /^::ffff:/ && !seen[$1]++ {print $1}')" || true
if ! grep -qF . <<< "${SUPERVISOR_IPS}"; then
    # Fall back to the documented literal rather than to no restriction at all:
    # this port serves terminals that ask for no password, so failing open would
    # hand a shell to any co-resident add-on. The address is derived, not magic —
    # the Supervisor is always .2 of the 172.30.32.0/23 internal network.
    SUPERVISOR_IPS="172.30.32.2 ${SUPERVISOR_IPS}"
    bashio::log.warning "Could not resolve an IPv4 address of 'supervisor'; assuming 172.30.32.2"
fi
ALLOW=""
for address in ${SUPERVISOR_IPS}; do
    ALLOW+="allow ${address}; "
done
ALLOW+="deny all;"
bashio::log.info "Ingress restricted to the Supervisor: ${ALLOW}"

# The web UI talks to the API through nginx, which supplies the token so the
# browser never holds it.
install -m 0600 /dev/null /etc/nginx/nginx.conf
sed -e "s|__API_TOKEN__|${UI_TOKEN}|" \
    -e "s|__ALLOW__|${ALLOW}|" \
    /etc/nginx/nginx.conf.template > /etc/nginx/nginx.conf

# Anthropic documents this: Claude Code's native binary needs AVX, which pre-2013
# processors lack and which a hypervisor may not pass through to the guest. Without it
# the binary dies with a bare signal that tells nobody why. DeepSeek is run by the same binary.
if [ "$(uname -m)" = "x86_64" ] && ! grep -qw avx /proc/cpuinfo 2>/dev/null; then
    bashio::log.error "This CPU reports no AVX support, so Claude Code and DeepSeek cannot run here."
    bashio::log.error "On a virtual machine, set the guest CPU type to 'host' so AVX is passed through, then reboot it."
fi

if [ -z "${API_TOKEN}" ]; then
    bashio::log.warning "No api_token set: the API listens on localhost only and is reachable through the web UI, but not from other add-ons."
else
    bashio::log.info "API token set: the API also listens on port 7682 for other add-ons."
fi

ADDON_INTERNAL_TOKEN="${UI_TOKEN}" python3 /api.py &

# A terminal for each agent, as that agent's own user and with none of this environment.
install -d -m 0750 -o root -g www-data /run/terminals
while IFS=$'\t' read -r agent sign_in; do
    # --url-arg is for the Sign in button, whose address asks for that one command; shell.sh
    # looks at what it is given.
    ttyd --debug 3 --url-arg --interface "/run/terminals/${agent}.sock" --socket-owner www-data:www-data \
        --base-path "/terminal/${agent}" --writable \
        setpriv --reuid "agent-${agent}" --regid "agent-${agent}" --clear-groups --no-new-privs \
        env -i TERM=xterm-256color TZ="${TZ:-UTC}" LANG="${LANG:-C.UTF-8}" \
        USER="agent-${agent}" LOGNAME="agent-${agent}" HOME="/data/home-${agent}" \
        TMPDIR="/run/agent-${agent}" SIGN_IN="${sign_in}" /shell.sh < /dev/null &
done < <(python3 /agents.py)

bashio::log.info "Web UI on ingress"
exec nginx -g 'daemon off;'
