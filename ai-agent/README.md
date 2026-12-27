# AI Agent

Runs [Claude Code](https://code.claude.com/docs) and
[Google Antigravity](https://antigravity.google) side by side inside Home Assistant.

![The console](../docs/console.png)

- **A console** in the sidebar with a choice of agent at the top. Replies are streamed as
  they are written, with a queue, cancellation and your earlier conversations.
- **Both agents at once**: a turn of one never waits for the other.
- **An HTTP API**, so another add-on, an automation or a script on the LAN can send a
  prompt with input files to the agent it names, watch the turn, and download the results.
- **Kept apart**: each agent has its own Unix user, home, terminal and sign-in, and cannot
  open the other's files.
- **Skills**, installed once for both.
- **A guard on each plan's allowance**: a turn is refused when a window is already spent,
  frozen where it stands when it runs into the wall, and carries on once it resets.
- **Self-updating**, and **sign-ins kept alive**, in the add-on's own `/data`.
- **A terminal for each agent**, for signing in once and for working by hand.

No Home Assistant folder is mapped, and no other add-on needs filesystem access.

## Before you install

You need an account for each agent you want to use: a Claude Pro, Max, Team or Enterprise
plan, a Google account with Antigravity, or both. And 4 GB+ RAM.

Claude Code **requires the AVX instruction set**; Antigravity does not. Check the machine
that hosts Home Assistant:

```bash
grep -m1 -ow avx /proc/cpuinfo || echo "no AVX: Claude Code cannot run here"
```

On a virtual machine AVX may only be hidden by a generic guest CPU type, which is
fixable — see [DOCS.md](DOCS.md#hardware-requirements).

See [DOCS.md](DOCS.md) for installation, signing in, options and the API reference.
