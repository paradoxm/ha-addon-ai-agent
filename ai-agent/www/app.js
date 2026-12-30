"use strict";

// Everything below is wrapped so that nothing this file declares lands on
// `window`. A classic script's top-level declarations are global properties,
// and this page has no reason to publish any of them.
(() => {

    // Every URL here is relative on purpose: Home Assistant serves the add-on under
    // /api/hassio_ingress/<token>/ and strips that prefix before it reaches nginx.
    // An absolute path would escape the ingress session.

    const $ = (id) => document.getElementById(id);

    function make(tag, className, text = "") {
        const node = document.createElement(tag);
        node.className = className;
        node.textContent = text;
        return node;
    }

    // --------------------------------------------------------------- language //

    // Home Assistant names its language on its own page, which this one is a frame of. Opened
    // by itself, or framed by anybody else, the page goes by the browser's.
    function houseLanguage() {
        try {
            if (window.parent !== window) return window.parent.document.documentElement.lang;
        } catch {
            // Another site's page is not ours to read.
        }
        return "";
    }

    const LANGUAGE = (houseLanguage() || navigator.language).split("-")[0];
    // What to say instead of each English phrase; one that is not there stays in English.
    const WORDS = window.agentWords?.[LANGUAGE] || {};
    const CLOCK = LANGUAGE in (window.agentWords || {}) ? LANGUAGE : "en-GB";

    function tr(phrase, values = {}) {
        return (WORDS[phrase] || phrase).replace(/\{(\w+)\}/g, (whole, name) => values[name] ?? whole);
    }

    // The page itself is written in English, and is gone over once, before anything reads it.
    function translatePage() {
        if (CLOCK !== LANGUAGE) return;
        document.documentElement.lang = LANGUAGE;
        const texts = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
        while (texts.nextNode()) {
            const node = texts.currentNode;
            const phrase = node.data.trim().replace(/\s+/g, " ");
            if (WORDS[phrase]) node.data = node.data.replace(/\S[^]*\S|\S/, () => WORDS[phrase]);
        }
        for (const name of ["title", "aria-label", "placeholder"]) {
            for (const node of document.querySelectorAll(`[${name}]`)) {
                node.setAttribute(name, tr(node.getAttribute(name).replace(/\s+/g, " ")));
            }
        }
    }
    translatePage();

    const els = {
        agent: $("agent"),
        version: $("r-version"),
        login: $("r-login"),
        signIn: $("sign-in"),
        skills: $("r-skills"),
        queueReading: $("r-queue"),
        updates: $("r-updates"),
        menu: $("menu"),
        drawer: $("drawer"),
        tools: $("tools"),
        newChat: $("new-chat"),
        history: $("history"),
        errorBanner: $("error-banner"),
        limitsBanner: $("limits-banner"),
        updateBanner: $("update-banner"),
        updateText: $("update-text"),
        updateDismiss: $("update-dismiss"),
        chatTitle: $("chat-title"),
        transcript: $("transcript"),
        transcriptEmpty: $("transcript-empty"),
        toLatest: $("to-latest"),
        queue: $("chat-queue"),
        contextbar: $("contextbar"),
        context: $("context"),
        compact: $("compact"),
        controls: $("controls"),
        controlsChip: $("controls-chip"),
        controlsSummary: $("controls-summary"),
        notices: $("notices"),
        noticesCount: $("notices-count"),
        noticesOverlay: $("notices-overlay"),
        noticesClose: $("notices-close"),
        noticesList: $("notices-list"),
        composer: $("composer"),
        prompt: $("prompt"),
        send: $("send"),
        composerSignIn: $("composer-sign-in"),
        model: $("model"),
        effort: $("effort"),
        mode: $("mode"),
        list: $("skills"),
        listEmpty: $("skills-empty"),
        refresh: $("refresh"),
        drop: $("drop"),
        dropText: $("drop-text"),
        file: $("file"),
        upload: $("upload"),
        settingsOpen: $("settings-open"),
        settings: $("settings-overlay"),
        settingsClose: $("settings-close"),
        agentsWelcome: $("agents-welcome"),
        agentsList: $("agents-list"),
        agentsStatus: $("agents-status"),
        agentsDone: $("agents-done"),
        mcpList: $("mcp-list"),
        mcpEmpty: $("mcp-empty"),
        usageNote: $("usage-note"),
        usageChecked: $("usage-checked"),
        usageRefresh: $("usage-refresh"),
        usageRule: $("usage-rule"),
        uInstalled: $("u-installed"),
        uAvailable: $("u-available"),
        uChannel: $("u-channel"),
        uAuto: $("u-auto"),
        uProgress: $("u-progress"),
        uOutput: $("u-output"),
        uBinary: $("u-binary"),
        uCheck: $("u-check"),
        uInstall: $("u-install"),
        overlay: $("history-overlay"),
        historyClose: $("history-close"),
        historySearch: $("history-search"),
        historyList: $("history-list"),
        historyEmpty: $("history-empty"),
    };

    const MAX_UPLOAD = 256 * 1024 * 1024;
    const POLL_FAILURES_ALLOWED = 5;
    const DROP_DEFAULT = els.dropText.innerHTML;

    // Whose console this is. The add-on remembers it, and says so with the conversation;
    // until it has, nothing about an agent is asked for.
    let agent = null;
    let picked = null;
    let healthTimer = null;
    let healthPeriod = 0;
    let chatTimer = null;
    let chatFailures = 0;
    let apiDown = false;
    let updateRequested = false;
    let dismissKey = null;
    let controlsBuilt = false;
    // Until somebody has said which agents they want, the page asks, once each time it opens.
    let agentsChosen = true;
    let agentsAsked = false;
    let agentsTimer = null;
    let agentsLost = false;
    let canCompact = true;
    let sessions = [];
    let runningTurn = null;
    let titleEditing = false;
    let currentSession = null;
    let notices = [];
    // Which of them were new when the sheet was last opened, so the list can say so.
    let unreadNotices = new Set();
    // True while the reader is at the end of the transcript, which is the only time
    // new text should pull the view along.
    let followTail = true;

    // --------------------------------------------------------------------------- //

    const TAIL_SLACK_PX = 80;

    function atTail() {
        const view = els.transcript;
        return view.scrollHeight - view.scrollTop - view.clientHeight < TAIL_SLACK_PX;
    }

    function scrollToTail() {
        els.transcript.scrollTop = els.transcript.scrollHeight;
        followTail = true;
        els.toLatest.hidden = true;
    }

    const SHEETS = document.querySelectorAll(".overlay");
    // What a sheet covers. The error line is not among them: it goes where it can be seen.
    const COVERED = document.querySelectorAll("body > :not(.overlay):not(script):not(#error-banner)");

    function openSheet(sheet) {
        sheet.hidden = false;
        for (const part of COVERED) part.toggleAttribute("inert", true);
    }

    function closeSheet(sheet, opener) {
        if (sheet.contains(els.errorBanner)) showError("");
        sheet.hidden = true;
        for (const part of COVERED) part.toggleAttribute("inert", false);
        opener.focus();
    }

    function showError(message) {
        const open = [...SHEETS].find((sheet) => !sheet.hidden);
        const above = open ? open.querySelector(".sheet__head") : els.limitsBanner;
        if (above.nextElementSibling !== els.errorBanner) above.after(els.errorBanner);
        els.errorBanner.textContent = message;
        els.errorBanner.hidden = !message;
    }

    async function api(path, options = {}) {
        const response = await fetch(`api/${path}`, options);
        const type = response.headers.get("Content-Type") || "";

        if (!type.includes("json")) {
            // An HTML 200 means something in front of us answered instead of the
            // add-on — an expired ingress session, or a reverse proxy. Reading
            // properties off that string would render a plausible, invented status.
            const text = await response.text();
            throw new Error(
                response.ok
                    ? tr("unexpected {type} response", { type: type || tr("empty") })
                    : `HTTP ${response.status}: ${text.slice(0, 200)}`,
            );
        }

        let payload;
        try {
            payload = await response.json();
        } catch (error) {
            throw new Error(tr("malformed response: {error}", { error: error.message }), { cause: error });
        }
        if (!response.ok) {
            throw new Error((payload && payload.error) || `HTTP ${response.status}`);
        }
        // Something was done, so what went wrong before it is old news.
        if (options.method) showError("");
        return payload;
    }

    function post(path, body) {
        return api(path, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body),
        });
    }

    // A question about the agent on show: its limits, settings, version and the like.
    function mine(path) {
        return `${path}${path.includes("?") ? "&" : "?"}agent=${encodeURIComponent(agent)}`;
    }

    // Asks about the agent on show. Nothing comes back when another one has taken its place
    // meanwhile: that answer, or that failure, is not about what is on the page now.
    async function ask(path) {
        const asked = agent;
        try {
            const answer = await api(mine(path));
            return asked === agent ? answer : null;
        } catch (error) {
            if (asked === agent) throw error;
            return null;
        }
    }

    function formatBytes(bytes) {
        if (bytes < 1024) return `${bytes} ${tr("b")}`;
        if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} ${tr("kb")}`;
        return `${(bytes / 1024 / 1024).toFixed(1)} ${tr("mb")}`;
    }

    function formatDate(iso) {
        if (!iso) return "—";
        const when = new Date(iso);
        // The stamps are UTC, and carry microseconds so jobs order deterministically.
        // Before, the offset was simply deleted along with them — which showed every time
        // in the console five hours out here, silently and without a label. They are shown
        // on Home Assistant's clock now, in the same layout as before.
        if (Number.isNaN(when.getTime())) return String(iso);
        const parts = new Intl.DateTimeFormat("en-GB", {
            timeZone: houseZone,
            // h23 rather than hour12: false, which turns midnight into 24:00 on some
            // engines.
            hourCycle: "h23",
            year: "numeric", month: "2-digit", day: "2-digit",
            hour: "2-digit", minute: "2-digit", second: "2-digit",
        }).formatToParts(when).reduce((all, part) => ({ ...all, [part.type]: part.value }), {});
        return `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute}:${parts.second}`;
    }

    function formatCount(n) {
        return n.toLocaleString(CLOCK === "en-GB" ? "en-US" : CLOCK);
    }

    // ------------------------------------------------------------------- agent //

    // Everything on the page that belongs to one agent is forgotten here and asked for
    // again. The message being written stays: it may be what the switch was for.
    function showAgent(name) {
        if (name === agent) return;
        agent = name;
        document.documentElement.dataset.agent = name;
        controlsBuilt = false;
        updateRequested = false;
        for (const editor of Object.values(EDITORS)) editor.forget();
        const tab = [...TABS].find((each) => each.classList.contains("is-active")).id.slice("tab-".length);
        // Which agents there are is the same for all of them.
        if (!els.settings.hidden && tab !== "agents") showTab(tab);
        loadSkills();
        els.limitsBanner.hidden = true;
        loadHealth();
        refreshLimits({ force: true });
    }

    function renderAgents(health) {
        // The last one is no agent but the way to switch them on and off.
        els.agent.replaceChildren(
            ...health.agents.map(({ id, name }) => new Option(name, id)),
            new Option(tr("Set up agents…"), ""),
        );
        els.agent.value = agent;
        els.agent.disabled = false;
        $("agent-name").textContent = health.agent_name;
        for (const link of document.querySelectorAll("[data-terminal]")) {
            link.href = `terminal/${encodeURIComponent(agent)}/`;
        }
        for (const link of document.querySelectorAll("[data-sign-in]")) link.href = signInAddress(agent);
        $("settings-agent").textContent = `— ${health.agent_name}`;
        $("tab-permissions").hidden = !health.has_settings;
        $("hint-mcp-add").textContent = health.hints.mcp_add;
        $("hint-memory").textContent = health.hints.memory;
    }

    // The terminal of that agent, with the command that signs in already running.
    function signInAddress(name) {
        return `terminal/${encodeURIComponent(name)}/?arg=sign-in`;
    }

    els.agent.addEventListener("change", async () => {
        if (!els.agent.value) {
            els.agent.value = agent;
            openAgents();
            return;
        }
        try {
            await post("chat/agent", { agent: els.agent.value });
            followTail = true;
            await loadChat();
        } catch (error) {
            els.agent.value = agent;
            showError(tr("Could not switch the agent: {error}", { error: error.message }));
        }
    });

    // ---------------------------------------------------------------- controls //

    // Built from what /health reports rather than hardcoded, so the choices cannot
    // drift from what the server will accept.
    function buildControls(health) {
        if (controlsBuilt) return;
        controlsBuilt = true;

        for (const [select, values, fallback] of [
            [els.model, health.models, health.default_model],
            [els.effort, health.efforts, health.default_effort],
            [els.mode, health.permission_modes, health.default_permission_mode],
        ]) {
            const choices = [...(values || [])];
            if (fallback && !choices.includes(fallback)) choices.unshift(fallback);
            select.replaceChildren(...choices.map((value) => new Option(value, value)));
            select.value = fallback;
            // Not every agent leaves each of these to choose.
            select.closest("label").hidden = choices.length === 0;
        }
        renderControlsSummary();
    }

    // What the next message will be sent with, in one line. On a phone the three
    // selects fold behind this; on a wide screen they are all visible and it is not
    // shown at all.
    function renderControlsSummary() {
        for (const select of [els.model, els.effort, els.mode]) select.title = select.value;
        els.controlsSummary.textContent = [els.model.value, els.effort.value, els.mode.value]
            .filter(Boolean)
            .join(" · ");
    }

    // A scroll of their own decides it: away from the end stops the following, back
    // at the end resumes it.
    els.transcript.addEventListener("scroll", () => {
        followTail = atTail();
        els.toLatest.hidden = followTail;
    });

    els.toLatest.addEventListener("click", scrollToTail);

    els.controlsChip.addEventListener("click", () => {
        const open = els.controls.classList.toggle("is-open");
        els.controlsChip.setAttribute("aria-expanded", String(open));
    });

    for (const select of [els.model, els.effort, els.mode]) {
        select.addEventListener("change", renderControlsSummary);
    }

    // ------------------------------------------------------------------- health //

    function pluginSummary(plugins) {
        if (!plugins) return "";
        const failed = Object.entries(plugins.plugins || {})
            .filter(([, outcome]) => outcome !== "ok")
            .map(([name]) => name);
        return failed.length
            ? ` ${tr("Plugins needing attention: {names}.", { names: failed.join(", ") })}`
            : ` ${tr("Marketplaces and plugins refreshed.")}`;
    }

    // One sentence about the last or current install, used by both the banner and the
    // updates tab so the two cannot tell different stories.
    function updateStory(state) {
        if (state.status === "running" && !state.previous) {
            return tr("Downloading: a minute or two, and it can be used. This keeps running if you close the page.");
        }
        if (state.status === "running") {
            return tr("Installing {target}. Started {when} — this keeps running if you close the page.", {
                target: `${state.previous} → ${state.target}`,
                when: formatDate(state.started_at),
            });
        }
        if (state.status === "failed" || state.status === "interrupted") {
            const error = state.error || tr("no detail given");
            return state.status === "failed"
                ? tr("Last attempt failed: {error}", { error })
                : tr("Last attempt interrupted: {error}", { error });
        }
        if (state.status === "done" && state.changed) {
            const facts = { ...state, when: formatDate(state.finished_at) };
            const what = state.previous
                ? tr("Updated {previous} → {installed} at {when}.", facts)
                : tr("Installed {installed} at {when}.", facts);
            return what + pluginSummary(state.plugins);
        }
        if (state.status === "done") {
            return tr("Checked at {when} — {installed} was already the newest on this channel.", {
                when: formatDate(state.finished_at), installed: state.installed,
            });
        }
        return tr("Nothing has been installed from here yet.");
    }

    function renderUpdateBanner(health, state) {
        const banner = els.updateBanner;
        banner.classList.remove("banner--error");
        banner.classList.toggle("banner--busy", state.status === "running");

        if (state.status === "running") {
            els.updateText.textContent = updateStory(state);
            banner.hidden = false;
            return 3000;
        }

        // A check that changed nothing is not news, so it gets no banner — it used to
        // sit there permanently with no way to close it. The time still shows in the
        // updates tab for anyone who wants it.
        let message = null;
        let key = state.finished_at;
        if (state.status === "failed" || state.status === "interrupted") {
            banner.classList.add("banner--error");
            message = updateStory(state);
        } else if (state.status === "done" && state.changed) {
            message = updateStory(state);
        } else if (health.update_available) {
            // The one prompt left in the masthead now that the button lives in
            // Settings: without it a waiting update would be invisible until someone
            // went looking for it.
            message = tr("{agent_name} {available_version} is available. Settings → Updates installs it.", health);
            key = `available:${health.available_version}`;
        }

        // Two agents may well finish an update in the same minute.
        if (key) key = `${agent}:${key}`;
        dismissKey = key || null;
        if (message && dismissed() !== key) {
            els.updateText.textContent = message;
            banner.hidden = false;
        } else {
            banner.hidden = true;
        }
        return 20000;
    }

    function renderUpdatePane(health, state) {
        const running = state.status === "running";
        els.uInstalled.textContent = health.version || tr("not installed");
        els.uAvailable.textContent = health.available_version || tr("not checked");
        els.uAvailable.classList.toggle("is-ok", Boolean(health.update_available));
        els.uChannel.textContent = health.update_channel;
        els.uAuto.textContent = health.auto_update ? tr("on") : tr("off");

        els.uProgress.textContent = updateStory(state);
        els.uProgress.classList.toggle("progress--busy", running);
        els.uProgress.classList.toggle(
            "progress--bad",
            state.status === "failed" || state.status === "interrupted",
        );

        els.uOutput.hidden = !state.output;
        els.uOutput.textContent = state.output || "";

        const installing = running || updateRequested;
        els.uInstall.disabled = installing;
        if (installing) els.uInstall.textContent = tr("Installing…");
        else if (health.update_available) els.uInstall.textContent = tr("Update → {available_version}", health);
        else if (health.version) els.uInstall.textContent = tr("Reinstall {update_channel}", health);
        else els.uInstall.textContent = tr("Install");
        els.uInstall.title = tr("Downloads it into the add-on's own volume");
        els.uCheck.disabled = running;
    }

    function renderUpdate(health) {
        const state = health.update || {};
        renderUpdatePane(health, state);
        return renderUpdateBanner(health, state);
    }

    function dismissed() {
        try {
            return localStorage.getItem("dismissedUpdate");
        } catch {
            return null;
        }
    }

    els.updateDismiss.addEventListener("click", () => {
        els.updateBanner.hidden = true;
        try {
            localStorage.setItem("dismissedUpdate", dismissKey || "");
        } catch {
            // Private mode or storage disabled: it stays hidden until the next poll.
        }
    });

    function scheduleHealth(period) {
        if (period === healthPeriod) return;
        healthPeriod = period;
        if (healthTimer) clearInterval(healthTimer);
        healthTimer = setInterval(loadHealth, period);
    }

    // Why nothing is happening, on the page you are already looking at. Settings has the
    // detail; this is the one line that explains a console that answers nothing.
    //
    // Asked for sparingly: every reading is a request to the provider, and a page left open on
    // a dashboard would otherwise ask for ever. A page nobody is looking at asks nothing at
    // all, and a page in front of somebody asks every three minutes — the figure does not
    // move fast enough for more, and the add-on caches its own answer for a minute besides.
    // Home Assistant's timezone, learned from /health. Until it answers, the browser's own
    // is the best guess there is.
    let houseZone = undefined;
    let limitsEveryMs = 180_000;
    let limitsAskedAt = 0;

    function heldBy(window) {
        if (window.days) {
            return tr("Work is held: the {days}-day allowance is {percent}% used and this add-on stops at {threshold}%.", window);
        }
        if (window.kind === "week") {
            return tr("Work is held: the weekly allowance is {percent}% used and this add-on stops at {threshold}%.", window);
        }
        return tr("Work is held: the five-hour allowance is {percent}% used and this add-on stops at {threshold}%.", window);
    }

    async function refreshLimits({ force = false } = {}) {
        // "hidden" precisely: a page still starting up reports prerender, and that is a
        // page somebody is about to look at.
        const unwatched = document.visibilityState === "hidden";
        if (!force && (unwatched || Date.now() - limitsAskedAt < limitsEveryMs)) return;
        limitsAskedAt = Date.now();
        try {
            const usage = await ask("usage");
            if (!usage) return;
            // How often the add-on is willing to be asked; it is a setting there, not here.
            if (usage.check_every > 0) limitsEveryMs = usage.check_every * 1000;
            const worst = usage.available ? usage.worst : null;
            const held = Boolean(worst) && usage.acting && !usage.enough;
            els.limitsBanner.hidden = !held;
            if (held) {
                els.limitsBanner.textContent = [
                    heldBy(worst),
                    worst.resets_at && tr("It resets {when}.", { when: untilWhen(worst.resets_at) }),
                    tr("A new turn is refused, and one already going is frozen where it stands."),
                ].filter(Boolean).join(" ");
            }
        } catch {
            // The reading is best-effort by design; a page that cannot get it says nothing
            // rather than crying wolf.
            els.limitsBanner.hidden = true;
        }
    }

    // What was written stays there; it just cannot be sent to nobody.
    function renderComposer(health, canSignIn) {
        const ready = Boolean(health.version) && health.logged_in;
        els.prompt.disabled = !ready;
        els.send.hidden = !ready;
        els.composerSignIn.hidden = !canSignIn;
        if (ready) els.prompt.placeholder = tr("Message the agent — Enter sends, Shift+Enter for a new line");
        else if (canSignIn) els.prompt.placeholder = tr("Sign in first, in the terminal that opens");
        else els.prompt.placeholder = tr("You can write to the agent after it is downloaded");
    }

    async function loadHealth() {
        if (!agent) return;
        try {
            const health = await ask("health");
            if (!health) return;
            renderAgents(health);
            refreshLimits();
            buildControls(health);
            const downloading = health.updating && !health.version;
            els.version.textContent = health.version || (downloading ? tr("Downloading…") : tr("not installed"));
            els.version.classList.toggle("is-busy", downloading);
            els.version.title = els.version.textContent;
            // There is nothing to sign in to before the download has ended.
            const canSignIn = Boolean(health.version) && !health.logged_in;
            els.login.textContent = health.logged_in ? tr("signed in") : tr("after the download");
            els.login.className = health.logged_in ? "is-ok" : "";
            els.login.hidden = canSignIn;
            els.signIn.hidden = !canSignIn;
            els.skills.textContent = health.skills;
            // The running job has already been taken off the queue, so qsize alone
            // reads 0 for the whole run — the one moment you want a number.
            els.queueReading.textContent = health.queued + (health.job_running ? 1 : 0);
            const zone = health.timezone || undefined;
            const compacts = health.commands.includes("compact");
            if (zone !== houseZone || compacts !== canCompact) {
                // The conversation was drawn before these were known, on the browser's clock.
                houseZone = zone;
                canCompact = compacts;
                loadChat();
            }
            els.updates.textContent = health.auto_update
                ? tr("auto · {update_channel}", health)
                : tr("manual");
            const checked = (health.update || {}).finished_at;
            els.updates.title = checked
                ? tr("Last checked {when}", { when: formatDate(checked) })
                : tr("Not checked yet this run");
            renderComposer(health, canSignIn);
            agentsChosen = health.agents_chosen;
            if (!agentsChosen && !agentsAsked) openAgents();

            scheduleHealth(renderUpdate(health));

            if (health.skills !== els.list.children.length) loadSkills();

            if (apiDown) {
                apiDown = false;
                showError("");
            }
        } catch (error) {
            apiDown = true;
            showError(tr("Cannot reach the add-on API: {error}", { error: error.message }));
        }
    }

    // --------------------------------------------------------------------- chat //

    // Line icons rather than words: two actions on one row, the same size and weight, and
    // no wall of uppercase where a title should be read.
    const ICONS = {
        rename: "M2.5 13.5V11l7.4-7.4 2.5 2.5L5 13.5H2.5zM10.9 2.1l1.6-1.6 2.5 2.5-1.6 1.6z",
        delete: "M2.5 4.5h11M6 4.5V2.5h4v2M4.3 4.5l.7 9.2h6l.7-9.2M6.6 7v4M9.4 7v4",
        confirm: "M2.5 8.5L6 12l7.5-8",
    };

    function iconSvg(kind) {
        const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
        svg.setAttribute("viewBox", "0 0 16 16");
        svg.setAttribute("aria-hidden", "true");
        const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
        path.setAttribute("d", ICONS[kind]);
        svg.append(path);
        return svg;
    }

    function iconButton(kind, label, extra = "") {
        const button = document.createElement("button");
        button.className = `icon ${extra}`.trim();
        button.type = "button";
        button.title = label;
        button.setAttribute("aria-label", label);
        button.append(iconSvg(kind));
        return button;
    }

    function turnElement(role, text, at, failed = false) {
        const turn = make("article", `turn turn--${role === "user" ? "user" : "agent"}`);
        if (failed) turn.classList.add("turn--failed");

        const head = make("header", "turn__head");

        head.append(make("span", "turn__who", role === "user" ? tr("you") : tr("agent")));

        if (at) head.append(make("span", "turn__when", formatDate(at)));

        const body = make("div", "turn__body", text);

        turn.append(head, body);
        return turn;
    }

    // Without a reading — not every agent gives one — length is the only sign there is.
    const LONG_CONVERSATION = 30;

    function renderContext({ context: reading, turns }, busy) {
        const context = reading?.window ? reading : null;
        els.context.hidden = !context;
        const long = context ? context.left_percent < 50 : (turns || []).length >= LONG_CONVERSATION;
        els.compact.hidden = !canCompact || !long;
        els.compact.disabled = Boolean(busy);
        if (!context) return;

        const { used, window: limit, left_percent: left } = context;
        els.context.textContent =
            tr("context {left}% free — {used} of {limit} tokens used", {
                left, used: formatCount(used), limit: formatCount(limit),
            });
        // The short form a narrow screen shows instead, and only once the window is
        // more than half used — the same point at which compact turns up beside it.
        els.context.dataset.short = tr("{left}% free", { left });
        els.context.classList.toggle("context--tight", left < 15);
        els.context.classList.toggle("context--roomy", left >= 50);
        // Offered once the conversation is using more than half the window; below
        // that there is nothing worth summarising.
    }

    // Warnings from the CLI — a refused request, a failed tool call — belong beside the
    // conversation, not in it. A count in the context bar, the detail behind a click,
    // and nothing at all once they have been read.
    const SEEN_NOTICES_KEY = "seenNotices";
    const SEEN_NOTICES_KEPT = 200;

    function noticeKey(notice) {
        return `${notice.at || ""}|${notice.kind}|${(notice.text || "").slice(0, 60)}`;
    }

    function seenNotices() {
        try {
            return new Set(JSON.parse(localStorage.getItem(SEEN_NOTICES_KEY)) || []);
        } catch {
            // Private mode, or something else wrote nonsense there: everything is new.
            return new Set();
        }
    }

    function rememberSeenNotices(keys) {
        try {
            const kept = [...keys].slice(-SEEN_NOTICES_KEPT);
            localStorage.setItem(SEEN_NOTICES_KEY, JSON.stringify(kept));
        } catch {
            // Nothing to do about it; they will read as new again next time.
        }
    }

    function renderNotices(incoming) {
        notices = incoming;
        const seen = seenNotices();
        const unread = notices.filter((notice) => !seen.has(noticeKey(notice)));

        // Hidden once they have all been read: a warning is worth one look, not a
        // permanent mark on the page.
        els.notices.hidden = unread.length === 0;
        els.noticesCount.textContent =
            unread.length === 1 ? tr("1 new notice") : tr("{count} new notices", { count: unread.length });
        if (!els.noticesOverlay.hidden) renderNoticesList();
    }

    function noticeElement(notice) {
        const row = make("div", unreadNotices.has(noticeKey(notice))
            ? "notice-row notice-row--new"
            : "notice-row");

        const head = make("p", "notice-row__head");
        head.textContent = [tr(notice.kind.replace(/_/g, " ")), notice.at && formatDate(notice.at)]
            .filter(Boolean)
            .join(" · ");

        const body = make("p", "notice-row__text", notice.text);

        row.append(head, body);
        return row;
    }

    function renderNoticesList() {
        // Newest first: the one that just happened is the one being looked for.
        els.noticesList.replaceChildren(...[...notices].reverse().map(noticeElement));
    }

    function closeNotices() {
        closeSheet(els.noticesOverlay, els.notices);
    }

    // The nodes of the transcript, each under what it says.
    let drawn = new Map();

    function renderChat(chat) {
        const turns = chat.turns || [];
        const pending = chat.pending || [];
        const failed = chat.failed;
        const running = pending.find((job) => job.status === "running");
        runningTurn = running ? running.id : null;
        const queued = pending.filter((job) => job !== running);

        renderTitle(chat);
        els.transcriptEmpty.hidden = turns.length > 0 || pending.length > 0 || Boolean(failed);

        const nodes = new Map();
        // What is on the page and still true stays as it is: rebuilt on every poll, it lost the
        // reader's selection and the keyboard's place each time.
        const add = (key, build) => {
            const name = `${nodes.size} ${key}`;
            nodes.set(name, drawn.get(name) || build());
            return nodes.get(name);
        };
        const addTurn = (role, text, at, bad = false) => add(
            JSON.stringify([role, text, at && formatDate(at), bad]),
            () => turnElement(role, text, at, bad),
        );
        for (const { role, text, at } of turns) addTurn(role, text, at);

        // The CLI writes the user message into its transcript as soon as the turn
        // starts, so rendering the running job's prompt as well showed it twice.
        // Not one of the messages said to the turn after its prompt.
        const said = (running || failed || {}).messages || [];
        // After a restart of the add-on only the transcript knows what the agent has read.
        const read = (m) => m.heard || turns.some((t) => t.role === "user"
            && t.text.trim() === m.text && new Date(t.at) >= new Date(m.at));
        const later = said.filter(read);
        const users = turns.filter((t) => t.role === "user").reverse();
        const own = users.findIndex(
            (t, index) => index >= later.length || !later.some((m) => t.text.includes(m.text)),
        );
        const lastUser = users[own];
        // An agent may be told the prompt in other words, but not before its turn began.
        const isPromptOf = (job) => Boolean(lastUser)
            && (lastUser.text.trim() === (job.prompt || "").trim()
                || Boolean(job.started_at) && new Date(lastUser.at) >= new Date(job.started_at));
        if (running && !running.command) {
            if (!isPromptOf(running)) addTurn("user", running.prompt, running.created_at);
            showPartial(
                add(`working ${running.id} ${running.paused}`, () => workingElement(running)),
                running.partial || "",
            );
        } else if (running) {
            add(`command ${running.id}`, () => commandNotice(running, true));
        }

        if (failed && !running) {
            if (failed.command) {
                add(`failed ${failed.id}`, () => commandNotice(failed, false));
            } else {
                if (!isPromptOf(failed)) addTurn("user", failed.prompt, failed.created_at);
                const lost = said.filter((m) => !read(m));
                for (const { text, at } of lost) addTurn("user", text, at);
                const reason = failed.error || tr("The run failed.");
                const note = tr("The agent had not read what you said last; send it again.");
                addTurn("agent", lost.length ? `${reason}\n${note}` : reason,
                        failed.finished_at, true);
            }
        }

        // Whether to follow the text as it is written is the reader's call, not
        // ours: scrolling up to re-read something used to be undone a moment later
        // by the next poll, which forced the view down for as long as the turn ran.
        const following = followTail || atTail();

        for (const [key, node] of drawn) if (!nodes.has(key)) node.remove();
        drawn = nodes;
        let last = els.transcriptEmpty;
        for (const node of nodes.values()) {
            if (last.nextElementSibling !== node) last.after(node);
            last = node;
        }

        renderQueue(queued, ((running || {}).messages || []).filter((m) => !m.heard));
        renderContext(chat, Boolean(running));
        renderNotices(chat.notices || []);
        // The bar carries both, and either one on its own is reason to show it.
        els.contextbar.hidden = !chat.context && notices.length === 0 && els.compact.hidden;

        // Only now: the rows above take their height from the transcript.
        if (following) scrollToTail();
        els.toLatest.hidden = following || (turns.length === 0 && !running);
        return pending.length > 0;
    }

    // The conversation's own name, which the agent chose unless one was set by
    // hand. Editable in place, the same way as in the history list.
    function renderTitle(chat) {
        if (titleEditing) return;
        currentSession = chat.session || null;
        els.chatTitle.textContent = chat.title || (chat.session ? tr("Untitled") : tr("New conversation"));
        els.chatTitle.disabled = !chat.session;
        els.chatTitle.title = chat.session
            ? tr("{title} — click to rename", { title: els.chatTitle.textContent })
            : "";
    }

    function titleInput(title, label) {
        const input = document.createElement("input");
        input.type = "text";
        input.value = title;
        input.maxLength = 120;
        input.setAttribute("aria-label", label);
        return input;
    }

    function startTitleEdit() {
        if (!currentSession || titleEditing) return;
        titleEditing = true;

        const form = make("form", "title__form");

        const input = titleInput(els.chatTitle.textContent.trim(), tr("Conversation name"));

        form.append(input);
        els.chatTitle.replaceWith(form);
        input.focus();
        input.select();

        const finish = () => {
            titleEditing = false;
            form.replaceWith(els.chatTitle);
            loadChat();
        };

        form.addEventListener("submit", async (event) => {
            event.preventDefault();
            const title = input.value.trim();
            if (!title || title === els.chatTitle.textContent.trim()) return finish();
            input.disabled = true;
            try {
                await post("chat/rename", { session: currentSession, title });
                els.chatTitle.textContent = title;
            } catch (error) {
                showError(tr("Could not rename: {error}", { error: error.message }));
            }
            finish();
        });

        input.addEventListener("keydown", (event) => {
            if (event.key === "Escape") {
                event.stopPropagation();
                finish();
            }
        });
        input.addEventListener("blur", () => {
            if (titleEditing) form.requestSubmit();
        });
    }

    els.chatTitle.addEventListener("click", startTitleEdit);

    // The assistant side of a turn in progress: the text as it arrives, with a stop
    // control, and pulsing dots until the first words come through.
    function workingElement(job) {
        const turn = make("article", "turn turn--agent turn--working");
        // Read out once it is finished, not at every word.
        turn.setAttribute("aria-live", "off");

        const head = make("header", "turn__head");

        const who = make("span", "turn__who", tr("agent"));

        const pill = document.createElement("span");
        // A frozen turn is not a working one, and saying "working" about something that
        // will not move for hours leaves the only exit — cancel — as the obvious action,
        // which discards exactly what the freeze was protecting.
        pill.className = job.paused ? "pill is-paused" : "pill is-running";
        pill.textContent = job.paused ? tr("paused") : tr("working");

        const cancel = make("button", "ghost ghost--danger", tr("cancel"));
        cancel.type = "button";
        cancel.title = tr("Stops this turn — the same as pressing Esc in the terminal");
        cancel.addEventListener("click", () => cancelTurn(job.id, cancel));

        head.append(who, pill);
        if (job.paused) {
            const letGo = make("button", "ghost", tr("let it go"));
            letGo.type = "button";
            letGo.title = tr("Carries on from where it stopped, whatever the allowance says");
            letGo.addEventListener("click", async () => {
                letGo.disabled = true;
                try {
                    await api(`jobs/${encodeURIComponent(job.id)}/resume`, { method: "POST" });
                } catch (error) {
                    showError(tr("Could not let it go: {error}", { error: error.message }));
                }
                letGo.disabled = false;
                loadChat();
            });
            head.append(letGo);
        }
        head.append(cancel);

        const body = make("div", "turn__body turn__body--working");
        body.append(make("span", ""), make("span", ""), make("span", ""));

        turn.append(head, body);
        return turn;
    }

    function showPartial(turn, text) {
        const body = turn.querySelector(".turn__body");
        if (body.textContent === text) return;
        body.className = "turn__body";
        body.replaceChildren(text, make("span", "caret"));
    }

    // Shared by the button and by Esc, which is what the terminal uses.
    async function cancelTurn(id, button) {
        if (button) {
            button.disabled = true;
            button.textContent = tr("cancelling…");
        }
        try {
            await api(`jobs/${encodeURIComponent(id)}/cancel`, { method: "POST" });
        } catch (error) {
            showError(tr("Could not cancel: {error}", { error: error.message }));
            if (button) {
                button.disabled = false;
                button.textContent = tr("cancel");
            }
        }
        loadChat();
    }

    function commandNotice(job, busy) {
        const note = make("p", "command-note");
        note.textContent = busy
            ? tr("Compacting…")
            : tr("{command} failed: {error}", {
                command: job.command, error: job.error || tr("no detail given"),
            });
        if (!busy) note.classList.add("command-note--error");
        return note;
    }

    // Queued messages sit below the transcript, visibly not yet the agent's: it has not
    // seen them, and will pick them up in order when the current turn finishes.
    function renderQueue(queued, unheard) {
        // Drawn again only when it has changed, for the same reason as the transcript.
        const waiting = [...unheard, ...queued].map((each) => `${each.id} ${each.status}`).join();
        if (els.queue.dataset.waiting === waiting) return;
        els.queue.dataset.waiting = waiting;
        if (!waiting) {
            els.queue.hidden = true;
            els.queue.replaceChildren();
            return;
        }
        const heading = make("p", "rule-label",
                             tr("{count} waiting — not seen by the agent yet",
                                { count: unheard.length + queued.length }));

        // Said to the turn already, so there is no taking it back.
        const said = unheard.map(({ text }) => {
            const item = make("div", "queued");
            item.append(make("span", "queued__text", text));
            return item;
        });

        const items = queued.map((job) => {
            const item = make("div", "queued");

            const text = make("span", "queued__text", job.prompt);

            const drop = make("button", "ghost ghost--danger", tr("remove"));
            drop.type = "button";
            drop.addEventListener("click", async () => {
                drop.disabled = true;
                try {
                    const path = `jobs/${encodeURIComponent(job.id)}`;
                    // The server deletes nothing that may still start.
                    if (job.status === "queued") await api(`${path}/cancel`, { method: "POST" });
                    await api(path, { method: "DELETE" });
                    loadChat();
                } catch (error) {
                    showError(tr("Could not remove: {error}", { error: error.message }));
                    drop.disabled = false;
                }
            });

            item.append(text, drop);
            return item;
        });

        els.queue.replaceChildren(heading, ...said, ...items);
        els.queue.hidden = false;
    }

    async function loadChat() {
        try {
            const chat = await api("chat");
            chatFailures = 0;
            showAgent(chat.agent);
            const busy = renderChat(chat);
            scheduleChat(busy ? 1200 : 0);
        } catch (error) {
            // A blip must not stop tracking a reply that is still coming.
            if (++chatFailures >= POLL_FAILURES_ALLOWED) {
                showError(tr("Lost track of the conversation: {error}", { error: error.message }));
                scheduleChat(0);
            } else {
                scheduleChat(1200);
            }
        }
    }

    function scheduleChat(period) {
        if (chatTimer) clearTimeout(chatTimer);
        chatTimer = period ? setTimeout(loadChat, period) : null;
    }

    els.composer.addEventListener("submit", async (event) => {
        event.preventDefault();
        const prompt = els.prompt.value.trim();
        // Enter submits whether or not the button is disabled.
        if (!prompt || els.send.disabled) return;

        els.send.disabled = true;
        try {
            await post("chat", {
                prompt,
                agent,
                model: els.model.value.trim() || undefined,
                effort: els.effort.value || undefined,
                permission_mode: els.mode.value || undefined,
            });
            // Anything else in there by now is the next message.
            if (els.prompt.value.trim() === prompt) els.prompt.value = "";
            scrollToTail();
            loadChat();
            loadHealth();
        } catch (error) {
            showError(tr("Could not send: {error}", { error: error.message }));
        } finally {
            els.send.disabled = false;
        }
    });

    // Enter sends, Shift+Enter breaks the line. Deliberately not bound while a
    // composition is in progress, or an IME's Enter would submit half a word.
    els.prompt.addEventListener("keydown", (event) => {
        if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
        event.preventDefault();
        els.composer.requestSubmit();
    });

    els.compact.addEventListener("click", async () => {
        els.compact.disabled = true;
        try {
            await api("chat/compact", { method: "POST" });
            loadChat();
        } catch (error) {
            showError(tr("Could not compact: {error}", { error: error.message }));
            els.compact.disabled = false;
        }
    });

    els.newChat.addEventListener("click", async () => {
        try {
            await api("chat/new", { method: "POST" });
            els.prompt.focus();
            loadChat();
        } catch (error) {
            showError(tr("Could not start a new conversation: {error}", { error: error.message }));
        }
    });

    // ------------------------------------------------------------------ history //

    function renderHistory() {
        const query = els.historySearch.value.trim().toLowerCase();
        const matches = query
            ? sessions.filter((s) =>
                  `${s.title} ${s.preview}`.toLowerCase().includes(query),
              )
            : sessions;

        els.historyEmpty.hidden = matches.length > 0;
        els.historyList.replaceChildren(
            ...matches.map((session) => {
                const item = make("button", "session");
                item.type = "button";

                const title = make("span", "session__title", session.title);

                const meta = make("span", "session__meta",
                                  `${tr("{messages} messages", session)} · ${formatDate(session.updated_at)}`);

                item.append(title, meta);
                item.addEventListener("click", async () => {
                    try {
                        await post("chat/resume", { session: session.id });
                        closeHistory();
                        loadChat();
                    } catch (error) {
                        showError(tr("Could not resume: {error}", { error: error.message }));
                    }
                });

                const row = make("div", "session__row");

                // Renaming sits outside the row's button: a control inside a button is
                // not valid markup, and clicking it must not also resume.
                const rename = iconButton("rename", tr("Rename this conversation"),
                                          "session__act");
                rename.addEventListener("click", () => startRename(row, session));

                // Deleting takes two presses, and the button says which press it is on:
                // there is no undo, and the transcript is the whole conversation.
                const drop = iconButton("delete", tr("Delete this conversation"),
                                        "session__act icon--danger");
                let armed = null;
                const disarm = () => {
                    armed = null;
                    drop.replaceChildren(iconSvg("delete"));
                    drop.title = tr("Delete this conversation");
                    drop.setAttribute("aria-label", drop.title);
                    drop.classList.remove("is-armed");
                };
                drop.addEventListener("click", async (event) => {
                    // The second half of a double tap was not an answer to the question.
                    if (event.detail > 1) return;
                    if (!armed) {
                        drop.textContent = tr("delete?");
                        drop.title = tr("Press again to delete — there is no undo");
                        drop.setAttribute("aria-label", drop.title);
                        drop.classList.add("is-armed");
                        // Disarmed on its own: a button left saying "sure?" is a trap for
                        // whoever comes back to the page later.
                        armed = window.setTimeout(disarm, 5000);
                        return;
                    }
                    window.clearTimeout(armed);
                    armed = null;
                    drop.disabled = true;
                    try {
                        await api(`chat/sessions/${encodeURIComponent(session.id)}`,
                                  { method: "DELETE" });
                        await refreshSessions();
                        loadChat();
                    } catch (error) {
                        showError(tr("Could not delete: {error}", { error: error.message }));
                        drop.disabled = false;
                        disarm();
                    }
                });

                row.append(item, rename, drop);
                return row;
            }),
        );
    }

    function startRename(row, session) {
        const form = make("form", "session__renameform");

        const input = titleInput(session.title, tr("New title"));

        const save = make("button", "ghost", tr("save"));
        save.type = "submit";

        form.append(input, save);
        row.replaceChildren(form);
        input.focus();
        input.select();

        form.addEventListener("submit", async (event) => {
            event.preventDefault();
            const title = input.value.trim();
            if (!title || title === session.title) return renderHistory();
            save.disabled = true;
            save.textContent = tr("saving…");
            try {
                await post("chat/rename", { session: session.id, title });
                session.title = title;
                renderHistory();
                refreshSessions();
            } catch (error) {
                showError(tr("Could not rename: {error}", { error: error.message }));
                renderHistory();
            }
        });

        input.addEventListener("keydown", (event) => {
            if (event.key === "Escape") {
                event.stopPropagation();
                renderHistory();
            }
        });
    }

    async function refreshSessions() {
        try {
            const data = await api("chat/sessions");
            sessions = data.sessions || [];
            if (!els.overlay.hidden) renderHistory();
        } catch {
            // The overlay may well be closed by now; nothing to report.
        }
    }

    function closeHistory() {
        closeSheet(els.overlay, els.history);
    }

    els.history.addEventListener("click", async () => {
        openSheet(els.overlay);
        els.historySearch.value = "";
        els.historyList.replaceChildren();
        els.historySearch.focus();
        try {
            const data = await api("chat/sessions");
            sessions = data.sessions || [];
            renderHistory();
        } catch (error) {
            closeHistory();
            showError(tr("Could not list conversations: {error}", { error: error.message }));
        }
    });

    els.historySearch.addEventListener("input", renderHistory);
    els.historyClose.addEventListener("click", closeHistory);
    els.overlay.addEventListener("click", (event) => {
        if (event.target === els.overlay) closeHistory();
    });

    els.notices.addEventListener("click", () => {
        // What is new is worked out before they are marked as read, so the list that
        // opens can still show which ones you had not seen.
        const seen = seenNotices();
        unreadNotices = new Set(
            notices.map(noticeKey).filter((key) => !seen.has(key)),
        );

        openSheet(els.noticesOverlay);
        renderNoticesList();
        els.noticesClose.focus();

        for (const notice of notices) seen.add(noticeKey(notice));
        rememberSeenNotices(seen);
        // The conversation is only polled while a turn is running, so the count is
        // brought up to date here rather than waiting for a redraw that may not come.
        renderNotices(notices);
    });
    els.noticesClose.addEventListener("click", closeNotices);
    els.noticesOverlay.addEventListener("click", (event) => {
        if (event.target === els.noticesOverlay) closeNotices();
    });

    // ---------------------------------------------------------------------- menu //

    // Below the breakpoint the actions live behind one button. The panel is the same
    // element either way — the stylesheet decides whether it is a row or a drop-down,
    // so there is no second copy of the buttons to keep in step.
    function closeMenu() {
        els.drawer.classList.remove("is-open");
        els.menu.setAttribute("aria-expanded", "false");
    }

    els.menu.addEventListener("click", (event) => {
        event.stopPropagation();
        const open = els.drawer.classList.toggle("is-open");
        els.menu.setAttribute("aria-expanded", String(open));
    });

    // Anything chosen inside it, or any click outside, puts it away again.
    els.tools.addEventListener("click", (event) => {
        if (event.target.closest("button, a")) closeMenu();
    });
    document.addEventListener("click", (event) => {
        // The backdrop is the drawer itself, so a tap anywhere but the card or the
        // button that opened it puts the drawer away.
        if (!els.tools.contains(event.target) && event.target !== els.menu) closeMenu();
    });

    document.addEventListener("keydown", (event) => {
        if (event.key !== "Escape") return;
        // A sheet first, then the running turn — the same thing Esc does in the
        // terminal, and the only way to stop a long stream from the keyboard.
        if (els.drawer.classList.contains("is-open")) closeMenu();
        else if (!els.overlay.hidden) closeHistory();
        else if (!els.noticesOverlay.hidden) closeNotices();
        else if (!els.settings.hidden) closeSettings();
        else if (runningTurn) cancelTurn(runningTurn, null);
    });

    // ----------------------------------------------------------------- settings //

    // The tabs and the panes they control are listed once, in the page itself.
    const TABS = els.settings.querySelectorAll("[role=tab]");

    function showTab(which) {
        for (const tab of TABS) {
            const active = tab.id === `tab-${which}`;
            $(tab.getAttribute("aria-controls")).hidden = !active;
            tab.classList.toggle("is-active", active);
            tab.setAttribute("aria-selected", String(active));
        }
        if (which === "mcp") loadMcp();
        if (which === "agents") loadAgents();
        if (which in EDITORS) EDITORS[which].open();
        if (which === "usage") loadUsage();
        if (which === "updates") {
            // The binary's resolved path is the one fact /health does not carry.
            loadVersionDetail().catch(() => {
                els.uBinary.textContent = "";
            });
        }
    }

    function setStatus(status, message, tone = "") {
        status.textContent = message;
        status.className = tone ? `hint hint--${tone}` : "hint";
    }

    function closeSettings() {
        closeSheet(els.settings, els.settingsOpen);
        // Closed with the ticks as they were: that is an answer too.
        if (!agentsChosen) chooseAgents([...els.agent.options].map((option) => option.value).filter(Boolean));
    }

    els.settingsOpen.addEventListener("click", () => {
        openSheet(els.settings);
        showTab("usage");
        $("tab-usage").focus();
        loadSkills();
    });

    els.settingsClose.addEventListener("click", closeSettings);
    for (const tab of TABS) {
        tab.addEventListener("click", () => showTab(tab.id.slice("tab-".length)));
    }

    els.settings.addEventListener("click", (event) => {
        if (event.target === els.settings) closeSettings();
    });

    // ------------------------------------------------------------------- agents //

    function openAgents() {
        agentsAsked = true;
        if (els.settings.hidden) openSheet(els.settings);
        showTab("agents");
        $("tab-agents").focus();
    }

    function agentState(each) {
        if (!each.enabled) return "";
        if (each.updating) return tr("Downloading…");
        if (each.error) return tr("Could not be downloaded, and is tried again in a few minutes: {error}", each);
        if (!each.version) return tr("Waiting for the download");
        return each.logged_in ? tr("Ready, version {version}", each) : tr("Downloaded; now sign in");
    }

    function makeSwitch(label, on) {
        const control = make("label", "switch");
        const input = document.createElement("input");
        input.type = "checkbox";
        input.checked = on;
        input.setAttribute("aria-label", label);
        const track = make("span", "switch__track");
        track.setAttribute("aria-hidden", "true");
        control.append(input, track);
        return { control, input };
    }

    function agentRow(each) {
        const row = make("div", each.enabled ? "mcp" : "mcp mcp--off");

        const { control, input } = makeSwitch(each.name, each.enabled);
        input.value = each.id;
        input.addEventListener("change", () => {
            const boxes = [...els.agentsList.querySelectorAll("input")];
            chooseAgents(boxes.filter((box) => box.checked).map((box) => box.value));
        });

        const text = make("div", "mcp__text");
        text.append(make("span", "mcp__name", each.name), make("span", "mcp__summary", tr(each.about)));
        const state = agentState(each);
        if (state) {
            const bad = each.error && !each.updating;
            text.append(make("span", bad ? "agents__state is-bad" : "agents__state", state));
        }
        row.append(control, text);
        if (each.version && !each.logged_in) {
            const link = make("a", "ghost", tr("Sign in"));
            link.href = signInAddress(each.id);
            link.target = "_blank";
            link.rel = "noopener";
            link.setAttribute("aria-label", tr("Sign in to {name}", each));
            row.append(link);
        }
        return row;
    }

    function renderAgentList({ agents, chosen }) {
        els.agentsWelcome.hidden = chosen;
        // Drawn again only when something changed, or a link would vanish under the finger.
        const drawn = JSON.stringify(agents);
        if (els.agentsList.dataset.drawn === drawn) return;
        const held = els.agentsList.contains(document.activeElement) && document.activeElement.value;
        els.agentsList.dataset.drawn = drawn;
        els.agentsList.replaceChildren(...agents.map(agentRow));
        if (held) els.agentsList.querySelector(`input[value="${held}"]`).focus();
    }

    // Asked again for as long as it is looked at: downloads end and people sign in.
    async function loadAgents() {
        clearTimeout(agentsTimer);
        if (els.settings.hidden || $("pane-agents").hidden) return;
        try {
            renderAgentList(await api("agents"));
            if (agentsLost) setStatus(els.agentsStatus, "");
            agentsLost = false;
        } catch (error) {
            agentsLost = true;
            setStatus(els.agentsStatus,
                      tr("Cannot reach the add-on API: {error}", { error: error.message }), "bad");
        }
        agentsTimer = setTimeout(loadAgents, 3000);
    }

    async function chooseAgents(enabled) {
        agentsChosen = true;
        try {
            const answer = await api("agents", {
                method: "PUT",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ enabled }),
            });
            setStatus(els.agentsStatus, "");
            renderAgentList(answer);
        } catch (error) {
            // Back to what is true: the tick was refused.
            els.agentsList.dataset.drawn = "";
            setStatus(els.agentsStatus, error.message, "bad");
            loadAgents();
        }
        // The one on show may be the one that went off.
        await loadChat();
        loadHealth();
    }

    els.agentsDone.addEventListener("click", closeSettings);

    // ------------------------------------------------------------------- skills //

    function skillRow(skill) {
        // <details> rather than a hand-rolled accordion: keyboard and screen-reader
        // behaviour come free, and a shared `name` makes the group exclusive in
        // browsers that support it while degrading to independent toggles elsewhere.
        const item = make("details", "skill");
        item.setAttribute("name", "skill");

        const head = make("summary", "skill__head");

        const name = make("span", "skill__name", skill.name);

        const meta = make("span", "skill__meta");
        meta.textContent = [
            tr("{files} files", skill),
            formatBytes(skill.bytes),
            formatDate(skill.updated_at),
        ].join(" · ");

        head.append(name, meta);

        if (!skill.has_skill_md) {
            head.append(make("span", "skill__warn", tr("no SKILL.md")));
        }
        item.append(head);

        const body = make("div", "skill__body");

        body.append(make("p", "skill__desc",
                         skill.description || tr("No description in this skill's frontmatter.")));

        const actions = make("div", "skill__actions");

        const download = make("a", "ghost", tr("download"));
        download.href = `api/${mine(`skills/${encodeURIComponent(skill.name)}/archive`)}`;
        actions.append(download);

        const reuse = make("button", "ghost", tr("replace"));
        reuse.addEventListener("click", () => {
            // An upload replaces whatever its SKILL.md names, so this is a shortcut to
            // the picker rather than a mode. Say which one it is meant for.
            els.dropText.textContent = tr("Choose a .tar.gz — it replaces whatever its SKILL.md names");
            els.file.click();
        });
        actions.append(reuse);

        // Two steps instead of confirm(): a modal dialog blocks the page. The first
        // click arms the button and it shows a tick; the second deletes.
        const remove = make("button", "ghost ghost--danger", tr("delete"));
        let armed = false;
        const disarm = () => {
            armed = false;
            remove.textContent = tr("delete");
            remove.classList.remove("ghost--armed");
        };
        remove.addEventListener("click", async () => {
            if (!armed) {
                armed = true;
                remove.replaceChildren(iconSvg("confirm"), tr("confirm"));
                remove.classList.add("ghost--armed");
                setTimeout(() => {
                    if (armed) disarm();
                }, 4000);
                return;
            }
            remove.disabled = true;
            try {
                await api(`skills/${encodeURIComponent(skill.name)}`, { method: "DELETE" });
                await Promise.all([loadSkills(), loadHealth()]);
            } catch (error) {
                showError(tr("Could not delete {name}: {error}", { name: skill.name, error: error.message }));
                remove.disabled = false;
            }
        });
        actions.append(remove);

        body.append(actions);
        item.append(body);
        return item;
    }

    async function loadSkills() {
        try {
            const answer = await ask("skills");
            if (!answer) return;
            const { skills } = answer;
            els.list.replaceChildren(...skills.map(skillRow));
            els.listEmpty.hidden = skills.length > 0;
        } catch (error) {
            showError(tr("Could not list skills: {error}", { error: error.message }));
        }
    }

    // ------------------------------------------------------------------- upload //

    function clearPick() {
        picked = null;
        els.file.value = "";
        els.drop.classList.remove("is-loaded");
        els.dropText.innerHTML = DROP_DEFAULT;
        syncUploadButton();
    }

    function pickFile(file) {
        // `accept` on the input only filters the picker dialog; a file dropped on the
        // area went through whatever it was, to be refused by the server after the
        // whole upload had been sent.
        if (!/\.(tar\.gz|tgz|gz)$/i.test(file.name)) {
            showError(tr("{name} is not a .tar.gz. A skill is uploaded as a gzipped tar.", { name: file.name }));
            return;
        }
        if (file.size > MAX_UPLOAD) {
            showError(tr("{name} is {size}; the limit is 256 mb.", { name: file.name, size: formatBytes(file.size) }));
            return;
        }
        showError("");
        picked = file;
        els.dropText.textContent = `${file.name} · ${formatBytes(file.size)}`;
        els.drop.classList.add("is-loaded");
        syncUploadButton();
    }

    function syncUploadButton() {
        els.upload.disabled = !picked;
    }

    els.file.addEventListener("change", () => {
        if (els.file.files.length) pickFile(els.file.files[0]);
    });

    for (const event of ["dragenter", "dragover"]) {
        els.drop.addEventListener(event, (e) => {
            e.preventDefault();
            els.drop.classList.add("is-over");
        });
    }

    for (const event of ["dragleave", "drop"]) {
        els.drop.addEventListener(event, () => els.drop.classList.remove("is-over"));
    }

    els.drop.addEventListener("drop", (e) => {
        e.preventDefault();
        if (e.dataTransfer.files.length) pickFile(e.dataTransfer.files[0]);
    });

    els.upload.addEventListener("click", async () => {
        els.upload.disabled = true;
        els.upload.textContent = tr("Installing…");
        try {
            // No name: the server reads it from the archive's SKILL.md.
            await api("skills", {
                method: "POST",
                headers: { "Content-Type": "application/gzip" },
                body: picked,
            });
            clearPick();
            await Promise.all([loadSkills(), loadHealth()]);
        } catch (error) {
            showError(tr("Upload failed: {error}", { error: error.message }));
        } finally {
            els.upload.textContent = tr("Install skill");
            syncUploadButton();
        }
    });

    // ------------------------------------------------------------ file editors //

    // Three files, one behaviour: read it, say what state it is in, save it back. The settings
    // have an address of their own, where the server looks at the rules inside as well.
    function fileEditor(key, address = `files/${key}`) {
        const text = $(`${key}-text`);
        const status = $(`${key}-status`);
        const path = $(`${key}-path`);
        const saveButton = $(`${key}-save`);
        const format = $(`${key}-format`);
        // As last read or saved: a text that differs from it is somebody's work.
        let known = "";
        // Some agents keep theirs in TOML, which only the server can check.
        let json = Boolean(format);

        const editor = {
            open: () => {
                if (text.value === known) return editor.load();
                setStatus(status, tr("Your changes are not saved yet."));
            },

            forget: () => {
                known = text.value = "";
                // Nothing to save before the other agent's own file is here.
                saveButton.disabled = true;
            },

            load: async () => {
                try {
                    const file = await ask(address);
                    if (!file) return;
                    text.value = file.text ?? JSON.stringify(file.settings, null, 2);
                    known = text.value;
                    if (format) {
                        json = file.kind !== "toml";
                        format.hidden = !json;
                    }
                    path.textContent = file.exists === false
                        ? tr("{path} — not written yet", file)
                        : file.path;
                    editor.validate();
                } catch (error) {
                    setStatus(status, error.message, "bad");
                    saveButton.disabled = true;
                }
            },

            // Markdown has nothing to validate, so the status is a character count;
            // JSON is checked as it is typed and Save stays out of reach until it
            // parses, rather than being accepted and failing at the server.
            validate: () => {
                if (!json) {
                    setStatus(status, tr("{count} characters", { count: text.value.length }));
                    saveButton.disabled = false;
                    return;
                }
                try {
                    const parsed = JSON.parse(text.value);
                    if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
                        throw new Error(tr("the top level must be a JSON object"));
                    }
                    setStatus(status, tr("Valid JSON."), "ok");
                    saveButton.disabled = false;
                } catch (error) {
                    setStatus(status, error.message, "bad");
                    saveButton.disabled = true;
                }
            },

            save: async () => {
                const label = saveButton.textContent;
                saveButton.disabled = true;
                saveButton.textContent = tr("Saving…");
                const sent = text.value;
                const asked = agent;
                let failure = null;
                try {
                    await api(mine(address), { method: "PUT", body: sent });
                } catch (error) {
                    failure = error.message;
                }
                saveButton.textContent = label;
                // The editor holds the file of another agent by now.
                if (asked !== agent) {
                    if (failure) showError(failure);
                    return;
                }
                if (failure === null) known = sent;
                setStatus(status, failure ?? tr("Saved."), failure === null ? "ok" : "bad");
                saveButton.disabled = false;
            },
        };

        text.addEventListener("input", editor.validate);
        saveButton.addEventListener("click", editor.save);
        $(`${key}-reload`).addEventListener("click", editor.load);
        if (format) {
            format.addEventListener("click", () => {
                try {
                    text.value = JSON.stringify(JSON.parse(text.value), null, 2);
                } catch {
                    // Nothing to reindent; validate has already said why.
                }
                editor.validate();
            });
        }
        return editor;
    }

    const EDITORS = {
        permissions: fileEditor("settings", "settings"),
        memory: fileEditor("memory"),
        config: fileEditor("config"),
    };

    // ---------------------------------------------------------------------- mcp //

    // Two groups, because where a server applies is the thing worth knowing about it:
    // one is available in every conversation, the other only in this working folder.
    const MCP_GROUPS = [
        { key: "user", heading: tr("Everywhere"), note: tr("available in every conversation") },
        {
            key: "folder",
            heading: tr("This folder only"),
            note: tr("configured for the folder the conversation runs in"),
        },
    ];

    function mcpRow(server) {
        const row = make("div", server.enabled ? "mcp" : "mcp mcp--off");

        const label = server.enabled ? tr("{name} is on", server) : tr("{name} is off", server);
        const { control, input } = makeSwitch(label, server.enabled);
        input.addEventListener("change", () => toggleMcp(server.name, input));

        const text = make("div", "mcp__text");

        const name = make("span", "mcp__name", server.name);
        name.title = server.name;

        const transport = make("span", "pill", server.transport);

        const summary = make("span", "mcp__summary", server.summary || tr("no command recorded"));

        text.append(name, transport, summary);
        row.append(control, text);
        return row;
    }

    function renderMcp(servers) {
        els.mcpEmpty.hidden = servers.length > 0;
        const blocks = [];

        for (const group of MCP_GROUPS) {
            const inGroup = servers.filter((server) =>
                group.key === "user" ? server.scope === "user" : server.scope !== "user",
            );
            if (!inGroup.length) continue;

            const heading = make("h3", "rule-label pane__sub", `${group.heading} — ${group.note}`);
            blocks.push(heading, ...inGroup.map(mcpRow));
        }

        els.mcpList.replaceChildren(...blocks);
    }

    async function loadMcp() {
        try {
            const answer = await ask("mcp");
            if (answer) renderMcp(answer.servers || []);
        } catch (error) {
            showError(tr("Could not read the MCP servers: {error}", { error: error.message }));
        }
    }

    async function toggleMcp(name, input) {
        const wanted = input.checked;
        input.disabled = true;
        try {
            await post(mine(`mcp/${encodeURIComponent(name)}`), { enabled: wanted });
        } catch (error) {
            showError(wanted
                ? tr("Could not switch {name} on: {error}", { name, error: error.message })
                : tr("Could not switch {name} off: {error}", { name, error: error.message }));
        }
        input.disabled = false;
        loadMcp();
    }

    // ------------------------------------------------------------------- update //

    els.uInstall.addEventListener("click", async () => {
        updateRequested = true;
        els.uInstall.disabled = true;
        els.uInstall.textContent = tr("Installing…");
        try {
            // Returns as soon as the install has been started; progress is polled.
            await api(mine("update"), { method: "POST" });
        } catch (error) {
            showError(tr("Could not start the update: {error}", { error: error.message }));
        }
        updateRequested = false;
        loadHealth();
    });

    // The only call that reaches the release channel, so it is on a button rather than
    // on the poll: nothing here should touch the network once a second.
    els.uCheck.addEventListener("click", async () => {
        els.uCheck.disabled = true;
        els.uCheck.textContent = tr("checking…");
        try {
            await loadVersionDetail({ refresh: true });
            await loadHealth();
        } catch (error) {
            showError(tr("Could not check for updates: {error}", { error: error.message }));
        }
        els.uCheck.textContent = tr("check now");
        els.uCheck.disabled = false;
    });

    // ------------------------------------------------------------------- usage //

    /** "in 2 hr 16 min", or "in 3 days" — how long until a window comes back. */
    function untilWhen(value) {
        const when = new Date(value);
        if (Number.isNaN(when.getTime())) return "";
        const minutes = Math.round((when.getTime() - Date.now()) / 60000);
        if (minutes <= 0) return tr("any moment now");
        if (minutes < 60) return tr("in {minutes} min", { minutes });
        if (minutes < 60 * 24) {
            const hours = Math.floor(minutes / 60);
            const rest = minutes % 60;
            return rest ? tr("in {hours} hr {rest} min", { hours, rest }) : tr("in {hours} hr", { hours });
        }
        const days = Math.round(minutes / (60 * 24));
        return days === 1 ? tr("in 1 day") : tr("in {days} days", { days });
    }

    // How full is worth noticing, whatever the add-on is set to stop at: two thirds gone
    // is worth a glance, nine tenths is worth a plan.
    const AMBER_FROM = 70;
    const RED_FROM = 90;

    function showWindow(kind, window, threshold) {
        const [figure, bar, mark, when] = ["figure", "bar", "mark", "when"]
            .map((part) => $(`usage-${kind}-${part}`));
        if (!window) {
            figure.textContent = "—";
            bar.style.width = "0";
            when.textContent = tr("not reported");
            mark.hidden = true;
            return;
        }
        const percent = Number(window.percent) || 0;
        // Red for either reason: nearly nothing left, or past the figure the add-on stops
        // at — which is why nothing is running, whatever the figure happens to be.
        const stopped = threshold > 0 && percent >= threshold;
        const spent = percent >= RED_FROM || stopped;
        figure.textContent = tr("{percent}% used", { percent });
        bar.style.width = `${Math.min(100, percent)}%`;
        bar.classList.toggle("meter__fill--close", !spent && percent >= AMBER_FROM);
        bar.classList.toggle("meter__fill--spent", spent);
        // Where the guard stands, on the same line as what is used.
        mark.hidden = !(threshold > 0 && threshold < 100);
        mark.style.left = `${Math.min(100, Math.max(0, threshold))}%`;
        mark.title = tr("Work stops at {threshold}%", { threshold });
        const local = new Date(window.resets_at);
        // The day and the hour, on Home Assistant's clock: nobody plans around a second,
        // and nobody reads a reset time in another country's zone.
        const stamp = Number.isNaN(local.getTime()) ? "" : local.toLocaleString(CLOCK, {
            day: "numeric", month: "short", hour: "2-digit", minute: "2-digit",
            timeZone: houseZone,
        });
        const resets = stamp
            ? `${tr("Resets {when}", { when: untilWhen(window.resets_at) })} · ${stamp}`
            : tr("reset time not reported");
        when.textContent = stopped ? `${tr("Work is held until this resets")} · ${resets}` : resets;
        when.classList.toggle("hint--bad", stopped);
    }

    function balanceNote(balance) {
        const money = (part) => balance
            .filter((each) => Number(each[part]) > 0)
            .map((each) => Number(each[part]).toLocaleString(CLOCK, { style: "currency", currency: each.currency }))
            .join(" + ");
        const granted = money("granted");
        return [
            tr("Left on the balance: {sum}.", { sum: money("topped_up") || "0" }),
            granted && tr("Given by the service, besides: {sum}.", { sum: granted }),
            tr("This agent is paid by use, and nothing here stops its work before the balance runs out."),
        ].filter(Boolean).join(" ");
    }

    function usageNote(usage) {
        if (usage.balance) return balanceNote(usage.balance);
        if (usage.code === "no_allowance") {
            return tr("This agent does not say how much of its plan is used, so nothing stops its work.");
        }
        if (!usage.available) {
            return [
                tr("The plan's allowance could not be read: {reason}.",
                   { reason: usage.reason || tr("no reason given") }),
                // A refusal for asking too often is not a sign-in problem, and saying so
                // sends somebody to the terminal for nothing.
                usage.retry_at
                    ? tr("The add-on will try again {when}.", { when: untilWhen(usage.retry_at) })
                    : tr("Signing in again in the terminal usually fixes it."),
                tr("Work is never held back on a reading that cannot be had."),
            ].join(" ");
        }
        if (usage.enough) return "";
        return tr("Over the figure this add-on stops at: a new turn is refused, and a running one is frozen where it stands until the window resets.");
    }

    function usageRule({ session, week }, stops) {
        let rule = "";
        if (week?.days) {
            rule = tr("Work stops at {week}% of the {days}-day allowance.", { ...stops, days: week.days });
        } else if (session && week) {
            rule = tr("Work stops at {session}% of the five-hour window or {week}% of the week — whichever comes first.", stops);
        } else if (week) {
            rule = tr("Work stops at {week}% of the week.", stops);
        } else if (session) {
            rule = tr("Work stops at {session}% of the five-hour window.", stops);
        }
        return `${rule} ${tr("Set in the add-on's configuration.")}`;
    }

    async function loadUsage({ refresh = false } = {}) {
        els.usageRefresh.disabled = true;
        try {
            const usage = await ask(`usage${refresh ? "?refresh" : ""}`);
            if (!usage) return;
            const { session, week } = usage.thresholds || {};
            const stops = { session: Number(session) || 100, week: Number(week) || 100 };
            const none = usage.code === "no_allowance";
            els.usageNote.textContent = usageNote(usage);
            els.usageNote.classList.toggle("hint--bad", usage.available && !usage.enough);
            // An agent whose plan has no five-hour window shows no empty place for one.
            for (const kind of ["session", "week"]) {
                $(`usage-${kind}`).hidden = none || (usage.available && !usage[kind]);
                showWindow(kind, usage[kind], stops[kind]);
            }
            const checked = new Date(usage.checked_at);
            els.usageChecked.textContent = Number.isNaN(checked.getTime())
                ? "" : tr("Last read {when}", { when: checked.toLocaleTimeString(CLOCK, { timeZone: houseZone }) });
            const days = usage.week?.days;
            $("usage-week-name").textContent = days ? tr("{days} days", { days }) : tr("This week");
            els.usageRule.textContent = usage.available ? usageRule(usage, stops) : "";
        } catch (error) {
            els.usageNote.textContent = String(error.message || error);
            els.usageNote.classList.add("hint--bad");
        } finally {
            els.usageRefresh.disabled = false;
        }
    }

    els.usageRefresh.addEventListener("click", () => loadUsage({ refresh: true }));


    // Coming back to a page that was left open: the figure may have moved a great deal.
    document.addEventListener("visibilitychange", () => {
        if (document.visibilityState !== "visible") return;
        refreshLimits({ force: true });
        // Whoever comes back may have been signing in.
        loadHealth();
    });

    async function loadVersionDetail({ refresh = false } = {}) {
        const version = await ask(`version${refresh ? "?refresh" : ""}`);
        if (!version) return;
        els.uBinary.textContent = version.binary
            ? tr("Running {binary}", version)
            : tr("Not installed yet.");
        els.uAvailable.textContent = version.available || tr("not checked");
        els.uAvailable.classList.toggle("is-ok", Boolean(version.update_available));
    }

    // -------------------------------------------------------------------- start //

    els.refresh.addEventListener("click", () => {
        loadSkills();
        loadHealth();
    });

    // The conversation says whose it is, and that sets off everything about the agent.
    loadChat();
    scheduleHealth(20000);
})();
