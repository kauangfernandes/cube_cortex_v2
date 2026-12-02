import assert from "node:assert/strict";
import test from "node:test";
import { ClipNotificationTracker } from "../app/static/js/toast_notifier.js";

function fixture(initial = null) {
    let value = initial === null ? null : JSON.stringify(initial);
    const storage = { getItem: () => value, setItem: (_key, next) => { value = next; } };
    const notifications = [];
    const errors = [];
    const options = {
        storage: () => storage,
        loadExisting: async () => [],
        onNotify: (clip) => notifications.push(clip.id),
        onError: (message) => errors.push(message),
    };
    return { options, notifications, errors, stored: () => JSON.parse(value) };
}

test("sincronização inicial silencia clipes antigos e persiste IDs entre recargas", async () => {
    const f = fixture([1]);
    f.options.loadExisting = async () => [{ id: 1 }, { id: 2 }];
    const tracker = new ClipNotificationTracker(f.options);
    tracker.record([{ id: 1 }, { id: 2 }]);
    await tracker.initialize();
    assert.deepEqual(f.notifications, []);
    assert.deepEqual(f.stored(), ["1", "2"]);
    tracker.record([{ id: 2 }, { id: 3, channel_id: 1 }]);
    assert.deepEqual(f.notifications, [3]);
    const reloaded = new ClipNotificationTracker(f.options);
    await reloaded.initialize();
    reloaded.record([{ id: 1 }, { id: 2 }, { id: 3 }]);
    assert.deepEqual(f.notifications, [3]);
});

test("agrupa por canal, usa data e ID para o mais recente e marca todos como vistos", async () => {
    const f = fixture();
    const tracker = new ClipNotificationTracker(f.options);
    await tracker.initialize();
    const clips = [
        { id: 4, channel_id: 1, created_at: "2026-01-02 12:00:00" },
        { id: 3, channel_id: 1, created_at: "2026-01-01 12:00:00" },
        { id: 6, channel_id: 2, created_at: "2026-01-01 12:00:00" },
        { id: 5, channel_id: 1, created_at: "2026-01-02 12:00:00" },
    ];
    tracker.record(clips);
    assert.deepEqual(f.notifications, [5, 6]);
    assert.deepEqual(new Set(f.stored()), new Set(["3", "4", "5", "6"]));
    tracker.record(clips);
    assert.deepEqual(f.notifications, [5, 6]);
});

test("clipe criado manualmente durante sincronização não é perdido nem repetido", async () => {
    const f = fixture();
    let finish;
    f.options.loadExisting = () => new Promise((resolve) => { finish = resolve; });
    const tracker = new ClipNotificationTracker(f.options);
    const loading = tracker.initialize();
    const clip = { id: 10, channel_id: 1 };
    tracker.record([clip]);
    tracker.record([clip], { created: true });
    finish([{ id: 10 }]);
    await loading;
    tracker.record([clip]);
    assert.deepEqual(f.notifications, [10]);
    assert.deepEqual(f.stored(), ["10"]);
});

test("falhas de sincronização são informadas e permitem nova tentativa", async () => {
    const f = fixture();
    let attempts = 0;
    f.options.loadExisting = async () => {
        if (++attempts === 1) throw new Error("offline");
        return [{ id: 1 }];
    };
    const tracker = new ClipNotificationTracker(f.options);
    await tracker.initialize();
    assert.equal(f.errors.length, 1);
    tracker.record([{ id: 1 }, { id: 2, channel_id: 1 }]);
    await tracker.initialize();
    assert.deepEqual(f.notifications, [2]);
});

test("erro de armazenamento é informado e a sessão continua deduplicando", async () => {
    const f = fixture();
    f.options.storage = () => ({ getItem: () => null, setItem: () => { throw new Error("quota"); } });
    const tracker = new ClipNotificationTracker(f.options);
    await tracker.initialize();
    tracker.record([{ id: 1 }]);
    tracker.record([{ id: 1 }]);
    assert.equal(f.errors.length, 1);
    assert.deepEqual(f.notifications, [1]);
});

test("abas preservam e respeitam IDs vistos por outra aba", async () => {
    const f = fixture();
    const first = new ClipNotificationTracker(f.options);
    const second = new ClipNotificationTracker(f.options);
    await Promise.all([first.initialize(), second.initialize()]);
    first.record([{ id: 1 }]);
    second.record([{ id: 1 }, { id: 2 }]);
    assert.deepEqual(f.notifications, [1, 2]);
    assert.deepEqual(f.stored(), ["1", "2"]);
});

test("ID de clipe excluído pode ser reutilizado por um novo clipe", async () => {
    const f = fixture([1]);
    const tracker = new ClipNotificationTracker(f.options);
    await tracker.initialize();
    tracker.forget([1]);
    assert.deepEqual(f.stored(), []);
    tracker.record([{ id: 1 }], { created: true });
    assert.deepEqual(f.notifications, [1]);
});

test("sincronização atrasada não restaura ID de clipe removido", async () => {
    const f = fixture();
    let finish;
    f.options.loadExisting = () => new Promise((resolve) => { finish = resolve; });
    const tracker = new ClipNotificationTracker(f.options);
    const loading = tracker.initialize();
    tracker.record([{ id: 1 }]);
    tracker.forget([1]);
    finish([{ id: 1 }]);
    await loading;
    assert.deepEqual(f.notifications, []);
    assert.deepEqual(f.stored(), []);
    tracker.record([{ id: 1 }], { created: true });
    assert.deepEqual(f.notifications, [1]);
});
