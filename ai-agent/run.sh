#!/usr/bin/with-contenv bashio
# shellcheck shell=bash
set -e

# Options are read from the file the Supervisor writes rather than through
# bashio::config, which goes over the Supervisor API: a slow or unavailable API
# there yields empty strings, and an empty value would be acted on silently.
OPTIONS=/data/options.json

API_TOKEN="$(jq -r '.api_token // empty' "${OPTIONS}")"

# The token is substituted into nginx.conf with sed below, where '&' expands to
# the match and '|' or a backslash aborts the substitution. Rejecting anything
# outside a safe alphabet is the difference between a clear message here and a
# token that silently does not match, or an add-on that will not start.
if [ -n "${API_TOKEN}" ] && ! printf '%s' "${API_TOKEN}" | grep -qE '^[A-Za-z0-9_.~-]{16,}$'; then
    bashio::log.fatal "api_token must be at least 16 characters of A-Z a-z 0-9 . _ ~ -"
    bashio::log.fatal "Generate one with: python3 -c \"import secrets; print(secrets.token_urlsafe(48))\""
    exit 1
fi

# /data is the add-on's own persistent volume. It survives restarts and add-on
# updates, so the sign-ins, both CLIs and the installed skills stay put.
export HOME=/data/home
mkdir -p "${HOME}/.claude" /data/jobs

# Both CLIs live in ~/.local/bin on the persistent volume; the API downloads whichever
# is missing.
export PATH="${HOME}/.local/bin:${PATH}"

# A house's defaults for Claude Code: no artifacts, the terminal acts without asking,
# small workflows, and a conversation compacted at half the 1M window rather than near
# its end. Written only once, so later edits to the file are preserved.
if [ ! -f "${HOME}/.claude/settings.json" ]; then
    cat > "${HOME}/.claude/settings.json" <<'EOF'
{
  "permissions": {
    "defaultMode": "auto"
  },
  "enableArtifact": false,
  "workflowSizeGuideline": "small",
  "autoCompactWindow": 500000
}
EOF
fi

# Ingress traffic arrives from the Supervisor. Its address is resolved rather
# than hardcoded: a wrong literal would answer every ingress request with 403.
# `|| true` is load-bearing: getent exits 2 when the name is unknown, and bashio
# runs with `set -o pipefail`, so without it the add-on would die here silently.
SUPERVISOR_IP="$(getent hosts supervisor 2>/dev/null | awk '{print $1; exit}')" || true
if [ -n "${SUPERVISOR_IP}" ]; then
    ALLOW="allow ${SUPERVISOR_IP}; deny all;"
    bashio::log.info "Ingress restricted to the Supervisor at ${SUPERVISOR_IP}"
else
    # Fall back to the documented literal rather than to no restriction at all:
    # this port serves an unauthenticated root terminal, so failing open would
    # hand a shell to any co-resident add-on. The address is derived, not magic —
    # the Supervisor is always .2 of the 172.30.32.0/23 internal network.
    ALLOW="allow 172.30.32.2; deny all;"
    bashio::log.warning "Could not resolve 'supervisor'; assuming 172.30.32.2"
fi

# Loopback too, so the container's own HEALTHCHECK and any manual curl can reach
# the UI. Only in-container processes can use it.
ALLOW="allow 127.0.0.1; ${ALLOW}"

# The web UI talks to the API through nginx, which supplies the token so the
# browser never holds it.
sed -e "s|__API_TOKEN__|${API_TOKEN}|" \
    -e "s|__ALLOW__|${ALLOW}|" \
    /etc/nginx/nginx.conf.template > /etc/nginx/nginx.conf

# Anthropic documents this: Claude Code's native binary needs AVX, which pre-2013
# processors lack and which a hypervisor may not pass through to the guest. Without it
# the binary dies with a bare signal that tells nobody why. Antigravity is unaffected.
if [ "$(uname -m)" = "x86_64" ] && ! grep -qw avx /proc/cpuinfo 2>/dev/null; then
    bashio::log.error "This CPU reports no AVX support, so Claude Code cannot run here."
    bashio::log.error "On a virtual machine, set the guest CPU type to 'host' so AVX is passed through, then reboot it."
fi

if [ -z "${API_TOKEN}" ]; then
    bashio::log.warning "No api_token set: the API listens on localhost only and is reachable through the web UI, but not from other add-ons."
else
    bashio::log.info "API token set: the API also listens on port 7682 for other add-ons."
fi

python3 /api.py &
ttyd --port 7681 --interface 127.0.0.1 --base-path /terminal --writable /shell.sh &

bashio::log.info "Web UI on ingress"
exec nginx -g 'daemon off;'
