const COOKIE_NAME = "cube_cortex_clips_prefs";
export const defaultClipPreferences = () => ({
    mode: "grid", rows: 2, score: "", date: "", specificDate: "", platform: "", channel: "", streamer: "",
});

export function readClipPreferences(cookie) {
    const defaults = defaultClipPreferences();
    const item = cookie.split("; ").find((part) => part.startsWith(`${COOKIE_NAME}=`));
    if (!item) return defaults;
    try {
        const saved = JSON.parse(decodeURIComponent(item.slice(COOKIE_NAME.length + 1)));
        if (!saved || typeof saved !== "object" || Array.isArray(saved)) throw new Error("Preferências inválidas.");
        return {
            mode: ["grid", "slides", "slide-grid", "list"].includes(saved.mode) ? saved.mode : defaults.mode,
            rows: [2, 3, 4].includes(saved.rows) ? saved.rows : defaults.rows,
            score: ["", "6", "7", "8", "9"].includes(saved.score) ? saved.score : "",
            date: ["", "today", "week", "specific"].includes(saved.date) ? saved.date : "",
            specificDate: typeof saved.specificDate === "string" && /^\d{4}-\d{2}-\d{2}$/.test(saved.specificDate) ? saved.specificDate : "",
            platform: ["", "youtube", "tiktok", "twitch", "instagram", "kick"].includes(saved.platform) ? saved.platform : "",
            channel: typeof saved.channel === "string" && /^(?:|unassigned|[1-9]\d*)$/.test(saved.channel) ? saved.channel : "",
            streamer: typeof saved.streamer === "string" ? saved.streamer.slice(0, 200) : "",
        };
    } catch (error) {
        console.warn("Não foi possível restaurar as preferências de clipes.", error);
        return defaults;
    }
}

export function saveClipPreferences(prefs) {
    document.cookie = `${COOKIE_NAME}=${encodeURIComponent(JSON.stringify(prefs))}; Max-Age=2592000; Path=/; SameSite=Lax`;
}

export function matchesClipFilters(clip, prefs, now = new Date()) {
    if (prefs.score && (clip.viral_score == null || !Number.isFinite(Number(clip.viral_score))
        || Number(clip.viral_score) < Number(prefs.score) || Number(clip.viral_score) > 10)) return false;
    if (prefs.streamer && !`${clip.channel_name || ""} ${clip.channel_handle || ""}`.toLocaleLowerCase().includes(prefs.streamer.trim().toLocaleLowerCase())) return false;
    if (prefs.date) {
        const day = typeof clip.created_at === "string" ? clip.created_at.slice(0, 10) : "";
        if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) return false;
        const localDay = (date) => `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
        if (prefs.date === "specific" && (!prefs.specificDate || day !== prefs.specificDate)) return false;
        if (prefs.date === "today" && day !== localDay(now)) return false;
        if (prefs.date === "week") {
            const start = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 6);
            if (day < localDay(start) || day > localDay(now)) return false;
        }
    }
    return true;
}

export function filterLibraryClips(clips, viewStatus, channel, prefs) {
    return clips.filter((clip) =>
        (viewStatus !== "captured" || clip.status === "captured")
        && (!channel || String(clip.channel_id) === channel)
        && matchesClipFilters(clip, prefs));
}
