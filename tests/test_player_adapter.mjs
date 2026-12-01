import assert from "node:assert/strict";
import test from "node:test";
import { PlayerAdapter } from "../app/static/js/player_adapter.js";

test("embed Twitch usa domínios permitidos e avisa quando acessado por IP", (t) => {
    t.mock.method(PlayerAdapter, "clear", () => {});
    const appendIframe = t.mock.method(PlayerAdapter, "appendIframe", () => {});
    const events = [];
    globalThis.window = {
        location: { hostname: "", href: "https://localhost:5000/" },
        dispatchEvent: (event) => events.push(event.type),
    };
    t.after(() => delete globalThis.window);

    for (const [hostname, expectedParents, warned] of [
        ["192.168.1.10", ["cubecortex.local", "localhost"], true],
        ["127.0.0.1", ["cubecortex.local", "localhost"], true],
        ["[::1]", ["cubecortex.local", "localhost"], true],
        ["localhost", ["cubecortex.local", "localhost"], false],
        ["cubecortex.local", ["cubecortex.local", "localhost"], false],
        ["studio.example.com", ["cubecortex.local", "localhost", "studio.example.com"], false],
    ]) {
        for (const vod of [false, true]) {
            window.location.hostname = hostname;
            events.length = 0;
            PlayerAdapter.mount({
                platform: "twitch",
                content_type: vod ? "vod" : "live",
                is_live: !vod,
                stream_or_video_url: "https://www.twitch.tv/canal",
                channel_handle: "canal",
                media_id: "12345",
            }, {});
            const url = new URL(appendIframe.mock.calls.at(-1).arguments[0]);
            assert.equal(url.origin, "https://player.twitch.tv");
            assert.deepEqual(url.searchParams.getAll("parent"), expectedParents, hostname);
            assert.equal(url.searchParams.get(vod ? "video" : "channel"), vod ? "12345" : "canal");
            assert.equal(url.searchParams.get("autoplay"), "true");
            assert.equal(url.searchParams.get("muted"), "true");
            assert.deepEqual(events, warned ? ["cube:twitch-ip-parent"] : [], hostname);
        }
    }
});
