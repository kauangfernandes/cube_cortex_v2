import assert from "node:assert/strict";
import test from "node:test";
import { defaultClipPreferences, filterLibraryClips, matchesClipFilters, readClipPreferences, saveClipPreferences } from "../app/static/js/clips_preferences.js";

test("preferências persistem e valores inválidos não são restaurados", (t) => {
    globalThis.document = { cookie: "" };
    t.after(() => delete globalThis.document);
    const prefs = { ...defaultClipPreferences(), mode: "slide-grid", rows: 4, score: "8", channel: "3" };
    saveClipPreferences(prefs);
    assert.match(document.cookie, /Max-Age=2592000/);
    assert.deepEqual(readClipPreferences(document.cookie), prefs);
    const invalid = encodeURIComponent(JSON.stringify({ mode: "other", rows: 8, channel: "x", platform: "bad" }));
    assert.deepEqual(readClipPreferences(`cube_cortex_clips_prefs=${invalid}`), defaultClipPreferences());
});

test("filtros combinam nota, streamer e datas locais inclusivas", () => {
    const prefs = { ...defaultClipPreferences(), score: "8", streamer: "ANA", date: "week" };
    const now = new Date(2026, 11, 1, 14);
    const clip = { viral_score: 8, channel_name: "Ana", created_at: "2026-11-25 12:00:00" };
    assert.equal(matchesClipFilters(clip, prefs, now), true);
    assert.equal(matchesClipFilters({ ...clip, created_at: "2026-11-24 12:00:00" }, prefs, now), false);
    assert.equal(matchesClipFilters({ ...clip, viral_score: 7.9 }, prefs, now), false);
    assert.equal(matchesClipFilters({ ...clip, channel_name: "Outro" }, prefs, now), false);
    assert.equal(matchesClipFilters(clip, { ...prefs, date: "specific", specificDate: "2026-11-25" }, now), true);
    assert.equal(matchesClipFilters(clip, { ...prefs, date: "today" }, now), false);
});

test("Editor inclui originais e editados; Clips mantém apenas capturados com filtros compartilhados", () => {
    const clips = [
        { id: 1, status: "captured", channel_id: 1, viral_score: 9 },
        { id: 2, status: "edited", channel_id: 1, viral_score: 8 },
        { id: 3, status: "published", channel_id: 2, viral_score: 9 },
        { id: 4, status: "captured", channel_id: 1, viral_score: 5 },
    ];
    const prefs = { ...defaultClipPreferences(), score: "8" };
    assert.deepEqual(filterLibraryClips(clips, "captured", "1", prefs).map((clip) => clip.id), [1]);
    assert.deepEqual(filterLibraryClips(clips, "edited", "1", prefs).map((clip) => clip.id), [1, 2]);
    assert.deepEqual(filterLibraryClips(clips, "edited", "", prefs).map((clip) => clip.id), [1, 2, 3]);
});
