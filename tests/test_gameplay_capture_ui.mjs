import assert from "node:assert/strict";
import test from "node:test";
import { initializeGameplayCapture } from "../app/static/js/gameplay_capture_ui.js";

function setup(t, requestJson) {
    const elements = new Map();
    for (const id of ["#capture-style", "#capture-select-areas", "#capture-disable-preset", "#capture-layout-status"]) {
        const listeners = {};
        elements.set(id, {
            value: "fullscreen", disabled: false, hidden: false, textContent: "",
            addEventListener(name, callback) { listeners[name] = callback; },
            dispatch(name) { return listeners[name](); },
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
    assert.equal(elements.get("#capture-style").value, "gameplay");
    assert.deepEqual(controller.captureOptions().frame_areas.cam_rect, preset.cam_rect);
    elements.get("#capture-style").value = "fullscreen";
    elements.get("#capture-style").dispatch("change");
    assert.equal(elements.get("#capture-select-areas").hidden, true);
    assert.equal(controller.captureOptions().frame_areas, null);
    await elements.get("#capture-disable-preset").dispatch("click");
    assert.equal(JSON.parse(calls[1][1].body).enabled, false);
    assert.equal(elements.get("#capture-disable-preset").hidden, true);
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
    assert.equal(controller.captureOptions().capture_style, "fullscreen");
});
