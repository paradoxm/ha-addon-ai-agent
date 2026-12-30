# Home Assistant add-on: AI Agent

![Test coverage](https://img.shields.io/badge/coverage-98%25-brightgreen)

**Coding agents as a service for your home.** Claude Code, Antigravity, Codex, Qwen Code, Kimi
Code and DeepSeek run on your Home Assistant machine, and anything on your network can put them
to work through one HTTP API: another add-on, an automation, a voice assistant, a chat bot, an
n8n workflow, a script.

![A conversation in the console](docs/console.png)

## Why this one

- **One API for six agents.** Requests, statuses, results and errors have the same shape whoever
  answers. Change the agent with one word, or in the settings, and the caller stays as it is.
- **Made to build on.** Send files and get files back, carry a conversation on, read the reply as
  it is written, add a message to work under way, keep notes of your own between runs. Repeating
  a request whose answer was lost does not start it twice.
- **Your plan instead of a bill per request.** Each agent is its maker's own program, signed in
  with the account you have. An API key works too where the maker sells one. DeepSeek alone
  has no plan, and is paid by use.
- **It minds the allowance.** Work stops before the plan runs out and carries on when it resets,
  for the agents that say how much is left: Claude Code, Codex and Antigravity.
- **Agents are kept apart.** Each has its own Unix user, files and sign-in, and cannot open
  another's or the add-on's settings. An attack on a built image is part of the checks.
- **Easy to begin with.** Tick the agents you want, press *Sign in*, and talk to them in the
  sidebar, in English or Russian. They update themselves.

## Asking from your own service

Map port `7682` in the add-on's **Network** section and copy the token from its **Configuration**
tab. Then:

```bash
curl -s http://homeassistant.local:7682/jobs \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"agent": "claude", "prompt": "What is a good name for a robot vacuum?", "start": true}'
```

The answer has the job's `id`. Wait for the result with it:

```bash
curl -s "http://homeassistant.local:7682/jobs/$ID?wait=60" -H "Authorization: Bearer $TOKEN"
```

Leave `agent` out, and the default one answers. A question that needs no tools comes back sooner
with `"lean": true`. Everything else is in the [API reference](ai-agent/DOCS.md#api).

The API is local. The agents are not: they send what you ask, and what they read for it, to the
company whose model answers.

## Install

[![Add the repository to my Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fparadoxm%2Fha-addon-ai-agent)

Or by hand: **Settings → Add-ons → Add-on Store → ⋮ → Repositories**, add
`https://github.com/paradoxm/ha-addon-ai-agent`. Then install *AI Agent*, start it and open its
page, which asks which agents you want.

![Choosing the agents](docs/agents.png)

It takes 4 GB of memory or more, an x86-64 or ARM64 machine, and an account or a key for each
agent. Claude Code also needs a processor with AVX:
[how to check](ai-agent/DOCS.md#hardware-requirements).

## Before you give it to others

An agent can run commands inside the add-on and has the internet. Anybody with a login to your
Home Assistant can open its page, not only administrators. Read
[Security](ai-agent/DOCS.md#security) first.

## More

[Manual and API](ai-agent/DOCS.md) · [What changed](ai-agent/CHANGELOG.md) ·
[Working on it](tools/README.md)

Unofficial, and not affiliated with the makers of any of these agents.
