// What a person sees when something does not work: the reason in words, and the control ready
// to be pressed again. A console that says nothing looks like one that did it.

import assert from "node:assert/strict";
import { test } from "node:test";

import { bootConsole, CHAT, HEALTH, USAGE } from "./console.mjs";

const SESSION = {
    id: "abcdef12-0000-4000-8000-000000000001",
    title: "The boiler",
    preview: "look at the boiler log",
    messages: 8,
    updated_at: "2026-08-12T09:00:00+00:00",
};
const SKILL = { name: "notes", files: 2, bytes: 3 * 1024 * 1024, has_skill_md: true, updated_at: null };
const LONG = Array.from({ length: 40 }, () => ({ role: "user", text: "x" }));
const WAITING = { id: "job-1", prompt: "later", status: "queued" };

/** The page of somebody in the middle of things, with some requests refused. */
function boot(answers = {}) {
    return bootConsole({
        "health": () => ({ ...HEALTH, skills: 1 }),
        "skills": () => ({ skills: [SKILL] }),
        "chat": () => ({ ...CHAT, session: SESSION.id, title: SESSION.title, turns: LONG }),
        "chat/sessions": () => ({ sessions: [SESSION], current: null }),
        "mcp": () => ({ servers: [{ name: "home", scope: "user", transport: "stdio", enabled: true }] }),
        ...answers,
    });
}

const no = () => new Error("the disk is full");

async function change(page, element) {
    element.dispatchEvent(new page.window.Event("change", { bubbles: true }));
    await page.settle();
}

async function rename(page, button, form) {
    await page.click(button);
    const opened = page.$(form);
    opened.querySelector("input").value = "Another name";
    await page.submit(opened);
}

const ACTIONS = [
    ["sending a message", { "chat": (requests) => (requests.at(-1).method === "POST" ? no() : CHAT) },
     /Could not send: the disk is full/, async (page) => {
         page.id("prompt").value = "hello";
         await page.submit(page.id("composer"));
         assert.equal(page.id("prompt").value, "hello", "what was written is not lost");
         assert.equal(page.id("send").disabled, false);
     }],
    ["compacting", { "chat/compact": no }, /Could not compact/, async (page) => {
        await page.click(page.id("compact"));
        assert.equal(page.id("compact").disabled, false);
    }],
    ["a new conversation", { "chat/new": no }, /Could not start a new conversation/,
     (page) => page.click(page.id("new-chat"))],
    ["renaming the conversation", { "chat/rename": no }, /Could not rename/, async (page) => {
        await rename(page, page.id("chat-title"), ".title__form");
        assert.equal(page.text("#chat-title"), "The boiler");
    }],
    ["renaming one from the past", { "chat/rename": no }, /Could not rename/, async (page) => {
        await page.click(page.id("history"));
        await rename(page, page.$(".session__act"), ".session__renameform");
        assert.match(page.text("#history-list"), /The boiler/);
    }],
    ["going back to one from the past", { "chat/resume": no }, /Could not resume/, async (page) => {
        await page.click(page.id("history"));
        await page.click(page.$(".session"));
    }],
    ["deleting one from the past", { [`chat/sessions/${SESSION.id}`]: no }, /Could not delete/,
     async (page) => {
         await page.click(page.id("history"));
         await page.click(page.$(".icon--danger"));
         await page.click(page.$(".icon--danger"));
         assert.equal(page.$(".icon--danger").disabled, false);
     }],
    ["listing the past", { "chat/sessions": no }, /Could not list conversations/, async (page) => {
        await page.click(page.id("history"));
        assert.equal(page.id("history-overlay").hidden, true);
    }],
    ["taking back a waiting message",
     { "chat": () => ({ ...CHAT, pending: [WAITING] }), "jobs/job-1/cancel": no },
     /Could not remove/, async (page) => {
         await page.click(page.$(".queued .ghost--danger"));
         assert.equal(page.$(".queued .ghost--danger").disabled, false);
     }],
    ["listing the skills", { "skills": no }, /Could not list skills/, () => {}],
    ["deleting a skill", { "skills/notes": no }, /Could not delete notes/, async (page) => {
        const button = page.$(".skill .ghost--danger");
        await page.click(button);
        await page.click(button);
        assert.equal(button.disabled, false);
    }],
    ["installing a skill",
     { "skills": (requests) => (requests.at(-1).method === "POST" ? no() : { skills: [SKILL] }) },
     /Upload failed/, async (page) => {
         await page.choose(page.id("file"), { name: "notes.tar.gz", size: 100 });
         await page.click(page.id("upload"));
         assert.equal(page.id("upload").disabled, false);
     }],
    ["listing the MCP servers", { "mcp": no }, /Could not read the MCP servers/, async (page) => {
        await page.click(page.id("settings-open"));
        await page.click(page.id("tab-mcp"));
    }],
    ["switching an MCP server off", { "mcp/home": no }, /Could not switch home off/, async (page) => {
        await page.click(page.id("settings-open"));
        await page.click(page.id("tab-mcp"));
        const box = page.$("#mcp-list input");
        box.checked = false;
        await change(page, box);
        assert.equal(page.$("#mcp-list input").checked, true);
    }],
    ["starting an update", { "update": no }, /Could not start the update/, async (page) => {
        await page.click(page.id("u-install"));
        assert.equal(page.id("u-install").disabled, false);
    }],
    ["asking for a new version", { "version": no }, /Could not check for updates/, async (page) => {
        await page.click(page.id("u-check"));
        assert.equal(page.id("u-check").disabled, false);
        assert.equal(page.text("#u-check"), "check now");
    }],
];

for (const [what, answers, said, act] of ACTIONS) {
    test(`${what}: a failure is said and can be tried again`, async () => {
        const page = await boot(answers);
        await act(page);
        assert.match(page.text("#error-banner"), said);
        assert.equal(page.id("error-banner").hidden, false);
        page.close();
    });
}

test("the limits that cannot be read are told in their tab and hold nothing back", async () => {
    const page = await boot({ "usage": no });

    assert.equal(page.id("limits-banner").hidden, true);
    await page.click(page.id("settings-open"));
    assert.match(page.text("#usage-note"), /the disk is full/);
    assert.equal(page.id("usage-refresh").disabled, false);

    page.routes.usage = () => USAGE;
    await page.click(page.id("usage-refresh"));
    assert.equal(page.text("#usage-session-figure"), "34% used");
    page.close();
});

test("the add-on that stops answering is reported, and the report goes when it is back", async () => {
    const page = await boot();
    const { health } = page.routes;
    page.routes.health = no;
    await page.click(page.id("refresh"));
    assert.match(page.text("#error-banner"), /Cannot reach the add-on API/);

    page.routes.health = health;
    await page.click(page.id("refresh"));
    assert.equal(page.id("error-banner").hidden, true);
    page.close();
});

for (const [what, answer, said] of [
    ["the page of an expired session", { ok: true, status: 200, type: "text/html", body: "<html>" },
     /unexpected text\/html response/],
    ["a proxy's own error", { ok: false, status: 502, type: "text/html", body: "Bad Gateway" }, /HTTP 502: Bad Gateway/],
    ["half an answer", { ok: true, status: 200, type: "application/json", body: '{"a":' }, /malformed response/],
]) {
    test(`${what} is not taken for the add-on's answer`, async () => {
        const page = await boot();
        page.window.fetch = async () => ({
            ok: answer.ok,
            status: answer.status,
            headers: { get: () => answer.type },
            text: async () => answer.body,
            json: async () => JSON.parse(answer.body),
        });
        await page.click(page.id("new-chat"));
        assert.match(page.text("#error-banner"), said);
        page.close();
    });
}

test("a file that is no skill, or too big for one, is refused before it is sent", async () => {
    const page = await boot();
    const drop = async (type, files) => {
        const event = new page.window.Event(type, { bubbles: true, cancelable: true });
        event.dataTransfer = { files };
        page.id("drop").dispatchEvent(event);
        await page.settle();
    };

    await drop("dragover", []);
    assert.equal(page.id("drop").classList.contains("is-over"), true);
    await drop("drop", [{ name: "notes.zip", size: 10 }]);
    assert.equal(page.id("drop").classList.contains("is-over"), false);
    assert.match(page.text("#error-banner"), /notes\.zip is not a \.tar\.gz/);

    await drop("drop", [{ name: "notes.tar.gz", size: 300 * 1024 * 1024 }]);
    assert.match(page.text("#error-banner"), /notes\.tar\.gz is 300\.0 mb; the limit is 256 mb/);
    assert.equal(page.id("upload").disabled, true);
    page.close();
});

test("a compaction in progress and one that failed are both told in the conversation", async () => {
    const command = { id: "job-c", command: "compact", status: "running" };
    const page = await boot({ "chat": () => ({ ...CHAT, session: "s", turns: LONG, pending: [command] }) });
    assert.match(page.text(".command-note"), /Compacting/);

    page.routes.chat = () => ({
        ...CHAT, session: "s", turns: LONG,
        failed: { ...command, status: "failed", error: "nothing to compact" },
    });
    await page.tick();
    assert.match(page.text("#transcript"), /compact failed: nothing to compact/);
    page.close();
});

test("without the browser's storage a notice is only hidden, and nothing breaks", async () => {
    const update = { status: "failed", error: "no network", finished_at: "2026-08-12T09:00:00+00:00" };
    const page = await boot({
        "health": () => ({ ...HEALTH, skills: 1, update }),
        "chat": () => ({ ...CHAT, notices: [{ at: "2026-08-12T09:00:00+00:00", kind: "notice", text: "careful" }] }),
    });
    Object.defineProperty(page.window, "localStorage", { get: () => { throw new Error("denied"); } });
    assert.equal(page.id("update-banner").hidden, false);

    await page.click(page.id("update-dismiss"));
    assert.equal(page.id("update-banner").hidden, true);

    await page.click(page.id("notices"));
    assert.match(page.text("#notices-list"), /careful/);
    await page.click(page.id("notices-overlay"));
    assert.equal(page.id("notices-overlay").hidden, true, "a press beside the sheet closes it");
    assert.equal(page.id("error-banner").hidden, true);
    page.close();
});

test("Esc leaves a name as it was, in the title and in the list", async () => {
    const page = await boot();
    await page.click(page.id("chat-title"));
    page.$(".title__form input").value = "typed by mistake";
    await page.press(page.$(".title__form input"), "Escape");
    assert.equal(page.$(".title__form"), null);

    await page.click(page.id("history"));
    await page.click(page.$(".session__act"));
    page.$(".session__renameform input").value = "typed by mistake";
    await page.press(page.$(".session__renameform input"), "Escape");
    assert.equal(page.id("history-overlay").hidden, false, "only the renaming is left");
    assert.match(page.text("#history-list"), /The boiler/);

    assert.equal(page.requests.some((r) => r.path === "chat/rename"), false);
    page.close();
});
