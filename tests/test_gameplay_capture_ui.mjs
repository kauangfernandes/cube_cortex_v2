import assert from "node:assert/strict";
import test from "node:test";
import { initializeGameplayCapture } from "../app/static/js/gameplay_capture_ui.js";

function setup(t, requestJson) {
    const elements = new Map();
    for (const id of ["#capture-style", "#capture-select-areas", "#capture-disable-preset", "#capture-layout-status",
        "#capture-monitor-controls", "#capture-monitor-edit", "#capture-monitor-toggle"]) {
        const listeners = {};
        elements.set(id, {
            value: "fullscreen", disabled: false, hidden: false, textContent: "",
            attributes: {},
            setAttribute(name, value) { this.attributes[name] = value; },
            addEventListener(name, callback) { listeners[name] = callback; },
            dispatch(name) { return listeners[name](); },
            click() { return listeners.click(); },
            focus() {},
        });
    }
    globalThis.document = { querySelector: (id) => elements.get(id) };
    t.after(() => delete globalThis.document);
    const notices = [];
    return { elements, notices, controller: initializeGameplayCapture({
        requestJson, notify: (...args) => notices.push(args),
    }) };
}

const preset = {
    enabled: true, cam_rect: { x: 0.1, y: 0.1, w: 0.3, h: 0.3 },
    gameplay_rect: { x: 0, y: 0, w: 1, h: 1 }, split_ratio: 0.35,
};

test("preset ativa o estilo e pode ser desativado para o canal", async (t) => {
    const calls = [];
    const { elements, controller } = setup(t, async (url, options) => {
        calls.push([url, options]);
        return { layout: options ? JSON.parse(options.body) : preset };
    });
    await controller.activate(7, { is_live: true, stream_or_video_url: "live" });
    assert.equal(elements.get("#capture-monitor-controls").hidden, false);
    assert.equal(elements.get("#capture-monitor-toggle").attributes["aria-pressed"], "true");
    assert.equal(elements.get("#capture-style").value, "gameplay");
    assert.deepEqual(controller.captureOptions().frame_areas.cam_rect, preset.cam_rect);
    elements.get("#capture-style").value = "fullscreen";
    elements.get("#capture-style").dispatch("change");
    assert.equal(elements.get("#capture-select-areas").hidden, true);
    assert.equal(controller.captureOptions().frame_areas, null);
    await elements.get("#capture-disable-preset").dispatch("click");
    assert.equal(JSON.parse(calls[1][1].body).enabled, false);
    assert.equal(elements.get("#capture-disable-preset").hidden, true);
    await elements.get("#capture-monitor-toggle").dispatch("click");
    assert.equal(JSON.parse(calls[2][1].body).enabled, true);
    assert.equal(elements.get("#capture-style").value, "gameplay");
});

test("mudança de canal ignora respostas atrasadas e impede captura durante carregamento", async (t) => {
    const pending = new Map();
    const { elements, controller } = setup(t, (url) => new Promise((resolve) => pending.set(url, resolve)));
    const first = controller.activate(1, { is_live: true, stream_or_video_url: "one" });
    const second = controller.activate(2, { content_type: "vod", stream_or_video_url: "two" });
    assert.throws(() => controller.captureOptions(), /Aguarde/);
    pending.get("/api/studio/channels/2/gameplay-layout")({ layout: null });
    await second;
    pending.get("/api/studio/channels/1/gameplay-layout")({ layout: preset });
    await first;
    assert.equal(elements.get("#capture-style").value, "fullscreen");
    assert.equal(elements.get("#capture-monitor-controls").hidden, true);
    assert.equal(controller.captureOptions().capture_style, "fullscreen");
});

test("edição no monitor salva coordenadas normalizadas e remove o overlay", async (t) => {
    const calls = [];
    const { elements, controller } = setup(t, async (_url, options) => {
        if (!options) return { layout: null };
        calls.push(JSON.parse(options.body));
        return { layout: calls.at(-1) };
    });
    const node = (dataset = {}) => {
        const listeners = {};
        return {
            dataset, style: {}, disabled: false,
            addEventListener(name, callback) { listeners[name] = callback; },
            removeEventListener(name) { delete listeners[name]; },
            dispatch(name, event = {}) { return listeners[name]?.(event); },
            setPointerCapture() {}, focus() {},
        };
    };
    const image = node();
    image.naturalWidth = 1600;
    image.naturalHeight = 900;
    const frame = node();
    frame.querySelector = () => image;
    frame.getBoundingClientRect = () => ({ width: 800, height: 450 });
    const canvas = node();
    canvas.getBoundingClientRect = () => ({ width: 800, height: 450 });
    const game = node({ area: "gameplay_rect" });
    const camera = node({ area: "cam_rect" });
    const save = node();
    const use = node();
    const close = node();
    const message = node();
    const overlay = node();
    const selectors = {
        ".capture-frame": frame, ".capture-monitor-canvas": canvas,
        ".editor-status": message, "[data-save]": save, "[data-use]": use, "[data-close]": close,
    };
    overlay.querySelector = (selector) => selectors[selector];
    overlay.querySelectorAll = (selector) => selector === "[data-area]" ? [game, camera] : [];
    overlay.remove = () => { overlay.removed = true; };
    const player = { append(value) { this.overlay = value; } };
    elements.set("#player-frame", player);
    globalThis.document.createElement = () => overlay;
    globalThis.document.addEventListener = () => {};
    globalThis.document.removeEventListener = () => {};
    globalThis.window = { addEventListener() {}, removeEventListener() {} };
    globalThis.ResizeObserver = class { observe() {} disconnect() {} };
    t.after(() => { delete globalThis.window; delete globalThis.ResizeObserver; });

    await controller.activate(7, { is_live: true, stream_or_video_url: "live" });
    elements.get("#capture-monitor-edit").dispatch("click");
    assert.equal(player.overlay, overlay);
    image.dispatch("load");
    camera.dispatch("pointerdown", {
        button: 0, pointerId: 1, clientX: 0, clientY: 0, preventDefault() {},
        target: { hasAttribute: () => false },
    });
    camera.dispatch("pointermove", { clientX: 80, clientY: -45 });
    camera.dispatch("pointerup");
    await save.dispatch("click");
    assert.ok(Math.abs(calls[0].cam_rect.x - 0.12) < 1e-9);
    assert.ok(Math.abs(calls[0].cam_rect.y - 0.58) < 1e-9);
    assert.equal(calls[0].enabled, true);
    assert.equal(overlay.removed, true);
    assert.equal(controller.captureOptions().capture_style, "gameplay");
});
