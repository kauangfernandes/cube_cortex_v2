import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { defaultClipPreferences, filterLibraryClips, matchesClipFilters, readClipPreferences, saveClipPreferences } from "../app/static/js/clips_preferences.js";

test("preferências persistem e valores inválidos não são restaurados", (t) => {
    globalThis.document = { cookie: "" };
    t.after(() => delete globalThis.document);
    const prefs = { ...defaultClipPreferences(), mode: "slide-grid", rows: 4, score: "lte_5", channel: "3" };
    saveClipPreferences(prefs);
    assert.match(document.cookie, /Max-Age=2592000/);
    assert.deepEqual(readClipPreferences(document.cookie), prefs);
    const invalid = encodeURIComponent(JSON.stringify({ mode: "other", rows: 8, channel: "x", platform: "bad" }));
    assert.deepEqual(readClipPreferences(`cube_cortex_clips_prefs=${invalid}`), defaultClipPreferences());
});

test("filtros combinam nota, streamer e datas locais inclusivas", () => {
    const prefs = { ...defaultClipPreferences(), score: "gte_8", streamer: "ANA", date: "week" };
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
    const prefs = { ...defaultClipPreferences(), score: "gte_8" };
    assert.deepEqual(filterLibraryClips(clips, "captured", "1", prefs).map((clip) => clip.id), [1]);
    assert.deepEqual(filterLibraryClips(clips, "edited", "1", prefs).map((clip) => clip.id), [1, 2]);
    assert.deepEqual(filterLibraryClips(clips, "edited", "", prefs).map((clip) => clip.id), [1, 2, 3]);
});

test("Clips e Editor expõem as mesmas opções de pontuação", () => {
    const html = readFileSync(new URL("../app/templates/index.html", import.meta.url), "utf8");
    const expected = ["all", "gte_9", "gte_8", "gte_7", "gte_6", "gte_5", "lte_6", "lte_5", "lte_4"];
    for (const selector of ['id="clips-score"', 'data-clip-preference="score"']) {
        const select = html.match(new RegExp(`<label>Pontuação <select ${selector}>(.*?)</select></label>`));
        assert.ok(select);
        assert.deepEqual([...select[1].matchAll(/<option value="([^"]+)">/g)].map((item) => item[1]), expected);
    }
});

test("cookies antigos de pontuação são migrados e todas as opções persistem", (t) => {
    globalThis.document = { cookie: "" };
    t.after(() => delete globalThis.document);
    for (const old of ["6", "7", "8", "9"]) {
        const cookie = `cube_cortex_clips_prefs=${encodeURIComponent(JSON.stringify({ score: old }))}`;
        assert.equal(readClipPreferences(cookie).score, `gte_${old}`);
    }
    for (const score of ["all", "gte_9", "gte_8", "gte_7", "gte_6", "gte_5", "lte_6", "lte_5", "lte_4"]) {
        saveClipPreferences({ ...defaultClipPreferences(), score });
        assert.equal(readClipPreferences(document.cookie).score, score);
    }
    const empty = `cube_cortex_clips_prefs=${encodeURIComponent(JSON.stringify({ score: "" }))}`;
    assert.equal(readClipPreferences(empty).score, "all");
});

test("limites inclusivos de nota excluem pendentes e preservam zero analisado", () => {
    const clip = (score, extra = {}) => ({ viral_score: score, ...extra });
    for (const threshold of [5, 6, 7, 8, 9]) {
        const prefs = { ...defaultClipPreferences(), score: `gte_${threshold}` };
        assert.equal(matchesClipFilters(clip(threshold), prefs), true);
        assert.equal(matchesClipFilters(clip(threshold - 0.1), prefs), false);
    }
    for (const threshold of [4, 5, 6]) {
        const prefs = { ...defaultClipPreferences(), score: `lte_${threshold}` };
        assert.equal(matchesClipFilters(clip(threshold), prefs), true);
        assert.equal(matchesClipFilters(clip(threshold + 0.1), prefs), false);
        assert.equal(matchesClipFilters(clip(0), prefs), false);
        assert.equal(matchesClipFilters(clip(0, { score_breakdown: { audio_score: 0 } }), prefs), true);
        assert.equal(matchesClipFilters(clip(0, { ai_summary: "Analisado" }), prefs), true);
        for (const invalid of [null, "", " ", -1, 11, NaN, true]) {
            assert.equal(matchesClipFilters(clip(invalid), prefs), false);
        }
    }
    assert.equal(matchesClipFilters(clip(0), defaultClipPreferences()), true);
});

test("filtro máximo é aplicado de forma consistente em Clips e Editor", () => {
    const clips = [
        { id: 1, status: "captured", viral_score: 0 },
        { id: 2, status: "captured", viral_score: 0, score_breakdown: { audio_score: 0 } },
        { id: 3, status: "captured", viral_score: 5 },
        { id: 4, status: "edited", viral_score: 4 },
        { id: 5, status: "published", viral_score: 6 },
    ];
    const prefs = { ...defaultClipPreferences(), score: "lte_5" };
    assert.deepEqual(filterLibraryClips(clips, "captured", "", prefs).map((clip) => clip.id), [2, 3]);
    assert.deepEqual(filterLibraryClips(clips, "edited", "", prefs).map((clip) => clip.id), [2, 3, 4]);
});
