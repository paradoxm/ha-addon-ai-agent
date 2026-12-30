// The console in the language of the house: every phrase has its translation, and it is shown.

import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import test from "node:test";

import { JSDOM } from "jsdom";

import { bootConsole } from "./console.mjs";

const read = (name) => readFileSync(new URL(`../../ai-agent/www/${name}`, import.meta.url), "utf8");

// Names, which are the same in every language.
const NAMES = new Set(["AI Agent", ".tar.gz", "name:", "SKILL.md"]);

function phrasesOfPage() {
    const { window } = new JSDOM(read("index.html"));
    const { document, NodeFilter } = window;
    for (const node of document.querySelectorAll("script")) node.remove();
    const found = [];
    const texts = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (texts.nextNode()) found.push(texts.currentNode.data);
    for (const name of ["title", "aria-label", "placeholder"]) {
        for (const node of document.querySelectorAll(`[${name}]`)) found.push(node.getAttribute(name));
    }
    return found
        .map((phrase) => phrase.trim().replace(/\s+/g, " "))
        .filter((phrase) => /[a-z]/i.test(phrase) && !NAMES.has(phrase));
}

const phrasesOfScript = () =>
    [...read("app.js").matchAll(/\btr\(\s*("(?:[^"\\]|\\.)*")/g)].map((match) => JSON.parse(match[1]));

// What an agent says of itself comes from the server too, but it is ours to translate.
const phrasesOfAgents = () => {
    const folder = new URL("../../ai-agent/", import.meta.url);
    return readdirSync(folder)
        .filter((name) => /^agent_\w+\.py$/.test(name))
        .flatMap((name) => [...readFileSync(new URL(name, folder), "utf8").matchAll(/^(?:cli\.)?ABOUT = "(.*)"$/gm)])
        .map((match) => match[1]);
};

const placeholders = (phrase) => (phrase.match(/\{\w+\}/g) || []).sort().join();

test("every phrase has a translation, and it keeps the figures the phrase has", () => {
    const window = {};
    new Function("window", read("words.js"))(window);
    const phrases = new Set([...phrasesOfPage(), ...phrasesOfScript(), ...phrasesOfAgents()]);
    assert.ok(phrases.size > 200, `only ${phrases.size} phrases were found`);
    // What the CLI calls its notices comes from the server, so no phrase in the script names it.
    const fromServer = ["tool error", "api error", "notice"];

    for (const [language, words] of Object.entries(window.agentWords)) {
        const missing = [...phrases].filter((phrase) => !words[phrase]);
        assert.deepEqual(missing, [], `not translated into ${language}`);
        const unused = Object.keys(words).filter((phrase) => !phrases.has(phrase));
        assert.deepEqual(unused.sort(), fromServer.sort(), `no longer said, in ${language}`);
        for (const [phrase, translated] of Object.entries(words)) {
            assert.equal(placeholders(translated), placeholders(phrase), phrase);
        }
    }
});

test("a Russian browser gets the page and what the script says in Russian", async () => {
    const page = await bootConsole({}, { language: "ru-RU" });

    assert.equal(page.document.documentElement.lang, "ru");
    assert.equal(page.text("#send"), "Отправить");
    assert.equal(page.text("#r-login"), "вход выполнен");
    assert.match(page.id("prompt").placeholder, /Сообщение агенту/);
    // What is typed around a link keeps its place, and the link its address.
    assert.match(page.text("#login-banner").replace(/\s+/g, " "), /Вход ещё не выполнен\. Войти Откроется терминал/);
    page.close();
});

test("a language there is no translation for leaves the page in English", async () => {
    const page = await bootConsole({}, { language: "de" });

    assert.equal(page.document.documentElement.lang, "en");
    assert.equal(page.text("#send"), "Send");
    page.close();
});
