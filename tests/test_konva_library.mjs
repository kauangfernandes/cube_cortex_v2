import assert from "node:assert/strict";
import test from "node:test";
import { KonvaAdapter, createStudioShape, createStudioTemplate } from "../app/static/js/editors/konva_adapter.js";

class Node {
    constructor(attrs) {
        this.attrs = attrs;
        this.children = [];
    }

    add(child) { this.children.push(child); }
}

const Konva = Object.fromEntries(
    ["Rect", "Text", "Star", "Ring", "RegularPolygon", "Label", "Tag"]
        .map((type) => [type, class extends Node { static type = type; }]),
);

test("cada template inclui moldura, selo e textos editáveis sobre um fundo", () => {
    const titles = {
        heist: "CAYO PERICO",
        compare: "ANTES X DEPOIS",
        breaking: "ALERTA!",
        rank: "VITÓRIA!",
        "shorts-split": "MOMENTO INSANO",
    };
    for (const [type, title] of Object.entries(titles)) {
        const { nodes, background } = createStudioTemplate(Konva, type, 640, 360);
        assert.equal(background.fillPriority, "linear-gradient");
        assert.ok(nodes.some((node) => node.constructor.type === "Rect" && node.attrs.stroke));
        assert.ok(nodes.some((node) => node.attrs.name.includes("badge")));
        assert.ok(nodes.some((node) => node.attrs.text === title));
        assert.ok(nodes.every((node) => node.attrs.draggable && node.attrs.name.includes("editable")));
        const texts = nodes.filter((node) => node.constructor.type === "Text");
        assert.ok(texts.every((node) => node.attrs.stroke && node.attrs.shadowBlur && node.attrs.fillAfterStrokeEnabled));
    }
    assert.throws(() => createStudioTemplate(Konva, "inexistente", 640, 360));
});

test("formas preservam geometrias e texto editável no balão e etiqueta", () => {
    const ring = createStudioShape(Konva, "ring", 640, 360);
    assert.equal(ring.constructor.type, "Ring");
    assert.ok(ring.attrs.outerRadius > ring.attrs.innerRadius);
    assert.equal(createStudioShape(Konva, "hexagon", 640, 360).attrs.sides, 6);
    assert.equal(createStudioShape(Konva, "triangle", 640, 360).attrs.sides, 3);
    for (const type of ["neon-cyan", "neon-purple"]) {
        const node = createStudioShape(Konva, type, 640, 360);
        assert.equal(node.constructor.type, "Rect");
        assert.ok(node.attrs.cornerRadius > 0 && node.attrs.shadowBlur > 0);
    }
    for (const type of ["speech", "label"]) {
        const node = createStudioShape(Konva, type, 640, 360);
        assert.equal(node.constructor.type, "Label");
        assert.equal(node.children[0].attrs.pointerDirection, type === "speech" ? "down" : "none");
        assert.equal(node.children[1].constructor.type, "Text");
        assert.equal(node.children[1].attrs.name, "viral-text");
    }
    assert.throws(() => createStudioShape(Konva, "inexistente", 640, 360));
});

test("editor inicializa Konva diretamente sem consultar outro build", async () => {
    const originalFetch = globalThis.fetch;
    let requests = 0;
    globalThis.fetch = () => { requests += 1; throw new Error("Requisição inesperada."); };
    globalThis.document = {
        createElement: () => ({ remove() {} }),
        head: { append: (script) => queueMicrotask(() => script.onerror()) },
    };
    try {
        await assert.rejects(new KonvaAdapter().open({ clipId: 7, blank: true }), /Konva.js local/);
        assert.equal(requests, 0);
    } finally {
        globalThis.fetch = originalFetch;
        delete globalThis.document;
    }
});
