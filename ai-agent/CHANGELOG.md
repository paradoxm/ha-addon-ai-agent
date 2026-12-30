# Changelog

## 2.3.2

- Changing the agent while its file, limits, skills or MCP servers were still on their way could
  show them for the other agent, and **Save** then wrote one agent's file over the other's.
- An open tab of the settings follows the change of agent.
- The balance of DeepSeek is there as soon as you sign in, and not minutes later.
- Antigravity, switched on but not signed in, is no longer asked about it twice a minute.

## 2.3.1

- Nothing new to see: the same add-on in less code.

## 2.3.0

- **Settings → Usage** shows what is left on the balance of DeepSeek, topped up and given, and
  `GET /usage?agent=deepseek` has it as `balance`.

## 2.2.3

- A job of its own given to Antigravity always works in its own folder: it could be handed a
  process that was waiting in the chat's, and then neither found its files nor returned any.
- The first message of another program, a voice assistant's say, no longer appears in an empty
  console, where Esc would have stopped it.
- A program started ahead that ends at once is no longer started again without a pause.
- Stopping the first reply of a new chat keeps the conversation: the next message carries it on.
- Deleting a conversation of Claude Code also deletes what its subagents said.
- The jobs of an agent that is switched off can be listed by its name.

## 2.2.2

- The allowance of Codex on a free plan is for 30 days, and is called so, not *This week*.

## 2.2.1

- Claude Code on an API key can be written to in the console again: since 2.1.1 there was only
  *Sign in*.
- A download of DeepSeek that takes too long no longer leaves what it had on the disk.
- An update that fails at once can be tried again without reloading the page.
- `/skill` sent to Codex, Kimi Code or DeepSeek is shown once, and for the last two as it was
  written.
- Switching an MCP server of Codex can no longer break its `config.toml`, and a mistake in the
  `mcp.json` of Kimi Code or DeepSeek is named instead of leaving them without servers.
- Kimi Code, Qwen Code and DeepSeek refuse a tool they do not have, as the others did, and Qwen
  Code a model its settings do not name.
- A long list of conversations opens faster.

## 2.2.0

- **DeepSeek can be signed in to with an account**, and not only with an API key: *Sign in* asks
  which. Open the link, allow it, and paste back the address the browser ends up at. It is paid
  from the same balance as a key; DeepSeek sells no plan.

## 2.1.1

- While an agent is being downloaded, the top of the page says so, and moves. It used to say in
  red that nobody was signed in, when there was nothing to sign in to yet.
- Until somebody signs in, *Sign in* stands where *Send* does, instead of a message above the
  conversation.

## 2.1.0

- **DeepSeek is run by its maker's own program, DeepSeek Harness**, and no longer by a copy of
  Claude Code. It needs no AVX, and about 700 MB of disk. Press *Sign in* once more: it takes the
  same API key. Conversations held with DeepSeek before are not carried over.
- The permission mode of DeepSeek is a new option, `deepseek_access`: `danger-full-access`, as for
  Codex, or `read-only`. What `deepseek_permission_mode` said no longer counts.
- The log of each conversation, which the Harness sends to DeepSeek unless told not to, is not sent.

## 2.0.4

- Fixed: Codex answered, but could run no command with its newer models: a second program it
  needs was not downloaded. It is fetched by itself after this update.

## 2.0.3

- The last item in the list of agents is *Set up agents…*: it switches them off as well as on.

## 2.0.2

- Fixed: Qwen Code could not be downloaded on some networks ("Standalone archive not found").
- Fixed: a message about a lost connection stayed in *Settings → Agents* after it was back, and
  an installer's error was shown with the codes of its colours.
- Scroll bars are dark, like the rest of the console.

## 2.0.1

- The lists of agents, models, efforts and modes look like the rest of the console, with each
  agent's own colour. A browser that cannot do that shows its usual list, as before.

## 2.0.0

- **Four more agents: Codex, Qwen Code, Kimi Code and DeepSeek.** DeepSeek's models are run by a
  copy of Claude Code that knows nothing of your Claude account.
- **You choose which agents to have**, in *Settings → Agents*. One you tick is downloaded at once,
  without a restart. A new add-on begins with Claude Code and asks about the others; one that is
  already installed keeps Claude Code and Antigravity.
- **A Sign in button** wherever somebody still has to sign in. It opens the terminal with the
  command already running.
- **The configuration page is in sections**, one for each agent. What you had set is moved there at
  the first start.
- Fixed: the default agent of a new add-on is Claude Code, the one it is installed with.

For programs that use the API:

- `GET /agents` and `PUT /agents` list the agents and switch them on and off.
- A request for an agent that is off is refused with `409` and the code `agent_off`. `agents` in
  `GET /health` names only those that are on. `default_effort` is `null` for an agent without efforts.
- `GET /settings` answers `404` for an agent that has no settings file, and `POST /chat/compact`
  `400` for one that has no such command.

## 1.8.0

- The console and the add-on's configuration page are in Russian when Home Assistant is. The
  console follows the language of your Home Assistant profile; opened on its own, the browser's.
  Other languages get English, as before.
- Error texts that come from the server or from the agents themselves stay in English.

## 1.7.1

In the console:

- Fixed: when the server refused to save *Permissions*, the page said "Valid JSON" as if it had.
- Fixed: *Permissions* kept showing the file as first read, and saving put that old copy back.
- Fixed: *New chat* did nothing while the first answer of a new conversation was being written.
- Fixed: a message the agent had not read yet disappeared when the turn was stopped.
- Fixed: pressing Enter twice sent the message twice, and text typed while sending was lost.
- Fixed: a skill that is a link could not be deleted.

For programs that use the API:

- Fixed: a new conversation could be carried on beside its own first turn; now it waits.
- Fixed: a job that ended in the moment it was being stopped could turn from `done` to `failed`.
- A job for Claude Code is refused with `not_installed` until it is installed, as for Antigravity,
  and a failed job says `not_installed` or `not_signed_in` in its own `code`.

## 1.7.0

- **The API token makes itself.** At a start without one the add-on makes a token and saves it
  in its configuration, now as the first field, ready to be copied. Before, you had to invent
  one. Empty the field and restart for a new one. A token you have set stays as it is.
- An add-on that ran without a token gets one too, so other add-ons that know it can use the API.
  Your network still cannot, until you map port 7682.

## 1.6.1

- A `lean` job that names its `tools` can be told more while it runs, like any other.

## 1.6.0

- **Say more to an agent that is already working.** A message sent in the console while Claude
  Code answers is read in that same turn, after the tool call under way, as in the terminal.
  Antigravity cannot do that, so there it still waits for the next turn.
- `POST /jobs/<id>/messages` does the same for a program. What is accepted is answered: `result`
  is the reply after the last message, however late it came.
- **Changed: `POST /chat` without a `source` may return the job already running**, when the
  message joined it.
- Files can be uploaded to a job until it ends, not only before it starts.
- `partial` holds what was said since the last message the agent read.

## 1.5.1

- Fixed: after the first install the console said "Updated null → …".

## 1.5.0

For programs that use the API:

- **Changed: a field a job does not have is refused with `400`** and named, and `start` and
  `chat` must be `true` or `false`. A misspelt field used to be ignored.
- `GET /jobs/<id>?wait=60` answers as soon as the job ends, so nobody has to ask over and over.
- `request_id` in a job makes it safe to send again: the same one never starts a second job.
- A job that was stopped says `cancelled: true`; its `status` is `failed`, as before.
- A refusal a program can act on has a `code`: `limits`, `not_installed` or `not_signed_in`.
  `limits` also says `window` and `resets_at`, and sends `Retry-After`.
- `GET /jobs` takes `status`, `source`, `agent` and `limit`; `GET /chat/sessions` takes `agent`.

In the console:

- Fixed: text typed in *Memory* or *Config* was lost on switching tabs or closing Settings.
- Fixed: an error in Settings or in the history was shown behind the window, and stayed on the
  page after the next thing had worked.
- Fixed: on a phone the reason a turn had failed could be out of sight.
- Fixed: a running turn no longer drops the selected text and the keyboard's place every second.
- Deleting a conversation asks in words, has a larger button on a phone, and a double tap does
  not count as the answer. The *Skills* tab says that deleting a skill deletes it from both agents.
- The keyboard stays inside an open window, and *reduce motion* now stops every animation.

## 1.4.2

- Shorter code in the server and the console; nothing works differently.

## 1.4.1

- Fixed: a typo in Claude Code's `settings.json` could cost the whole file, and one in
  Antigravity's quietly dropped its rules. Now the file is left alone, the console says what
  is wrong with it, and Antigravity refuses the turn.
- Fixed: a skill could be lost when its update failed, and two installs at once spoiled
  each other.
- Fixed: two MCP servers switched at the same time could lose the settings of one.
- Fixed: the console was stuck on a conversation its agent had already deleted; the next
  message now starts a new one.
- Fixed: a request without the token slowed down the next answers.
- Fixed: a note deleted while it was being patched could come back.
- The list of MCP servers no longer shows a server's options, which may hold a key.

## 1.4.0

- **Conversations opened by other programs are deleted thirty days after their last turn**,
  with either agent. Those of the console are left alone. Claude Code already did this by
  itself; Antigravity's stayed for good.

## 1.3.0

- **Changed: `POST /chat/rename` answers `200` with the title for both agents**, at once and
  without spending a turn. For Claude Code it used to be `201` with a job.
- A short question no longer waits several seconds for the limits to be read first.
- Fixed: two turns could write one conversation at the same time — a message sent right
  after *Compact*, or a caller resuming the conversation the console was in.
- Fixed: a queued message went to whichever conversation was open when its turn came.
- Fixed: after one failed request the console stopped following the reply.
- Fixed: *remove* on a queued message did nothing, and the message still ran.
- Fixed: a turn cancelled just before its CLI started ran to the end anyway.
- Fixed: a very long prompt could hide the CLI's own error, or outlast the timeout.
- Fixed: a turn let past the limit by hand could be frozen again after a pause.
- Antigravity that is still being installed says so, instead of asking for a sign-in.
- A turn of one agent no longer rules out an update of the other in *Settings*.

## 1.2.1

- Fixed: the limits went on saying "not signed in" for up to three minutes after signing in.

## 1.2.0

- **Changed: Antigravity runs commands only if you allow it**, with the new option
  `antigravity_allow_commands`, off by default. Skills that run scripts need it.
- Claude Code may search the web without asking, as Antigravity may.
- Antigravity's jobs report the size of the conversation in `context.used`; `window` is `null`,
  because its CLI does not say.
- `/compact` sent as a prompt compacts the conversation with either agent.
- A job created and never started is removed after a day.
- Fixed: a request sent right after changing settings could be answered under the old ones.

## 1.1.1

- Fixed: the panel answered `403 Forbidden` where the Supervisor has an IPv6 address as well
  as an IPv4 one.

## 1.1.0

- **Antigravity answers by default**, with `gemini-helium` at `low` effort. To have Claude Code
  answer requests that name no agent, set `default_agent`.
- **Antigravity is started before it is asked**, so a short answer does not wait for its CLI
  to load. `ready_processes` says how many to keep.
- **A model or effort the agent does not have is refused at once**, and so is a request to an
  Antigravity nobody has signed in to.

## 1.0.0

First version. Grown out of
[ha-addon-claude-code](https://github.com/paradoxm/ha-addon-claude-code), which it does
not touch: the two add-ons can be installed side by side.

- **Two agents, Claude Code and Google Antigravity**, both downloaded at first start,
  working at the same time, each with its own sign-in, conversations, limits and updates.
- **The console switches between them** from the name at the top of the page, and shows
  only what the chosen agent has: a five-hour and a weekly limit for Claude Code, a weekly
  one for Antigravity.
- **The API takes `agent`**, `claude` or `antigravity`; without it `default_agent` answers.
- **Both sign-ins are kept alive** while nobody uses them.
- **The two are kept apart**: each runs as its own Unix user, terminal included, and cannot
  open the other's files, processes or terminal, the add-on's options or its API.
- **A skill is installed for both** at once, each with its own copy.
- **A job says what it was `refused`**, even when it ended well.
- The image is Debian rather than Alpine: Antigravity's CLI needs glibc.

Coming from the Claude Code add-on: `/health` returns `version` instead of
`claude_version`, `/settings` no longer has `enforced_env`, a job's log is `agent.log`, and
the options `model`, `effort` and `permission_mode` are now `claude_model`,
`claude_effort` and `claude_permission_mode`. Nothing is moved over by itself: sign in
again and upload your skills.
