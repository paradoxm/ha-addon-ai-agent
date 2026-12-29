# tools

Development helpers. None of these ship inside the add-on image, which copies
`www/`, the Python files and the two shell scripts and installs no Node runtime.

## Before a push

```bash
tools/check.sh
```

All of what follows in one go: linters, both suites, server coverage below 100% of statements
failing the run, a scan for credentials, the image build and the isolation check. After the
push, the same image from what was really published:

```bash
git clone https://github.com/paradoxm/ha-addon-ai-agent /tmp/ai-agent-published
```

```bash
docker build -t ai-agent-published /tmp/ai-agent-published/ai-agent
```

## Tests

The add-on's own tests live in `../tests`. Nothing has to be installed for the
Python ones beyond pytest:

```bash
python3 -m pytest tests -q          # the API, over HTTP, with stand-in CLIs
npm install && npm test             # the UI, in a DOM, with a stand-in API
```

`tests/conftest.py` sets up a throwaway `/data`, puts `stub-claude.py` on `PATH` as
`claude` and `stub-agy.py` as `agy`, and starts the real server on a port the OS picks. The stand-in answers
the invocations the add-on makes and, for a run, produces genuine `stream-json`
output and a session transcript in the layout Claude Code uses — including the
records the real CLI writes for a slash command, which is what makes the chat, the
history, streaming, cancellation and the filtering of the CLI's own bookkeeping
testable without an account. Its behaviour is steered by `STUB_SLEEP`, `STUB_FAIL`,
`STUB_NOTICE`, `STUB_API_ERROR`, `STUB_VERSION`, `STUB_INSTALL_TO` and
`STUB_INSTALL_FAIL`.

`tests/frontend` loads the real `index.html`, `style.css` and `app.js` into jsdom
and drives them the way a person does. Node's own test runner, one dev dependency,
no framework and no build step — the UI is three static files on purpose.

Line coverage of the server:

```bash
python3 -m coverage run --source=ai-agent -m pytest tests -q
python3 -m coverage report --show-missing
```

The interface has tests of its own.

## Linting

```bash
python3 -m ruff check          # configured in ruff.toml
python3 -m mypy ai-agent/api.py ai-agent/make_token.py tools/*.py --ignore-missing-imports
npm run lint                   # configured in eslint.config.mjs
```

Both are configured explicitly rather than left on their defaults, so a `noqa` has
to name a rule that is switched on — an unnecessary one is itself an error, which is
what stops them accumulating as decoration.

## Looking at it

```bash
python3 tools/serve-ui.py            # http://127.0.0.1:8099
node tools/shoot-ui.mjs              # screenshots to /tmp/ui-shots
```

`serve-ui.py` runs the real `api.py` against a throwaway `/data` with the stand-in
CLIs, and serves `www/` in front of it the way nginx does in the image.
`shoot-ui.mjs` drives the Chrome already installed on this machine — phone, tablet
and desktop, plus the drawer and the updates tab. jsdom can drive the page but
cannot show it, and every complaint about this UI so far has been about something
only a rendered page reveals.

## Keeping the agents apart

```bash
docker build -t ai-agent ai-agent && tools/check-isolation.sh ai-agent
```

Starts the image with the stand-in CLIs and, as each agent's own user, tries to reach the other's
files, processes and terminal, the options, the tokens and the API.

`tools/first_start_probe.py` starts the image without an API token and sees that it makes one;
`tools/check.sh` runs it.

## Another agent

The server and the console know no agent by name. One more is a module with the names listed in
`agents.Agent`, a line in `agents.AGENTS`, its user in the `Dockerfile`, its terminal in `run.sh`
and `nginx.conf`, and its options. `tests/test_contract.py` then runs against it as it is.

## Another language

A list of phrases in `ai-agent/www/words.js` and a file in `ai-agent/translations`. The tests see
that both are complete.

## Icons

```bash
python3 tools/make-icons.py     # regenerates ai-agent/icon.png and logo.png
```
