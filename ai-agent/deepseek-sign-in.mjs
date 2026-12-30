// Signs in to a DeepSeek account from a terminal: loaded into DeepSeek Harness by deepseek-login.
//
// The Harness does the signing in. It expects the browser to come back to a web server of its
// own on the same computer, and the browser is on another one: so the address the browser was
// sent to is pasted here, and handed over as if it had arrived. No port is opened.
import { createInterface } from "node:readline";
import { Writable } from "node:stream";

export const name = "ai-agent-sign-in";
export const inject = ["deepseekAccount"];

// Nothing is likely to answer there, so that the address stays in the browser to be copied.
const HOST = "localhost:47913";

const FAILURES = {
    expired: "The link is out of date.",
    network: "DeepSeek refused.",
    "no-response": "DeepSeek could not be reached.",
    storage: "The sign-in could not be saved.",
};

function askFor(link) {
    console.log(`
1. Open this link and allow the sign-in:

${link}

2. The browser then goes to an address that begins with http://${HOST}/
   and says that the page cannot be opened. That is as it should be.
   Copy the whole address, paste it here and press Enter.
`);
}

function arrived(ctx, line) {
    let url;
    try {
        url = new URL(line.trim());
    } catch {
        url = null;
    }
    if (url?.host !== HOST || !url.searchParams.has("code")) {
        console.log(`That is not the address. It begins with http://${HOST}/ and has "code=" in it.`);
        return;
    }
    const response = new Writable({ write: (_chunk, _encoding, done) => done() });
    response.writeHead = (status) => {
        if (status === 400) console.log("That address is from another sign-in. Use the link above.");
        return response;
    };
    const request = { method: "GET", url: url.pathname + url.search, headers: { host: HOST } };
    ctx.waterfall("webserver/request", request, response, async () => {});
}

async function signIn(ctx) {
    const account = ctx.deepseekAccount;
    const client = { version: process.env.DSH_VERSION, locale: "en", timezoneOffsetSeconds: 0 };
    await account.startSignIn(client, `http://${HOST}`, "web");
    let input;
    for await (const { state } of account.watch(new AbortController().signal)) {
        const { phase, authorizeUrl, errorCode } = state.attempt;
        if (phase === "waiting-browser" && !input) {
            askFor(authorizeUrl);
            input = createInterface({ input: process.stdin });
            input.on("line", (line) => arrived(ctx, line));
            input.on("close", () => process.exit(1));
        }
        if (phase === "succeeded") return 0;
        if (["failed", "expired", "cancelled"].includes(phase)) {
            console.log(FAILURES[errorCode] ?? "DeepSeek answered in a way the Harness does not know.");
            return 1;
        }
    }
    return 1;
}

export function apply(ctx) {
    // The Harness asks only whether there is one.
    ctx.provide("webServer", {});
    // What is provided counts once this function has returned.
    setImmediate(() => signIn(ctx).then(process.exit, (error) => {
        console.error(error.message);
        process.exit(1);
    }));
}
