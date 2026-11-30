import assert from "node:assert/strict";
import test from "node:test";
import { KonvaAdapter } from "../app/static/js/editors/konva_adapter.js";

class Element {
    constructor() {
        this.listeners = new Map();
        this.hidden = false;
        this.disabled = false;
        this.classList = { toggle: () => false, remove: () => {} };
    }

    addEventListener(type, handler) {
        if (!this.listeners.has(type)) this.listeners.set(type, new Set());
        this.listeners.get(type).add(handler);
    }

    removeEventListener(type, handler) {
        this.listeners.get(type)?.delete(handler);
    }

    emit(type, event = {}) {
        for (const handler of this.listeners.get(type) || []) handler(event);
    }

    click() {
        if (!this.disabled) this.emit("click");
    }

    setAttribute() {}
    remove() {}
    append(...children) { this.children = children; }
    replaceChildren(...children) { this.children = children; }
}

function environment(headStatus = 200, frameStatus = 200) {
    const windowEvents = new Element();
    const documentEvents = new Element();
    const overlay = new Element();
    overlay.hidden = true;
    const nodes = {
        "[data-editor-workspace]": new Element(),
        "[data-editor-name]": new Element(),
        "[data-editor-title]": new Element(),
        "[data-editor-expand]": new Element(),
        "[data-editor-save]": new Element(),
        "[data-editor-close]": new Element(),
    };
    overlay.querySelector = (selector) => nodes[selector];
    let iframe;
    let status;
    const outgoing = [];
    const frameDocument = {};
    const document = Object.assign(documentEvents, {
        querySelector(selector) {
            if (selector === "#official-editor-modal") return overlay;
            if (selector === "#official-editor-modal [data-editor-save]") return nodes["[data-editor-save]"];
            return null;
        },
        createElement(tag) {
            const element = new Element();
            if (tag === "iframe") {
                iframe = element;
                element.contentWindow = {
                    location: { origin: "http://localhost", pathname: "/static/vendor/polotno/index.html" },
                    document: frameDocument,
                    postMessage: (message, origin) => outgoing.push({ message, origin }),
                };
            }
            if (tag === "p") status = element;
            return element;
        },
        head: { append: (script) => queueMicrotask(() => script.onerror()) },
    });
    const realFetch = globalThis.fetch;
    const uploads = [];
    globalThis.document = document;
    globalThis.window = windowEvents;
    globalThis.location = { origin: "http://localhost" };
    globalThis.fetch = async (url, options) => {
        if (url === "/static/vendor/polotno/index.html") {
            assert.equal(options.method, "HEAD");
            return new Response(null, { status: headStatus, headers: { "content-type": "text/html" } });
        }
        if (url.startsWith("data:")) return realFetch(url, options);
        if (url.startsWith("/api/editor/frames/")) {
            return Response.json(frameStatus === 200
                ? { status: "ok", data: { frames: [{ data_url: "data:image/png;base64,frame" }] } }
                : { status: "error", error: { message: "Falha ao extrair frame." } }, { status: frameStatus });
        }
        if (url.startsWith("/api/clips/")) {
            uploads.push({ url, options });
            return Response.json({ status: "ok", data: { media_url: "/media/thumbnail.png" } });
        }
        throw new Error(`Unexpected request: ${url}`);
    };
    return {
        nodes, overlay, outgoing, uploads,
        iframe: () => iframe,
        status: () => status,
        send(data, source = iframe.contentWindow, origin = "http://localhost") {
            windowEvents.emit("message", { data, source, origin });
        },
        restore() {
            globalThis.fetch = realFetch;
            delete globalThis.document;
            delete globalThis.window;
            delete globalThis.location;
        },
    };
}

async function waitFor(predicate) {
    for (let i = 0; i < 100; i += 1) {
        if (predicate()) return;
        await new Promise((resolve) => setTimeout(resolve, 5));
    }
    throw new Error("Timed out waiting for adapter.");
}

test("Polotno carrega o frame e salva apenas exportações do iframe autorizado", async () => {
    const env = environment();
    const adapter = new KonvaAdapter();
    let saved;
    try {
        await adapter.open({ clipId: 7, imageUrl: "data:image/png;base64,frame", onSaved: (data) => { saved = data; } });
        assert.equal(env.iframe().src, "/static/vendor/polotno/index.html");
        env.send({ type: "POLOTNO_READY" }, {}, "http://localhost");
        env.send({ type: "POLOTNO_READY" }, env.iframe().contentWindow, "http://outro");
        assert.equal(env.outgoing.length, 0);
        env.send({ type: "POLOTNO_READY" });
        env.send({ type: "POLOTNO_READY" });
        assert.deepEqual(env.outgoing, [{
            message: { type: "LOAD_CLIP_IMAGE", imageUrl: "data:image/png;base64,frame", width: 1280, height: 720 },
            origin: "http://localhost",
        }]);
        env.nodes["[data-editor-save]"].click();
        assert.deepEqual(env.outgoing[1], { message: { type: "REQUEST_EXPORT_PNG" }, origin: "http://localhost" });
        env.send({ type: "POLOTNO_EXPORT_RESULT", dataUrl: "data:image/png;base64,iVBORw0KGgo=" }, {});
        assert.equal(env.uploads.length, 0);
        env.send({ type: "POLOTNO_EXPORT_RESULT", dataUrl: "data:image/png;base64,iVBORw0KGgo=" });
        await waitFor(() => saved);
        assert.equal(env.uploads[0].url, "/api/clips/7/save-edited");
        assert.equal(env.uploads[0].options.method, "POST");
        assert.equal(env.uploads[0].options.body.get("thumbnail").type, "image/png");
        assert.equal(saved.media_url, "/media/thumbnail.png");
        assert.match(env.status().textContent, /salva/);
    } finally {
        adapter.fechar();
        env.restore();
    }
});

test("frame é extraído quando necessário e falhas não permitem salvar uma capa vazia", async () => {
    for (const frameStatus of [200, 500]) {
        const env = environment(200, frameStatus);
        const adapter = new KonvaAdapter();
        try {
            await adapter.open({ clipId: 7, mediaUrl: "/media/video.mp4" });
            env.send({ type: "POLOTNO_READY" });
            await waitFor(() => frameStatus === 200
                ? env.outgoing.length > 0
                : env.status().textContent.includes("Falha ao extrair"));
            if (frameStatus === 200) {
                assert.equal(env.outgoing[0].message.type, "LOAD_CLIP_IMAGE");
                assert.equal(env.nodes["[data-editor-save]"].disabled, false);
            } else {
                assert.equal(env.outgoing.length, 0);
                assert.equal(env.nodes["[data-editor-save]"].disabled, true);
            }
        } finally {
            adapter.fechar();
            env.restore();
        }
    }
});

test("modo em branco não importa imagem e rejeita exportação inválida", async () => {
    const env = environment();
    const adapter = new KonvaAdapter();
    try {
        await adapter.open({ clipId: 8, blank: true, imageUrl: "data:image/png;base64,frame" });
        env.send({ type: "POLOTNO_READY" });
        assert.equal(env.outgoing.length, 0);
        env.nodes["[data-editor-save]"].click();
        env.send({ type: "POLOTNO_EXPORT_RESULT", dataUrl: "data:image/jpeg;base64,AA==" });
        await waitFor(() => env.status().textContent.includes("inválida"));
        assert.equal(env.uploads.length, 0);
        assert.equal(env.nodes["[data-editor-save]"].disabled, false);
        adapter.fechar();
        env.send({ type: "POLOTNO_READY" });
        assert.equal(env.outgoing.length, 1);
        assert.equal(env.overlay.hidden, true);
    } finally {
        adapter.fechar();
        env.restore();
    }
});

test("fallback é usado somente quando o build está ausente", async () => {
    for (const [status, expected] of [[404, /Konva.js local/], [500, /Polotno \(500\)/]]) {
        const env = environment(status);
        try {
            await assert.rejects(new KonvaAdapter().open({ clipId: 9, blank: true }), expected);
            assert.equal(env.iframe(), undefined);
        } finally {
            env.restore();
        }
    }
});
