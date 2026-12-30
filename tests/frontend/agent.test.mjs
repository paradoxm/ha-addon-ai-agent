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
