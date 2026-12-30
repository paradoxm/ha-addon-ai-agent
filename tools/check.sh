#!/usr/bin/env bash
# Everything to run before a push, in about three minutes: linters, tests, a scan for
# credentials, the image, and an attack on it as each agent. Stops at the first failure.
#
#     tools/check.sh
#
# Needs Docker, Node and: python3 -m pip install ruff==0.16.3 mypy==2.3.0 pytest pytest-cov
set -euo pipefail
cd "$(dirname "$0")/.."
image="ai-agent-addon:check"

step() { printf '\n== %s\n' "$1"; }

step "ruff, mypy"
python3 -m ruff check .
python3 -m ruff format --check .
python3 -m mypy ai-agent/api.py ai-agent/make_token.py ai-agent/move_options.py tools/*.py --ignore-missing-imports

step "shellcheck, hadolint"
docker run --rm -v "${PWD}:/mnt:ro" koalaman/shellcheck:stable \
    ai-agent/run.sh ai-agent/shell.sh ai-agent/deepseek-login ai-agent/deepseek-install tools/check.sh tools/check-isolation.sh
docker run --rm -i hadolint/hadolint hadolint --failure-threshold error - < ai-agent/Dockerfile

step "interface"
[ -d node_modules ] || npm ci
npm run --silent lint
npm run --silent coverage > /tmp/ai-agent-console.txt 2>&1 || failed=1
grep -E '^(not ok|# (pass|fail|all files))' /tmp/ai-agent-console.txt
[ -z "${failed:-}" ]

step "server"
python3 -m pytest tests -q --cov=ai-agent --cov-report=term --cov-fail-under=98
server="$(python3 -m coverage report --format=total)"
console="$(sed -nE 's/^# all files *\| *([0-9]+).*/\1/p' /tmp/ai-agent-console.txt)"
lowest=$((server < console ? server : console))
grep -q "coverage-${lowest}%25" README.md \
    || { echo "The badge in README.md has to say coverage-${lowest}%25"; exit 1; }

step "credentials"
# Every commit and whatever is not committed yet: a token removed later was still published.
docker run --rm -v "${PWD}:/repo:ro" zricethezav/gitleaks:latest git /repo --redact --no-banner
git diff HEAD | docker run --rm -i zricethezav/gitleaks:latest stdin --redact --no-banner

step "image"
docker build -q -t "${image}" ai-agent
tools/check-isolation.sh "${image}"
docker run --rm --network none --add-host supervisor:127.0.0.1 -e SUPERVISOR_TOKEN=stand-in \
    -v "${PWD}/tools/first_start_probe.py:/probe.py:ro" "${image}" python3 /probe.py

printf '\nAll checks passed.\n'
