# AI Agent

Runs [Claude Code](https://code.claude.com/docs), [Google Antigravity](https://antigravity.google),
[Codex](https://github.com/openai/codex), [Qwen Code](https://github.com/QwenLM/qwen-code),
[Kimi Code](https://www.kimi.com/code) and [DeepSeek](https://www.deepseek.com) side by side inside
Home Assistant.

![The console](../docs/console.png)

- **A console** in the sidebar with a choice of agent at the top. Replies are streamed as
  they are written, with a queue, cancellation and your earlier conversations.
- **The agents you want**: tick them in the console, and each is downloaded and offers to sign
  you in. No restart.
- **All at once**: a turn of one never waits for another.
- **An HTTP API**, so another add-on, an automation or a script on the LAN can send a
  prompt with input files to the agent it names, watch the turn, and download the results.
- **Kept apart**: each agent has its own Unix user, home, terminal and sign-in, and cannot
  open another's files.
- **Skills**, installed once for all of them.
- **A guard on the plan's allowance**, for Claude Code, Codex and Antigravity: a turn is refused
  when a window is already spent, frozen where it stands when it runs into the wall, and carries
  on once it resets.
- **Self-updating**, and **sign-ins kept alive**, in the add-on's own `/data`.
- **A terminal for each agent**, for signing in once and for working by hand.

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
