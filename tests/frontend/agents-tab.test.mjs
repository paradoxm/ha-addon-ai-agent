// Choosing the agents: the guide of a first start, the tab, and the way to sign in.

import assert from "node:assert/strict";
import { test } from "node:test";

import { bootConsole, CHAT, HEALTH, USAGE } from "./console.mjs";

const EACH = {
    claude: { name: "Claude Code", about: "Anthropic. A Claude plan or an API key." },
    codex: { name: "Codex", about: "OpenAI. A ChatGPT plan or an API key." },
    kimi: { name: "Kimi Code", about: "Moonshot AI. A Kimi account with a plan." },
};

/** An add-on where agents can be switched on; `state` is what a test changes on the way. */
async function boot({ enabled = ["claude"], chosen = true, agent = "claude", ...answers } = {}) {
    const state = { enabled, chosen, agent, each: {}, refuse: null };
    const list = () => ({
        chosen: state.chosen,
        agents: Object.entries(EACH).map(([id, about]) => ({
            id, ...about,
            enabled: state.enabled.includes(id),
            version: state.enabled.includes(id) ? "1.0.0" : null,
            logged_in: state.enabled.includes(id),
            updating: false,
            error: null,
            ...state.each[id],
        })),
    });
    const page = await bootConsole({
        "health": () => ({
            ...HEALTH,
            agent: state.agent,
            agents_chosen: state.chosen,
            agents: state.enabled.map((id) => ({ id, name: EACH[id].name })),
        }),
        "chat": () => ({ ...CHAT, agent: state.agent }),
        "agents": (requests) => {
            const { method, body } = requests.at(-1);
            if (method === "PUT") {
                if (state.refuse) return new Error(state.refuse);
                state.enabled = JSON.parse(body).enabled;
                state.chosen = true;
                if (!state.enabled.includes(state.agent)) state.agent = state.enabled[0];
            }
            return list();
        },
        ...answers,
    });
    await page.settle(12);
    page.state = state;
    page.toggle = async (id) => {
        const box = page.$(`#agents-list input[value="${id}"]`);
        box.checked = !box.checked;
        box.dispatchEvent(new page.window.Event("change", { bubbles: true }));
        await page.settle(12);
    };
    page.row = (id) => page.$(`#agents-list input[value="${id}"]`).closest(".mcp");
    page.chosen = () => page.requests
        .filter((r) => r.path === "agents" && r.method === "PUT")
        .map((r) => JSON.parse(r.body).enabled);
    page.openTab = async () => {
        await page.click(page.id("settings-open"));
        await page.click(page.id("tab-agents"));
    };
    return page;
}

test("a new add-on asks which agents are wanted, and downloads what is ticked", async () => {
    const page = await boot({ chosen: false });

    assert.equal(page.id("settings-overlay").hidden, false);
    assert.equal(page.id("pane-agents").hidden, false);
    assert.equal(page.id("agents-welcome").hidden, false);
    assert.deepEqual(page.$$("#agents-list .mcp__name").map((name) => name.textContent),
                     ["Claude Code", "Codex", "Kimi Code"]);
    assert.match(page.row("codex").textContent, /ChatGPT plan/);

    page.state.each.codex = { updating: true, version: null, logged_in: false };
    await page.toggle("codex");

    assert.deepEqual(page.chosen(), [["claude", "codex"]]);
    assert.match(page.row("codex").textContent, /Downloading…/);
    assert.equal(page.row("codex").querySelector("a"), null, "nothing to sign in to yet");
    page.close();
});

test("closing the guide as it is counts as an answer, and it does not come back", async () => {
    const page = await boot({ chosen: false });

    await page.click(page.id("agents-done"));
    await page.settle(12);

    assert.deepEqual(page.chosen(), [["claude"]]);
    assert.equal(page.id("settings-overlay").hidden, true);
    page.close();
});

test("an add-on where somebody has chosen opens on the conversation", async () => {
    const page = await boot();

    assert.equal(page.id("settings-overlay").hidden, true);
    await page.openTab();
    assert.equal(page.id("agents-welcome").hidden, true);
    await page.click(page.id("agents-done"));
    assert.deepEqual(page.chosen(), [], "looking changes nothing");
    page.close();
});

test("the list of agents ends with the way to the others", async () => {
    const page = await boot();
    const options = page.$$("#agent option").map((option) => option.textContent);
    assert.deepEqual(options, ["Claude Code", "Set up agents…"]);

    page.id("agent").value = "";
    page.id("agent").dispatchEvent(new page.window.Event("change", { bubbles: true }));
    await page.settle();

    assert.equal(page.id("pane-agents").hidden, false);
    assert.equal(page.id("agent").value, "claude", "it is still the one on show");
    assert.equal(page.requests.some((r) => r.path === "chat/agent"), false);
    page.close();
});

test("an agent that is downloaded offers to sign in, until somebody has", async () => {
    const page = await boot({ enabled: ["claude", "codex"] });
    page.state.each.codex = { logged_in: false };
    await page.openTab();

    const link = page.row("codex").querySelector("a");
    assert.equal(link.getAttribute("href"), "terminal/codex/?arg=sign-in");
    assert.equal(link.target, "_blank");
    assert.match(page.row("codex").textContent, /now sign in/);
    assert.equal(page.row("claude").querySelector("a"), null);

    page.state.each.codex = {};
    await page.tick(3200);

    assert.equal(page.row("codex").querySelector("a"), null);
    assert.match(page.row("codex").textContent, /Ready, version 1\.0\.0/);
    page.close();
});

test("a download that failed says why, and one that has not begun says so", async () => {
    const page = await boot({ enabled: ["claude", "codex", "kimi"] });
    page.state.each.codex = { version: null, logged_in: false, error: "no space left" };
    page.state.each.kimi = { version: null, logged_in: false };
    await page.openTab();

    assert.match(page.row("codex").textContent, /tried again in a few minutes: no space left/);
    assert.match(page.row("kimi").textContent, /Waiting for the download/);
    page.close();
});

test("a refused choice says why and puts the tick back", async () => {
    const page = await boot({ enabled: ["claude", "codex"] });
    await page.openTab();
    page.state.refuse = "Codex is working";

    await page.toggle("codex");

    assert.match(page.text("#agents-status"), /Codex is working/);
    assert.equal(page.$('#agents-list input[value="codex"]').checked, true);
    page.close();
});

test("switching off the agent on show shows one that is on", async () => {
    const page = await boot({ enabled: ["claude", "codex"], agent: "codex" });
    await page.openTab();
    page.id("tab-agents").focus();
    page.$('#agents-list input[value="codex"]').focus();

    await page.toggle("codex");

    assert.equal(page.document.documentElement.dataset.agent, "claude");
    assert.equal(page.document.activeElement.value, "codex", "the keyboard keeps its place");
    page.close();
});

test("a list that cannot be had says so, until it can", async () => {
    const page = await boot();
    const { agents } = page.routes;
    page.routes.agents = () => new Error("gone");
    await page.openTab();
    assert.match(page.text("#agents-status"), /Cannot reach the add-on API: gone/);

    page.routes.agents = agents;
    await page.tick(3200);
    assert.equal(page.text("#agents-status"), "");
    page.close();
});

test("the one press beside the account opens the sign-in", async () => {
    const page = await boot({ "health": () => ({ ...HEALTH, logged_in: false }) });

    for (const link of [page.id("sign-in"), page.id("composer-sign-in")]) {
        assert.equal(link.getAttribute("href"), "terminal/claude/?arg=sign-in");
    }
    assert.equal(page.id("sign-in").hidden, false);
    assert.equal(page.id("r-login").hidden, true);
    assert.equal(page.id("composer-sign-in").hidden, false);
    page.close();
});

test("nobody is asked to sign in to what is not downloaded yet", async () => {
    const page = await boot({ "health": () => ({ ...HEALTH, logged_in: false, version: null }) });

    assert.equal(page.id("sign-in").hidden, true);
    assert.equal(page.id("composer-sign-in").hidden, true);
    page.close();
});

test("an agent on its way is shown as coming, and not as a fault", async () => {
    let health = {
        ...HEALTH, version: null, logged_in: false, updating: true,
        update: { status: "running", target: "latest", previous: null, started_at: "2026-08-12T10:00:00+00:00" },
    };
    const page = await boot({ "health": () => health });

    assert.equal(page.text("#r-version"), "Downloading…");
    assert.equal(page.id("r-version").classList.contains("is-busy"), true);
    assert.equal(page.text("#r-login"), "after the download");
    assert.match(page.text("#update-text"), /a minute or two/);
    assert.equal(page.id("send").hidden, true);
    assert.match(page.id("prompt").placeholder, /after it is downloaded/);
    assert.equal(page.id("update-banner").classList.contains("banner--busy"), true);

    health = { ...HEALTH, logged_in: false };
    Object.defineProperty(page.document, "visibilityState", { value: "visible" });
    page.document.dispatchEvent(new page.window.Event("visibilitychange"));
    await page.settle();

    assert.equal(page.id("r-version").classList.contains("is-busy"), false);
    assert.equal(page.id("update-banner").classList.contains("banner--busy"), false);
    assert.equal(page.id("sign-in").hidden, false);
    page.close();
});

test("coming back from the terminal shows at once that the sign-in worked", async () => {
    let signedIn = false;
    const page = await boot({ "health": () => ({ ...HEALTH, logged_in: signedIn }) });

    signedIn = true;
    Object.defineProperty(page.document, "visibilityState", { value: "visible" });
    page.document.dispatchEvent(new page.window.Event("visibilitychange"));
    await page.settle();

    assert.equal(page.id("sign-in").hidden, true);
    assert.equal(page.text("#r-login"), "signed in");
    assert.equal(page.id("prompt").disabled, false);
    assert.match(page.id("prompt").placeholder, /Message the agent/);
    page.close();
});

test("an agent without efforts, settings, limits or compacting shows none of them", async () => {
    const turns = Array.from({ length: 40 }, () => ({ role: "user", text: "x" }));
    const page = await boot({
        "health": () => ({ ...HEALTH, efforts: [], default_effort: null, has_settings: false, commands: [] }),
        "chat": () => ({ ...CHAT, session: "s", turns }),
        "usage": () => ({ ...USAGE, available: false, session: null, week: null, code: "no_allowance" }),
    });

    assert.equal(page.id("effort").closest("label").hidden, true);
    assert.equal(page.id("model").closest("label").hidden, false);
    assert.equal(page.id("compact").hidden, true);
    await page.click(page.id("settings-open"));
    assert.equal(page.id("tab-permissions").hidden, true);
    assert.equal(page.id("usage-week").hidden, true);
    assert.match(page.text("#usage-note"), /nothing stops its work/);
    page.close();
});

test("an agent paid by use shows what is left on its balance", async () => {
    const usage = { ...USAGE, available: false, session: null, week: null, code: "no_allowance" };
    let balance = [{ currency: "USD", topped_up: "2.95", granted: "0.00" }, { currency: "CNY", topped_up: "0.00", granted: "1.50" }];
    const page = await boot({ "usage": () => ({ ...usage, balance }) });
    await page.click(page.id("settings-open"));

    assert.match(page.text("#usage-note"), /^Left on the balance: US\$2\.95\. Given by the service, besides: CN¥1\.50\./);
    assert.equal(page.id("usage-week").hidden, true);

    balance = [];
    await page.click(page.id("usage-refresh"));
    assert.match(page.text("#usage-note"), /^Left on the balance: 0\. This agent is paid by use/);
    page.close();
});

test("a file in TOML is saved without being taken for JSON", async () => {
    const page = await boot({
        "files/config": () => ({ text: 'model = "x"', path: "config.toml", exists: true, kind: "toml" }),
    });
    await page.click(page.id("settings-open"));
    await page.click(page.id("tab-config"));

    assert.equal(page.id("config-save").disabled, false);
    assert.equal(page.id("config-format").hidden, true);
    page.close();
});
