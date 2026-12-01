import assert from "node:assert/strict";
import test from "node:test";
import { PlayerAdapter } from "../app/static/js/player_adapter.js";

test("embed Twitch usa um parent e oferece acesso direto ao domínio local em IP", (t) => {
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
        for (const vod of [false, true]) {
            window.location.hostname = hostname;
            const container = { children: [], append(child) { this.children.push(child); } };
            PlayerAdapter.mount({
                platform: "twitch",
                content_type: vod ? "vod" : "live",
                is_live: !vod,
                stream_or_video_url: "https://www.twitch.tv/canal",
                channel_handle: "canal",
                media_id: "12345",
            }, container);
            const url = new URL(appendIframe.mock.calls.at(-1).arguments[0]);
            assert.equal(url.origin, "https://player.twitch.tv");
            assert.deepEqual(url.searchParams.getAll("parent"), expectedParents, hostname);
            assert.equal(url.searchParams.get(vod ? "video" : "channel"), vod ? "12345" : "canal");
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
    }
});
