import assert from "node:assert/strict";
import test from "node:test";
import { PlayerAdapter } from "../app/static/js/player_adapter.js";

test("VOD Twitch mantém um parent e oferece acesso ao domínio local em IP", (t) => {
    t.mock.method(PlayerAdapter, "clear", () => {});
    const appendIframe = t.mock.method(PlayerAdapter, "appendIframe", () => {});
    globalThis.window = {
        location: { hostname: "", href: "https://localhost:5000/" },
    };
    globalThis.document = {
        createElement: (tagName) => ({
            tagName,
            children: [],
            append(...children) { this.children.push(...children); },
        }),
    };
    t.after(() => delete globalThis.window);
    t.after(() => delete globalThis.document);

    for (const [hostname, expectedParents, warned] of [
        ["192.168.1.10", ["cubecortex.local"], true],
        ["127.0.0.1", ["cubecortex.local"], true],
        ["[::1]", ["cubecortex.local"], true],
        ["localhost", ["localhost"], false],
        ["cubecortex.local", ["cubecortex.local"], false],
        ["studio.example.com", ["studio.example.com"], false],
    ]) {
        window.location.hostname = hostname;
        const container = { children: [], append(child) { this.children.push(child); } };
        PlayerAdapter.mount({
            platform: "twitch",
            content_type: "vod",
            is_live: false,
            stream_or_video_url: "https://www.twitch.tv/canal",
            channel_handle: "canal",
            media_id: "12345",
        }, container);
        const url = new URL(appendIframe.mock.calls.at(-1).arguments[0]);
        assert.equal(url.origin, "https://player.twitch.tv");
        assert.deepEqual(url.searchParams.getAll("parent"), expectedParents, hostname);
        assert.equal(url.searchParams.get("video"), "12345");
        assert.equal(url.searchParams.get("autoplay"), "true");
        assert.equal(url.searchParams.get("muted"), "true");
        assert.equal(container.children.length, warned ? 1 : 0, hostname);
        if (warned) {
            const card = container.children[0];
            const content = card.children[0];
            const link = content.children.find((child) => child.tagName === "a");
            assert.equal(card.className, "player-preview-card twitch-ip-notice");
            assert.match(content.children[0].textContent, /IP/);
            assert.equal(link.href, "https://cubecortex.local:5000");
            assert.match(link.textContent, /abrir/i);
        }
    }
});

test("live Twitch usa HLS local e libera o player ao trocar de canal", async (t) => {
    const calls = [];
    class FakeHls {
        static Events = { ERROR: "error" };
        static isSupported() { return true; }
        on() {}
        loadSource(url) { calls.push(["source", url]); }
        attachMedia(video) { calls.push(["attach", video.tagName]); }
        destroy() { calls.push(["destroy"]); }
    }
    globalThis.window = { Hls: FakeHls };
    globalThis.document = {
        querySelector: () => ({}),
        createElement: (tagName) => ({
            tagName, setAttribute() {}, addEventListener() {},
        }),
    };
    t.after(() => delete globalThis.window);
    t.after(() => delete globalThis.document);
    t.mock.method(PlayerAdapter, "showPlayer", () => {});
    const fetchMock = t.mock.method(globalThis, "fetch", async () => ({
        ok: true, json: async () => ({ status: "ok", data: { playback_url: "/api/studio/twitch-hls/resource/test" } }),
    }));
    const container = {
        children: [],
        append(child) { this.children.push(child); },
        replaceChildren() { this.children = []; },
    };
    PlayerAdapter.mount({ platform: "twitch", is_live: true, channel_handle: "canal" }, container);
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(fetchMock.mock.calls[0].arguments[0], "/api/studio/twitch-hls?channel=canal");
    assert.equal(container.children[0].tagName, "video");
    assert.equal(container.children[0].controls, true);
    assert.equal(container.children[0].muted, true);
    assert.deepEqual(calls, [["source", "/api/studio/twitch-hls/resource/test"], ["attach", "video"]]);
    PlayerAdapter.clear(container);
    assert.deepEqual(calls.at(-1), ["destroy"]);
    assert.equal(container.children.length, 0);
});

test("live Twitch offline mostra uma alternativa em vez de um iframe", async (t) => {
    globalThis.window = {};
    globalThis.document = {
        querySelector: () => ({}),
        createElement: () => ({ setAttribute() {}, addEventListener() {} }),
    };
    t.after(() => delete globalThis.window);
    t.after(() => delete globalThis.document);
    t.mock.method(PlayerAdapter, "showPlayer", () => {});
    const preview = t.mock.method(PlayerAdapter, "appendPreview", () => {});
    t.mock.method(globalThis, "fetch", async () => ({
        ok: false, json: async () => ({ status: "error", error: { message: "Canal offline." } }),
    }));
    const container = { append() {}, replaceChildren() {} };
    PlayerAdapter.mount({ platform: "twitch", is_live: true, channel_handle: "canal" }, container);
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(preview.mock.callCount(), 1);
    assert.equal(preview.mock.calls[0].arguments[3], "Canal offline.");
});

test("resposta atrasada não reabre player Twitch após removê-lo", async (t) => {
    globalThis.window = {};
    globalThis.document = {
        querySelector: () => ({}),
        createElement: () => ({ setAttribute() {}, addEventListener() {} }),
    };
    t.after(() => delete globalThis.window);
    t.after(() => delete globalThis.document);
    t.mock.method(PlayerAdapter, "showPlayer", () => {});
    const preview = t.mock.method(PlayerAdapter, "appendPreview", () => {});
    let finish;
    const fetchMock = t.mock.method(globalThis, "fetch", () => new Promise((resolve) => { finish = resolve; }));
    const container = { children: [], append(child) { this.children.push(child); }, replaceChildren() { this.children = []; } };
    PlayerAdapter.mount({ platform: "twitch", is_live: true, channel_handle: "canal" }, container);
    PlayerAdapter.clear(container);
    assert.equal(fetchMock.mock.calls[0].arguments[1].signal.aborted, true);
    finish({ ok: true, json: async () => ({ status: "ok", data: { playback_url: "/hls" } }) });
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(container.children.length, 0);
    assert.equal(preview.mock.callCount(), 0);
});
