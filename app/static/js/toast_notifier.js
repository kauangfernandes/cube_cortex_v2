export const ToastNotifier = {
    show({ title = "", message = "", type = "info", duration = 10000, thumbnailUrl, onClick }) {
        if (!Number.isFinite(duration) || duration <= 0) throw new RangeError("Duração do toast inválida.");
        const region = document.querySelector("#toast-container");
        const toast = document.createElement("div");
        toast.className = `toast is-${["success", "error", "info"].includes(type) ? type : "info"}`;
        toast.style.setProperty("--toast-duration", `${duration}ms`);
        const clickable = typeof onClick === "function";
        const main = document.createElement(clickable ? "button" : "div");
        main.className = "toast-main";
        if (clickable) main.type = "button";
        if (thumbnailUrl) {
            const image = document.createElement("img");
            image.className = "toast-thumbnail";
            image.src = thumbnailUrl;
            image.alt = "";
            main.append(image);
        }
        const content = document.createElement("div");
        content.className = "toast-content";
        if (title) {
            const heading = document.createElement("strong");
            heading.className = "toast-title";
            heading.textContent = title;
            content.append(heading);
        }
        const text = document.createElement("span");
        text.textContent = message;
        content.append(text);
        main.append(content);
        toast.append(main);
        const closeButton = document.createElement("button");
        closeButton.type = "button";
        closeButton.className = "toast-close";
        closeButton.setAttribute("aria-label", "Fechar notificação");
        closeButton.textContent = "×";
        toast.append(closeButton);
        const progress = document.createElement("div");
        progress.className = "toast-progress";
        progress.setAttribute("aria-hidden", "true");
        toast.append(progress);
        let closed = false;
        const close = () => {
            if (closed) return;
            closed = true;
            window.clearTimeout(timer);
            toast.classList.add("is-leaving");
            window.setTimeout(() => toast.remove(), 200);
        };
        closeButton.addEventListener("click", (event) => {
            event.stopPropagation();
            close();
        });
        if (clickable) {
            toast.classList.add("is-clickable");
            const activate = () => {
                if (closed) return;
                close();
                onClick();
            };
            toast.addEventListener("click", activate);
        }
        region.append(toast);
        const timer = window.setTimeout(close, duration);
    },
};

const SEEN_CLIPS_KEY = "cube_cortex_seen_clip_ids";

export class ClipNotificationTracker {
    constructor({ loadExisting, storage, onNotify, onError }) {
        this.loadExisting = loadExisting;
        this.onNotify = onNotify;
        this.onError = onError;
        this.storage = null;
        this.seen = new Set();
        this.initialSeen = new Set();
        this.processed = new Set();
        this.pending = [];
        this.forgotten = new Set();
        this.initialized = false;
        this.loading = null;
        this.loadFailed = false;
        try {
            this.storage = storage();
        } catch (error) {
            this.onError("Não foi possível acessar o histórico de notificações; ele não será persistido.", error);
        }
        this.mergeStored();
    }

    mergeStored() {
        if (!this.storage) return;
        try {
            const value = this.storage.getItem(SEEN_CLIPS_KEY);
            if (value === null) return;
            const ids = JSON.parse(value);
            if (!Array.isArray(ids) || ids.some((id) => !["string", "number"].includes(typeof id))) {
                throw new Error("Lista de clipes vistos inválida.");
            }
            for (const id of ids) {
                const key = String(id);
                if (!this.seen.has(key)) this.initialSeen.add(key);
                this.seen.add(key);
            }
        } catch (error) {
            this.storage = null;
            this.onError("Não foi possível acessar o histórico de notificações; ele não será persistido.", error);
        }
    }

    persist(merge = true) {
        if (merge) this.mergeStored();
        if (!this.storage) return;
        try {
            this.storage.setItem(SEEN_CLIPS_KEY, JSON.stringify([...this.seen]));
        } catch (error) {
            this.storage = null;
            this.onError("Não foi possível salvar o histórico de notificações; ele não será persistido.", error);
        }
    }

    forget(ids) {
        this.mergeStored();
        for (const id of ids) {
            const key = String(id);
            this.seen.delete(key);
            this.initialSeen.delete(key);
            this.processed.delete(key);
            if (!this.initialized) this.forgotten.add(key);
        }
        if (!this.initialized) {
            for (const batch of this.pending) {
                batch.clips = batch.clips.filter((clip) => !this.forgotten.has(String(clip.id)));
            }
        }
        this.persist(false);
    }

    async initialize() {
        if (this.initialized) return;
        if (this.loading) return this.loading;
        this.loading = (async () => {
            let existing;
            try {
                existing = await this.loadExisting();
                if (!Array.isArray(existing)) throw new Error("Lista de clipes existentes inválida.");
            } catch (error) {
                if (!this.loadFailed) {
                    this.onError("Não foi possível sincronizar os clipes existentes; as notificações serão retomadas após nova tentativa.", error);
                    this.loadFailed = true;
                }
                return;
            }
            existing.forEach((clip) => {
                const id = String(clip.id);
                if (!this.forgotten.has(id)) this.seen.add(id);
            });
            this.forgotten.clear();
            this.persist();
            this.initialized = true;
            for (const batch of this.pending.splice(0)) this.process(batch.clips, batch.created);
        })();
        try {
            await this.loading;
        } finally {
            this.loading = null;
        }
    }

    record(clips, { created = false } = {}) {
        if (!clips.length) {
            if (!this.initialized) void this.initialize();
            return;
        }
        if (this.initialized) {
            this.process(clips, created);
        } else {
            this.pending.push({ clips, created });
            void this.initialize();
        }
    }

    process(clips, created) {
        this.mergeStored();
        const latestByChannel = new Map();
        for (const clip of clips) {
            const id = String(clip.id);
            // A manual creation may already be included in an in-flight initial snapshot.
            if (this.processed.has(id) || (created ? this.initialSeen.has(id) : this.seen.has(id))) continue;
            this.seen.add(id);
            this.processed.add(id);
            const channelId = clip.channel_id ?? clip.channel?.id;
            const handle = clip.channel_handle;
            const key = channelId != null ? `id:${channelId}`
                : handle ? `handle:${clip.channel_platform || clip.platform || ""}:${handle.toLowerCase()}`
                    : `clip:${id}`;
            const previous = latestByChannel.get(key);
            const date = clip.created_at || "";
            const previousDate = previous?.created_at || "";
            if (!previous || date > previousDate || (date === previousDate && Number(clip.id) > Number(previous.id))) {
                latestByChannel.set(key, clip);
            }
        }
        if (!latestByChannel.size) return;
        this.persist();
        for (const clip of latestByChannel.values()) this.onNotify(clip);
    }
}
