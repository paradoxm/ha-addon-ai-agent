# AI Agent

**Coding agents as a service for your home.** [Claude Code](https://code.claude.com/docs),
[Google Antigravity](https://antigravity.google), [Codex](https://github.com/openai/codex),
[Qwen Code](https://github.com/QwenLM/qwen-code), [Kimi Code](https://www.kimi.com/code) and
[DeepSeek](https://www.deepseek.com) run on your Home Assistant machine, and other add-ons,
automations and services on your network can put them to work through one HTTP API.

- **One API for all of them.** Requests, results and errors have the same shape whoever answers,
  so a caller stays as it is when you change the agent. It takes files, conversations and
  messages to work under way.
- **Your plan instead of a bill per request**: each agent is its maker's own program, signed in
  with the account you have. DeepSeek is the exception, with an API key only.
- **The agents you want**: tick them, and each is downloaded and offers to sign you in.
- **A console** in the sidebar, with streamed replies, a queue and your earlier conversations.
- **All at once**: a turn of one never waits for another.
- **Kept apart**: each agent has its own Unix user, home, terminal and sign-in, and cannot
  open another's files.
- **A guard on the plan's allowance**, for Claude Code, Codex and Antigravity: work stops before
  the plan runs out and carries on once it resets.
- **Skills**, installed once for all of them.
- **Self-updating**, and everything is kept in the add-on's own `/data`.

No Home Assistant folder is mapped, and no other add-on needs filesystem access.

## Before you install

You need an account or an API key for each agent you want to use; [DOCS.md](DOCS.md) lists what
each one takes. And 4 GB+ RAM.

Claude Code and DeepSeek **require the AVX instruction set**; the others do not. Check the machine
that hosts Home Assistant:

```bash
grep -m1 -ow avx /proc/cpuinfo || echo "no AVX: Claude Code and DeepSeek cannot run here"
```

On a virtual machine AVX may only be hidden by a generic guest CPU type, which is
fixable — see [DOCS.md](DOCS.md#hardware-requirements).

See [DOCS.md](DOCS.md) for installation, signing in, options and the API reference.
