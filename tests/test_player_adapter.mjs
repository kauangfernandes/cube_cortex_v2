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
            tagName, children: [], append(child) { this.children.push(child); }, setAttribute() {}, addEventListener() {},
        }),
    };
    t.after(() => delete globalThis.window);
    t.after(() => delete globalThis.document);
    t.mock.method(PlayerAdapter, "showPlayer", () => {});
    t.mock.method(PlayerAdapter, "createTwitchControls", () => {});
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
    const video = container.children[0].children[0];
    assert.equal(video.tagName, "video");
    assert.notEqual(video.controls, true);
    assert.equal(video.muted, true);
    assert.deepEqual(calls, [["source", "/api/studio/twitch-hls/resource/test"], ["attach", "video"]]);
    PlayerAdapter.clear(container);
    assert.deepEqual(calls.at(-1), ["destroy"]);
    assert.equal(container.children.length, 0);
});

test("live Twitch offline mostra uma alternativa em vez de um iframe", async (t) => {
    globalThis.window = {};
    globalThis.document = {
        querySelector: () => ({}),
        createElement: () => ({ append() {}, setAttribute() {}, addEventListener() {} }),
    };
    t.after(() => delete globalThis.window);
    t.after(() => delete globalThis.document);
    t.mock.method(PlayerAdapter, "showPlayer", () => {});
    t.mock.method(PlayerAdapter, "createTwitchControls", () => {});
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
        createElement: () => ({ append() {}, setAttribute() {}, addEventListener() {} }),
    };
    t.after(() => delete globalThis.window);
    t.after(() => delete globalThis.document);
    t.mock.method(PlayerAdapter, "showPlayer", () => {});
    t.mock.method(PlayerAdapter, "createTwitchControls", () => {});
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

test("controles Twitch operam o vídeo e limpam seus listeners", async (t) => {
    class Element extends EventTarget {
        constructor() {
            super();
            this.children = [];
            this.attributes = {};
            const classes = new Set();
            this.classList = {
                add: (name) => classes.add(name),
                remove: (name) => classes.delete(name),
                contains: (name) => classes.has(name),
            };
        }
        append(...children) { this.children.push(...children); }
        setAttribute(name, value) { this.attributes[name] = value; }
        replaceChildren() { this.children = []; }
    }
    const doc = new EventTarget();
    doc.createElement = () => new Element();
    doc.querySelector = () => ({});
    globalThis.document = doc;
    t.after(() => delete globalThis.document);
    const video = new Element();
    Object.assign(video, {
        paused: true, muted: true, volume: 1, currentTime: 0,
        seekable: { length: 1, start: () => 10, end: () => 100 },
        play() { this.paused = false; this.dispatchEvent(new Event("play")); return Promise.resolve(); },
        pause() { this.paused = true; this.dispatchEvent(new Event("pause")); },
    });
    const wrapper = new Element();
    const player = { controller: new AbortController(), hls: { liveSyncPosition: 95, destroy() {} } };
    const container = new Element();
    PlayerAdapter.hlsPlayers.set(container, player);
    PlayerAdapter.createTwitchControls(wrapper, video, player);
    const [controls, status] = wrapper.children;
    const [left, fullscreen] = controls.children;
    const [play, mute, volume, live] = left.children;

    play.dispatchEvent(new Event("click"));
    assert.equal(video.paused, false);
    assert.equal(play.attributes["aria-label"], "Pausar");
    play.dispatchEvent(new Event("click"));
    assert.equal(video.paused, true);
    mute.dispatchEvent(new Event("click"));
    assert.equal(video.muted, false);
    volume.value = "0.35";
    volume.dispatchEvent(new Event("input"));
    assert.equal(video.volume, 0.35);
    assert.equal(video.muted, false);
    live.dispatchEvent(new Event("click"));
    assert.equal(video.currentTime, 95);
    assert.equal(video.paused, false);
    video.seekable = { length: 0 };
    live.dispatchEvent(new Event("click"));
    assert.equal(status.hidden, false);
    assert.match(status.textContent, /não está pronta/);
    wrapper.requestFullscreen = () => {
        doc.fullscreenElement = wrapper;
        doc.dispatchEvent(new Event("fullscreenchange"));
        return Promise.resolve();
    };
    fullscreen.dispatchEvent(new Event("click"));
    assert.equal(fullscreen.attributes["aria-label"], "Sair da tela cheia");
    wrapper.dispatchEvent(new Event("pointerenter"));
    assert.equal(wrapper.classList.contains("is-controls-visible"), true);
    await new Promise((resolve) => setTimeout(resolve, 2100));
    assert.equal(wrapper.classList.contains("is-controls-visible"), false);
    PlayerAdapter.clear(container);
    assert.equal(player.controller.signal.aborted, true);
    play.dispatchEvent(new Event("click"));
    assert.equal(video.paused, false);
});
