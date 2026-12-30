// The choice between the agents, and what on the page follows it.

import assert from "node:assert/strict";
import { test } from "node:test";

import { bootConsole, CHAT, HEALTH, USAGE } from "./console.mjs";

const AGY = {
    ...HEALTH,
    agent: "antigravity",
    agent_name: "Antigravity",
    hints: { sign_in: "agy login --no-browser", mcp_add: "agy mcp add", memory: "GEMINI.md" },
    version: "1.6.4",
    models: ["default", "gemini-stub"],
    default_model: "default",
    default_permission_mode: "accept-edits",
    permission_modes: ["default", "accept-edits", "plan"],
    logged_in: false,
};
const WEEK_ONLY = { ...USAGE, session: null, worst: { kind: "week", ...USAGE.week } };

/** An add-on that remembers which agent it was told to use. */
async function bootBoth(answers = {}) {
    let agent = "claude";
    const about = (key) => new URLSearchParams(key.split("?")[1]).get("agent");
    const page = await bootConsole({
        "health": (_, key) => (about(key) === "antigravity" ? AGY : HEALTH),
        "usage": (_, key) => (about(key) === "antigravity" ? WEEK_ONLY : USAGE),
        "chat": () => ({ ...CHAT, agent }),
        "chat/agent": (requests) => {
            agent = JSON.parse(requests.at(-1).body).agent;
            return { agent, session: null };
        },
        ...answers,
    });
    page.pickAgent = async (name) => {
        page.id("agent").value = name;
        page.id("agent").dispatchEvent(new page.window.Event("change", { bubbles: true }));
        await page.settle(12);
    };
    return page;
}

test("the page opens on the agent the add-on remembers and offers the others", async () => {
    const page = await bootBoth();

    assert.equal(page.id("agent").value, "claude");
    assert.deepEqual(
        page.$$("#agent option").map((option) => option.textContent),
        ["Claude Code", "Antigravity", "Set up agents…"],
    );
    assert.equal(page.document.documentElement.dataset.agent, "claude");
    page.close();
});

test("choosing the other agent brings its version, models, modes and sign-in", async () => {
    const page = await bootBoth();
    page.id("prompt").value = "half a thought";

    await page.pickAgent("antigravity");

    assert.equal(page.text("#r-version"), "1.6.4");
    assert.deepEqual(
        page.$$("#model option").map((option) => option.value),
        ["default", "gemini-stub"],
    );
    assert.equal(page.id("mode").value, "accept-edits");
    assert.equal(page.id("composer-sign-in").hidden, false);
    assert.equal(page.id("sign-in").getAttribute("href"), "terminal/antigravity/?arg=sign-in");
    assert.equal(page.document.documentElement.dataset.agent, "antigravity");
    assert.equal(page.id("prompt").value, "half a thought", "what was being written stays");
    page.close();
});

test("only the limits an agent has are shown", async () => {
    const page = await bootBoth();
    await page.click(page.id("settings-open"));
    assert.equal(page.id("usage-session").hidden, false);
    assert.match(page.text("#usage-rule"), /five-hour window or 90% of the week — whichever/);

    await page.click(page.id("settings-close"));
    await page.pickAgent("antigravity");
    await page.click(page.id("settings-open"));

    assert.equal(page.id("usage-session").hidden, true);
    assert.equal(page.id("usage-week").hidden, false);
    assert.match(page.text("#usage-rule"), /^Work stops at 90% of the week\./);
    page.close();
});

test("an allowance for longer than a week is called by its length", async () => {
    const week = { percent: 99, resets_at: "2027-01-25T21:28:53+00:00", threshold: 98, days: 30 };
    const usage = {
        available: true, acting: true, enough: false, session: null, week,
        thresholds: { session: 75, week: 98 }, worst: { kind: "week", ...week },
    };
    const page = await bootBoth({ usage: () => usage });
    await page.click(page.id("settings-open"));

    assert.equal(page.text("#usage-week-name"), "30 days");
    assert.match(page.text("#usage-rule"), /^Work stops at 98% of the 30-day allowance\./);
    assert.match(page.text("#limits-banner"), /the 30-day allowance is 99% used/);
    page.close();
});

test("a message and every setting go to the agent on show", async () => {
    const page = await bootBoth({ "files/memory": () => ({ text: "", path: "x", exists: true }) });
    await page.pickAgent("antigravity");

    page.id("prompt").value = "hello";
    await page.submit(page.id("composer"));
    const sent = page.requests.find((r) => r.path === "chat" && r.method === "POST");
    assert.equal(JSON.parse(sent.body).agent, "antigravity");

    await page.click(page.id("settings-open"));
    await page.click(page.id("tab-memory"));
    await page.click(page.id("tab-permissions"));
    for (const path of ["files/memory", "settings"]) {
        const asked = page.requests.find((r) => r.path === path);
        assert.match(asked.full, /[?&]agent=antigravity/, path);
    }
    page.close();
});

test("a switch that fails leaves the page where it was and says so", async () => {
    const page = await bootBoth({ "chat/agent": () => new Error("no") });

    await page.pickAgent("antigravity");

    assert.equal(page.id("agent").value, "claude");
    assert.match(page.text("#error-banner"), /Could not switch the agent/);
    page.close();
});

test("a long conversation can be compacted even where nothing says how full it is", async () => {
    const turns = Array.from({ length: 40 }, (_, index) => ({
        role: index % 2 ? "assistant" : "user",
        text: "x",
    }));
    const page = await bootConsole({ "chat": () => ({ ...CHAT, session: "s", turns }) });

    assert.equal(page.id("contextbar").hidden, false);
    assert.equal(page.id("compact").hidden, false);
    page.close();
});

/** Answers to `path` about Claude Code wait until `arrive` is called; the rest come at once. */
function holdBack(page, path) {
    const answer = page.window.fetch;
    const waiting = [];
    page.window.fetch = async (address, options) => {
        const asked = String(address);
        const reply = await answer(address, options);
        if (asked.startsWith(`api/${path}`) && asked.includes("agent=claude")) {
            await new Promise((resolve) => waiting.push(resolve));
        }
        return reply;
    };
    return async () => {
        waiting.splice(0).forEach((resolve) => resolve());
        await page.settle(12);
    };
}

const MEMORY = (_, key) => {
    const text = key.includes("agent=antigravity") ? "for Antigravity" : "for Claude";
    return { text, path: "memory.md", exists: true, kind: "markdown" };
};

test("a file that arrives after the switch is not put before the other agent", async () => {
    const page = await bootBoth({ "files/memory": MEMORY });
    const arrive = holdBack(page, "files/memory");
    await page.click(page.id("settings-open"));
    await page.click(page.id("tab-memory"));

    await page.pickAgent("antigravity");
    assert.equal(page.id("memory-text").value, "for Antigravity", "the open tab follows the switch");
    await arrive();
    await page.click(page.id("memory-save"));

    const saved = page.requests.filter(({ method }) => method === "PUT");
    assert.deepEqual(saved.map(({ full, body }) => [full, body]),
                     [["files/memory?agent=antigravity", "for Antigravity"]]);
    page.close();
});

test("a save that ends after the switch leaves the other agent's file as it is", async () => {
    let refuse = false;
    const page = await bootBoth({
        "files/memory": (requests, key) => (
            refuse && requests.at(-1).method === "PUT" ? new Error("the disk is full") : MEMORY(requests, key)
        ),
    });
    await page.click(page.id("settings-open"));
    await page.click(page.id("tab-memory"));
    page.id("memory-text").value = "a rule of mine";
    const arrive = holdBack(page, "files/memory");
    refuse = true;
    await page.click(page.id("memory-save"));

    await page.pickAgent("antigravity");
    await arrive();

    assert.equal(page.id("memory-text").value, "for Antigravity");
    assert.equal(page.id("memory-save").disabled, false);
    assert.doesNotMatch(page.text("#memory-status"), /Saved|disk/);
    assert.match(page.text("#error-banner"), /the disk is full/, "and what was lost is still said");
    page.close();
});

for (const [path, tab, look] of [
    ["usage", "usage", (page) => page.id("usage-session").hidden],
    ["mcp", "mcp", (page) => page.text("#pane-mcp")],
    ["skills", "skills", (page) => page.text("#pane-skills")],
    ["version", "updates", (page) => page.text("#u-available")],
]) {
    test(`a late answer about ${path} is not shown for the other agent`, async () => {
        const about = (claude, agy) => (_, key) => (key.includes("agent=antigravity") ? agy : claude);
        const server = (name) => ({ name, scope: "user", transport: "stdio", summary: "x", enabled: true });
        const skill = (name) => ({ name, description: "x", files: 1, size: 1 });
        const page = await bootBoth({
            "mcp": about({ servers: [server("claudes")] }, { servers: [server("agys")] }),
            "skills": about({ skills: [skill("claudes")] }, { skills: [skill("agys")] }),
            "version": about({ available: "1.1.1", binary: "/c" }, { available: "2.2.2", binary: "/a" }),
        });
        const arrive = holdBack(page, path);
        await page.click(page.id("settings-open"));
        await page.click(page.id(`tab-${tab}`));

        await page.pickAgent("antigravity");
        const before = look(page);
        await arrive();

        assert.equal(look(page), before);
        page.close();
    });
}
