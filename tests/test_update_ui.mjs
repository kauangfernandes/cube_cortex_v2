import assert from "node:assert/strict";
import test from "node:test";
import { initializeUpdateUI } from "../app/static/js/update_ui.js";

function setup(t, requestJson, stored = {}) {
    const elements = new Map();
    for (const id of [
        "#update-modal", "#check-updates", "#update-apply", "#update-dismiss", "#update-feedback",
        "#update-version", "#update-commits", "#update-warning",
    ]) {
        const listeners = {};
        elements.set(id, {
            disabled: false, hidden: false, textContent: "", children: [], open: false,
            addEventListener(name, callback) { listeners[name] = callback; },
            dispatch(name, event = {}) { listeners[name](event); },
            showModal() { this.open = true; },
            close() { this.open = false; },
            replaceChildren() { this.children = []; },
            append(child) { this.children.push(child); },
        });
    }
    let reloaded = false;
    globalThis.document = {
        querySelector: (id) => elements.get(id),
        createElement: () => ({ textContent: "" }),
    };
    globalThis.window = {
        localStorage: {
            getItem(key) { return stored[key] ?? null; },
            setItem(key, value) { stored[key] = value; },
        },
        setTimeout(callback, delay) {
            if (delay === 1000) return setImmediate(callback);
            return null;
        },
        clearTimeout(id) { if (id !== null) clearImmediate(id); },
        location: { reload() { reloaded = true; } },
    };
    t.after(() => { delete globalThis.document; delete globalThis.window; });
    const notices = [];
    initializeUpdateUI({ requestJson, notify: (...args) => notices.push(args) });
    return { elements, stored, notices, reloaded: () => reloaded };
}

const update = {
    update_available: true, can_auto_update: true, local_commit: "aaaa", remote_commit: "bbbb",
    behind_count: 2, commits: ["Correção", "<img src=x onerror=alert(1)>"], reason: "",
};

async function flush() {
    for (let i = 0; i < 8; i++) await new Promise((resolve) => setImmediate(resolve));
}

test("mostra commits como texto, dispensa versão e permite verificação manual", async (t) => {
    const calls = [];
    const ui = setup(t, async (url) => { calls.push(url); return update; });
    await flush();
    assert.equal(ui.elements.get("#update-modal").open, true);
    assert.equal(ui.elements.get("#update-commits").children[1].textContent, update.commits[1]);
    ui.elements.get("#update-dismiss").dispatch("click");
    assert.equal(ui.stored["cube-cortex-dismissed-update"], "bbbb");
    assert.equal(ui.elements.get("#update-modal").open, false);
    ui.elements.get("#check-updates").dispatch("click");
    await flush();
    assert.equal(calls[1], "/api/system/updates?force=1");
    assert.equal(ui.elements.get("#update-modal").open, true);
});

test("versão dispensada não reabre e alterações locais bloqueiam atualização", async (t) => {
    const ui = setup(t, async () => ({ ...update, can_auto_update: false, reason: "Há alterações locais." }),
        { "cube-cortex-dismissed-update": "bbbb" });
    await flush();
    assert.equal(ui.elements.get("#update-modal").open, false);
    ui.elements.get("#check-updates").dispatch("click");
    await flush();
    assert.equal(ui.elements.get("#update-apply").disabled, true);
    assert.match(ui.elements.get("#update-warning").textContent, /alterações locais.*git pull --ff-only/);
});

test("aguarda uma nova instância antes de recarregar", async (t) => {
    let polls = 0;
    const ui = setup(t, async (url, options) => {
        if (url === "/api/system/updates") return update;
        if (url.endsWith("/apply")) {
            assert.equal(options.headers["X-Cube-Update"], "1");
            return { instance_id: "old" };
        }
        polls += 1;
        return { instance_id: polls === 1 ? "old" : "new" };
    });
    await flush();
    ui.elements.get("#update-apply").dispatch("click");
    await flush();
    assert.equal(polls, 2);
    assert.equal(ui.reloaded(), true);
});

test("falha ao aplicar é apresentada e libera nova tentativa", async (t) => {
    const ui = setup(t, async (url) => {
        if (url.endsWith("/apply")) throw new Error("Falha na instalação.");
        return update;
    });
    await flush();
    ui.elements.get("#update-apply").dispatch("click");
    await flush();
    assert.equal(ui.elements.get("#update-feedback").textContent, "Falha na instalação.");
    assert.equal(ui.elements.get("#update-apply").disabled, false);
    assert.equal(ui.reloaded(), false);
});

test("falha de conexão automática é silenciosa e verificação manual a informa", async (t) => {
    const ui = setup(t, async () => ({ ...update, fetch_failed: true, reason: "Sem conexão." }));
    await flush();
    assert.equal(ui.elements.get("#update-modal").open, false);
    assert.deepEqual(ui.notices, []);
    ui.elements.get("#check-updates").dispatch("click");
    await flush();
    assert.deepEqual(ui.notices, [["Sem conexão.", "error"]]);
});
