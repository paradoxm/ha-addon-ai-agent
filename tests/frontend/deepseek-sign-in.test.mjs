// The part DeepSeek Harness loads to sign in to an account, with the Harness played here.

import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { test } from "node:test";

const PART = new URL("../../ai-agent/deepseek-sign-in.mjs", import.meta.url).href;
const BACK = "http://localhost:47913/oauth/callback?state=ours&code=";

// Takes the code "right", as the Harness does: refuses another sign-in's address, and tells of
// each step it comes to.
const HARNESS = `
    import { apply } from ${JSON.stringify(PART)};
    const steps = [], waiting = [];
    const tell = (attempt) => { steps.push({ state: { attempt } }); waiting.shift()?.(); };
    apply({
        provide() {},
        waterfall(_event, { url, headers }, response) {
            const { searchParams } = new URL(url, "http://" + headers.host);
            if (searchParams.get("state") !== "ours") return response.writeHead(400).end();
            response.writeHead(302).end();
            tell(searchParams.get("code") === "right"
                ? { phase: "succeeded" } : { phase: "failed", errorCode: "network" });
        },
        deepseekAccount: {
            async startSignIn(_client, origin) {
                tell({ phase: "initializing" });
                tell(process.env.FAILS ? { phase: "failed", errorCode: "no-response" }
                    : { phase: "waiting-browser", authorizeUrl: "https://deepseek.test/?back=" + origin });
            },
            async *watch() {
                for (;;) {
                    while (steps.length) yield steps.shift();
                    await new Promise((resolve) => waiting.push(resolve));
                }
            },
        },
    });
`;

function signIn(pasted, env = {}) {
    const input = pasted.map((line) => `${line}\n`).join("");
    const options = { input, encoding: "utf8", timeout: 20000, env: { ...process.env, ...env } };
    return spawnSync(process.execPath, ["--input-type=module", "-e", HARNESS], options);
}

test("the address the browser ended up at signs the account in", () => {
    const done = signIn([`  ${BACK}right `]);

    assert.equal(done.status, 0, done.stderr);
    assert.match(done.stdout, /https:\/\/deepseek\.test\/\?back=http:\/\/localhost:47913/);
});

test("a wrong address is explained, and the right one is still taken", () => {
    const done = signIn(["what?", "https://deepseek.test/?code=right", BACK.replace("ours", "theirs") + "right", `${BACK}right`]);

    assert.equal(done.status, 0, done.stderr);
    assert.equal(done.stdout.match(/That is not the address/g).length, 2);
    assert.match(done.stdout, /from another sign-in/);
});

test("a sign-in that fails says why, and does not pass for one", () => {
    const refused = signIn([`${BACK}wrong`]);
    assert.equal(refused.status, 1);
    assert.match(refused.stdout, /DeepSeek refused/);

    const offline = signIn([], { FAILS: "1" });
    assert.equal(offline.status, 1);
    assert.match(offline.stdout, /could not be reached/);

    assert.equal(signIn([]).status, 1, "a terminal that was closed");
});
