#!/usr/bin/env bash
# Tries, in a running container and as each agent's own user, to reach what belongs to the
# other agent or to the add-on. The CLIs are the stand-ins, so no account is needed.
#
#     tools/check-isolation.sh <image>
#
# The container is left stopped, for a look at its log; it is replaced by nothing here.
set -euo pipefail

image="${1:?usage: tools/check-isolation.sh <image>}"
here="$(cd "$(dirname "$0")" && pwd)"
name="ai-agent-isolation-$$"

# Requests through the published port come from the bridge's own address, so calling that
# the Supervisor lets this script in the way ingress is let in, and nobody inside.
gateway="$(docker network inspect bridge -f '{{(index .IPAM.Config 0).Gateway}}')"
docker create --name "${name}" --add-host "supervisor:${gateway}" \
    --add-host supervisor:fd0c:ac1e:2100::3 -p 127.0.0.1::8099 "${image}" > /dev/null
trap 'docker stop -t 2 "${name}" > /dev/null' EXIT

stage="$(mktemp -d)"
mkdir -p "${stage}/data/home-claude/.local/bin" "${stage}/data/home-antigravity/.local/bin"
echo '{"auto_update": false, "guard_limits": false}' > "${stage}/data/options.json"
install -m 0755 "${here}/stub-claude.py" "${stage}/data/home-claude/.local/bin/claude"
install -m 0755 "${here}/stub-agy.py" "${stage}/data/home-antigravity/.local/bin/agy"
docker cp -q "${stage}/data" "${name}:/"
docker cp -q "${here}/isolation_probe.py" "${name}:/isolation_probe.py"

docker start "${name}" > /dev/null
for _ in $(seq 60); do
    docker exec "${name}" curl -fsS -o /dev/null http://127.0.0.1:8099/api/ping 2> /dev/null && break
    sleep 0.5
done
web="http://$(docker port "${name}" 8099/tcp | head -1)"
for path in / /api/health /terminal/claude/ /terminal/antigravity/; do
    curl -fsS -o /dev/null "${web}${path}" || { echo "FAIL ingress: ${path}"; exit 1; }
    echo "ok   ingress: ${path}"
done
# The Supervisor has both kinds of address, and getent on its own may name only one.
rules="$(docker exec "${name}" grep -oE '(allow|deny) [^;]+;' /etc/nginx/nginx.conf | tr '\n' ' ')"
for rule in "allow ${gateway};" "allow fd0c:ac1e:2100::3;" "deny all;"; do
    [[ "${rules}" == *"${rule}"* ]] || { echo "FAIL ingress: no '${rule}' in ${rules}"; exit 1; }
done
stranger="$(docker exec "${name}" curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8099/)"
[ "${stranger}" = 403 ] || { echo "FAIL ingress: anybody else gets ${stranger}"; exit 1; }
echo "ok   ingress: both addresses of the Supervisor, and nobody else"
docker exec "${name}" python3 -I /isolation_probe.py || { docker logs --tail 30 "${name}"; exit 1; }
