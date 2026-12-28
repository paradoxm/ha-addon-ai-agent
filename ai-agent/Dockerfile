# Pinned rather than :trixie so a base image bump cannot change the build under us.
# Since Supervisor 2026.04.0 no BUILD_FROM argument is provided, so the base image
# must be named here directly. This tag is a multi-arch manifest (amd64, arm64).
# Debian and not Alpine: Antigravity's CLI is built against glibc only.
FROM ghcr.io/home-assistant/base-debian:trixie-2026.11.1

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

# bash, curl and jq come from the base image. nginx fronts the ingress UI, python3
# runs the API and any scripts a skill ships.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        git \
        nginx-light \
        python3 \
        ripgrep \
    && rm -rf /var/lib/apt/lists/*

# ttyd serves the terminal. Debian trixie does not package it, so this is the project's
# own static build, checked against the checksums published with the release.
RUN case "$(uname -m)" in \
        x86_64) sum=8a217c968aba172e0dbf3f34447218dc015bc4d5e59bf51db2f2cd12b7be4f55 ;; \
        aarch64) sum=b38acadd89d1d396a0f5649aa52c539edbad07f4bc7348b27b4f4b7219dd4165 ;; \
        *) echo "unsupported machine: $(uname -m)" >&2; exit 1 ;; \
    esac \
    && curl -fsSL -o /usr/local/bin/ttyd \
        "https://github.com/tsl0922/ttyd/releases/download/1.7.7/ttyd.$(uname -m)" \
    && echo "${sum}  /usr/local/bin/ttyd" | sha256sum -c - \
    && chmod 0755 /usr/local/bin/ttyd

# Neither agent is in the image: the add-on downloads both into /data at first start,
# where their updates have to live anyway.

# A user for each agent, so that neither can open the other's files. Fixed ids, because
# what they own outlives the image.
RUN for agent in claude:2001 antigravity:2002; do \
        groupadd --gid "${agent#*:}" "agent-${agent%:*}" \
        && useradd --uid "${agent#*:}" --gid "${agent#*:}" --shell /bin/bash \
            --no-create-home --home-dir "/data/home-${agent%:*}" "agent-${agent%:*}" \
        || exit 1; \
    done

COPY nginx.conf /etc/nginx/nginx.conf.template
COPY www /www
COPY api.py common.py agents.py agent_claude.py agent_antigravity.py ready.py make_token.py run.sh shell.sh /
# Claude Code reads these before anything a user or a project says.
COPY claude-code /etc/claude-code
RUN chmod a+x /run.sh /shell.sh

# Supervisor maps an unhealthy container to a restart when the add-on's Watchdog
# option is on, and since the `watchdog:` URL in config.yaml became obsolete this is
# the whole of it. So the first request goes through nginx rather than straight at the
# API: the same thing the Supervisor used to probe from outside, proving nginx and the
# API together, where either dying alone would leave the container looking alive.
# /ping is the token-free liveness route; nginx adds the token for everything else.
# The rest covers the two terminals, which nothing else would notice.
HEALTHCHECK --interval=30s --timeout=5s --start-period=45s --retries=3 \
    CMD curl -fsS -o /dev/null http://127.0.0.1:8099/api/ping \
        && curl -fsS -o /dev/null --unix-socket /run/terminals/claude.sock \
            http://localhost/terminal/claude/ \
        && curl -fsS -o /dev/null --unix-socket /run/terminals/antigravity.sock \
            http://localhost/terminal/antigravity/

# No LABEL block on purpose: Supervisor passes io.hass.name/description/url/arch
# and io.hass.version from config.yaml as build-time --label arguments, which win
# over anything set here. A duplicate version in this file could only ever drift
# out of date.

CMD [ "/run.sh" ]
