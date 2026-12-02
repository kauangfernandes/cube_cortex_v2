import assert from "node:assert/strict";
import test from "node:test";
import { renderTopClips, selectTopClips } from "../app/static/js/top_clips.js";

test("ordena as melhores notas e completa com clipes recentes sem nota", () => {
    const clips = [
        { id: 1, viral_score: 0, created_at: "2026-01-05" },
        { id: 2, viral_score: 8.4, created_at: "2026-01-01" },
        { id: 3, viral_score: 9.4, created_at: "2026-01-01" },
        { id: 4, viral_score: null, created_at: "2026-01-06" },
        { id: 5, viral_score: 8.4, created_at: "2026-01-02" },
        { id: 6, viral_score: 11, created_at: "2026-01-07" },
    ];
    assert.deepEqual(selectTopClips(clips).map((clip) => clip.id), [3, 5, 2, 6, 4]);
    assert.deepEqual(clips.map((clip) => clip.id), [1, 2, 3, 4, 5, 6]);
    assert.deepEqual(selectTopClips([
        { id: 7, viral_score: 0, ai_summary: "Analisado", created_at: "2026-01-01" },
        { id: 8, viral_score: 0, created_at: "2026-01-02" },
    ]).map((clip) => clip.id), [7, 8]);
});

test("ranking mostra pódio e faces por faixa e abre cada clipe", (t) => {
    class Element extends EventTarget {
        constructor(tag) {
            super();
            this.tagName = tag;
            this.children = [];
            this.dataset = {};
            this.attributes = {};
        }
        append(...children) { this.children.push(...children); }
        replaceChildren(...children) { this.children = children; }
        setAttribute(name, value) { this.attributes[name] = value; }
    }
    globalThis.document = { createElement: (tag) => new Element(tag) };
    t.after(() => delete globalThis.document);
    const container = new Element("div");
    const count = new Element("span");
    const clips = [9.4, 8, 6, 5.9, null, 0].map((score, i) => ({
        id: i + 1, title: `Clipe ${i + 1}`, viral_score: score, duration_seconds: 10,
    }));
    let opened = null;
    renderTopClips(container, count, clips, (clip) => { opened = clip; }, String);
    assert.equal(count.textContent, "Top 5");
    assert.equal(container.children.length, 5);
    assert.match(container.children[0].className, /top-clip-podium/);
    assert.match(container.children[0].children[0].children[0].className, /fa-trophy/);
    assert.deepEqual(container.children.map((button) => button.children[3].children[0].className.match(/fa-face-(grin-stars|smile-beam|meh)/)[1]),
        ["grin-stars", "grin-stars", "smile-beam", "meh", "meh"]);
    assert.deepEqual(container.children.map((button) => button.children[0].children.at(-1).textContent),
        ["#1", "#2", "#3", "#4", "#5"]);
    for (const [index, button] of container.children.entries()) {
        button.dispatchEvent(new Event("click"));
        assert.equal(opened, [clips[0], clips[1], clips[2], clips[3], clips[5]][index]);
    }
});

test("renderiza pontuação, fallback, clique e atualizações dos clipes", (t) => {
    class Element extends EventTarget {
        constructor(tag) {
            super();
            this.tagName = tag;
            this.children = [];
            this.dataset = {};
            this.attributes = {};
        }
        append(...children) { this.children.push(...children); }
        replaceChildren(...children) { this.children = children; }
        setAttribute(name, value) { this.attributes[name] = value; }
    }
    globalThis.document = { createElement: (tag) => new Element(tag) };
    t.after(() => delete globalThis.document);
    const container = new Element("div");
    const count = new Element("span");
    const clips = [
        { id: 1, title: "Clipe novo", viral_score: 0, duration_seconds: 30, file_url: "/video" },
        { id: 2, title: "Melhor clipe", viral_score: 9.4, duration_seconds: 65, thumbnail_url: "/cover" },
    ];
    let opened = null;
    const render = (items, error = "") => renderTopClips(container, count, items, (clip) => { opened = clip; }, (value) => `${value}s`, error);
    render(clips);
    assert.equal(count.textContent, "Top 2");
    const [best, recent] = container.children;
    assert.equal(best.children[1].children[0].tagName, "img");
    assert.equal(best.children[1].children[1].textContent, "65s");
    assert.equal(best.children[3].children[1].textContent, "9.4");
    assert.equal(recent.children[1].children[0].tagName, "video");
    assert.equal(recent.children[3].children[1].textContent, "—");
    best.dispatchEvent(new Event("click"));
    assert.equal(opened, clips[1]);
    clips[0].viral_score = 9.8;
    render(clips);
    assert.equal(container.children[0].children[2].textContent, "Clipe novo");
    render([]);
    assert.equal(count.textContent, "Top 0");
    assert.match(container.children[0].textContent, /aparecerão aqui/);
    render([], "Falha ao carregar.");
    assert.equal(container.children[0].textContent, "Falha ao carregar.");
    assert.match(container.children[0].className, /is-error/);
});
