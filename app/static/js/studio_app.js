import { initializeHashtagAnalyzer } from "./hashtag_ui.js";
import { initializeTelemetry } from "./telemetry_ui.js";
import { PlayerAdapter } from "./player_adapter.js";
import { editorRegistry } from "./editors/editor_registry.js";
import { konvaAdapter } from "./editors/konva_adapter.js";
import { openReelAdapter } from "./editors/openreel_adapter.js";
import { gameplayPreEditor } from "./editors/gameplay_preeditor.js";
import { ClipNotificationTracker, ToastNotifier } from "./toast_notifier.js";
import { initializePublications, refreshPublications, sendClipToPublications } from "./publications_ui.js";
import { renderTopClips } from "./top_clips.js";
import { filterLibraryClips, matchesClipFilters, readClipPreferences, saveClipPreferences } from "./clips_preferences.js";
import { initializeGameplayCapture } from "./gameplay_capture_ui.js";
import { initializeUpdateUI } from "./update_ui.js";
import { initializeLicense, requireFeature } from "./license_ui.js";

const clipPreferences = readClipPreferences(document.cookie);

const state = {
    activeContext: null,
    activeChannelId: null,
    activeClips: [],
    activeClipsCount: 0,
    analyzedClip: null,
    suggestions: [],
    aiEnabled: false,
    connections: [],
    clipPlatformFilters: { captured: clipPreferences.platform, edited: clipPreferences.platform },
    clipChannelFilters: { captured: clipPreferences.channel, edited: clipPreferences.channel },
    recentChannels: [],
    liveWatchChatWarning: "",
    chatEnabled: false,
    liveTranscript: [],
    recentMessages: [],
    chatSpikes: [],
    activeStreams: [],
    focusedKey: null,
    viewingExternal: false,
    streamGrid: false,
};
const gameplayCapture = initializeGameplayCapture({ requestJson, notify: showToast });
const monitoredGameplayRenders = new Set();

const pendingChannelDeletions = new Set();
const pendingAutoEdits = new Set();
const selectedClipIds = new Set();
const pendingClipAnalyses = new Set();
let batchAnalysis = { running: false, total: 0, completed: 0 };
let batchPollTimer = null;
let batchPollInFlight = false;
let batchStartPending = false;
let batchStatusRevision = 0;
let openDetailClip = null;
let channelToRemove = null;
let channelRemovalBusy = false;
const clipCarousels = new Map();
const closedChannelAccordions = new Set();
const knownLiveStates = new Map();
let liveAlertsInFlight = false;
let clipCarouselObserver = null;
const clipLibraryRevisions = { captured: 0, edited: 0 };
let recentChannelsRevision = 0;
let liveWatchTimer = null;
let liveWatchError = "";
let chatStream = null;
let chatStreamContext = null;
let chatStreamRevision = 0;
let streamStatusRevision = 0;
let activeClipsRevision = 0;
let streamMutation = false;
let visibleCapturedClips = [];
let clipsToDelete = [];
let clipDeletionBusy = false;
let batchStatusInitialized = false;
let selectedEditorClipId = null;

function updateChatStream() {
    const key = state.chatEnabled && state.activeContext?.is_live && !state.viewingExternal
        ? state.focusedKey : null;
    if (key === chatStreamContext) return;
    if (chatStream) chatStream.close();
    chatStream = null;
    chatStreamContext = key;
    chatStreamRevision += 1;
    if (!key) return;
    const stream = new EventSource(`/api/studio/live-watch/chat/stream?channel_key=${encodeURIComponent(key)}`);
    chatStream = stream;
    let warned = false;
    stream.onmessage = (event) => {
        if (chatStream !== stream) return;
        try {
            const data = JSON.parse(event.data);
            chatStreamRevision += 1;
            state.recentMessages = data.recent_messages;
            state.chatSpikes = data.spikes;
            state.liveWatchChatWarning = data.chat_warning || "";
            warned = false;
            renderLivePanels();
        } catch (error) {
            console.error("Mensagem inválida no fluxo do chat:", error);
        }
    };
    stream.onerror = () => {
        if (chatStream === stream && !streamMutation && !warned) {
            warned = true;
            showToast("Chat em tempo real indisponível; usando atualização periódica.", "error");
        }
    };
}

function updateLiveWatchPolling() {
    if (liveWatchTimer !== null) return;
    void refreshStreamStatus();
    liveWatchTimer = window.setInterval(() => void refreshStreamStatus(), 5_000);
}

editorRegistry.register("video", openReelAdapter);
editorRegistry.register("konva", konvaAdapter);
editorRegistry.setImageEditor("konva");

function showToast(message, type = "success") {
    ToastNotifier.show({ message, type });
}

const clipNotifications = new ClipNotificationTracker({
    loadExisting: () => fetchClips(),
    storage: () => window.localStorage,
    onError: (message, error) => {
        console.error(message, error);
        showToast(message, "error");
    },
    onNotify: (clip) => {
        ToastNotifier.show({
            title: "Novo corte capturado!",
            message: `${clip.title} (${clip.duration_seconds}s)`,
            type: "success",
            thumbnailUrl: clip.thumbnail_url || clip.media?.cover_image || clip.channel_avatar || clip.channel?.avatar_url,
            onClick: () => openClipDetails(clip),
        });
    },
});

async function pollLiveAlerts() {
    if (liveAlertsInFlight) return;
    liveAlertsInFlight = true;
    try {
        const data = await requestJson("/api/studio/channels/live-alerts");
        const channelIds = new Set(data.channels.map((channel) => String(channel.id)));
        for (const id of knownLiveStates.keys()) {
            if (!channelIds.has(id)) knownLiveStates.delete(id);
        }
        for (const channel of data.channels) {
            if (channel.is_live !== true && channel.is_live !== false) continue;
            const id = String(channel.id);
            const previous = knownLiveStates.get(id);
            knownLiveStates.set(id, channel.is_live);
            if (!channel.is_live || previous === true) continue;
            const name = channel.channel_name || channel.channel_handle || "Canal";
            ToastNotifier.show({
                title: "🔴 Canal ao vivo agora!",
                message: `${name} iniciou transmissão na ${platformLabel(channel.platform)}`,
                type: "success",
                duration: 10000,
                thumbnailUrl: channel.avatar_url,
                onClick: () => {
                    if (streamMutation) {
                        showToast("Aguarde a busca atual antes de abrir outra live.", "error");
                        return;
                    }
                    setView("studio");
                    const query = channel.channel_url || channel.channel_handle;
                    document.querySelector("#search-query").value = query;
                    void searchContent(query);
                },
            });
        }
    } catch (error) {
        console.error("Não foi possível consultar alertas de lives:", error);
    } finally {
        liveAlertsInFlight = false;
    }
}

function renderLiveFeed(container, entries, emptyMessage, createLine) {
    const key = JSON.stringify([entries, emptyMessage]);
    if (container.dataset.feedKey === key) return;
    const nearBottom = container.scrollHeight - container.scrollTop - container.clientHeight <= 24;
    const previousTop = container.scrollTop;
    container.dataset.feedKey = key;
    container.replaceChildren();
    if (!entries.length) {
        const empty = document.createElement("p");
        empty.className = "empty-note";
        empty.textContent = emptyMessage;
        container.append(empty);
    } else {
        entries.forEach((entry) => container.append(createLine(entry)));
    }
    container.scrollTop = nearBottom ? container.scrollHeight : previousTop;
}

function initializeFeedAccordions() {
    document.querySelectorAll(".studio-accordion .live-feed").forEach((feed) => {
        const accordion = feed.closest("details");
        let follow = true;
        let previousTop = 0;
        feed.addEventListener("scroll", () => {
            if (!accordion.open) return;
            previousTop = feed.scrollTop;
            follow = feed.scrollHeight - previousTop - feed.clientHeight <= 24;
        });
        accordion.addEventListener("toggle", () => {
            if (!accordion.open) return;
            requestAnimationFrame(() => {
                if (accordion.open) feed.scrollTop = follow ? feed.scrollHeight : previousTop;
            });
        });
    });
}

function renderLivePanels() {
    renderLiveFeed(
        document.querySelector("#live-transcript"), state.liveTranscript,
        !state.activeContext?.is_live ? "Selecione uma live para acompanhar a transcrição."
            : !state.aiEnabled ? "Ative a IA para analisar o áudio da live."
                : "Aguardando análise da live.",
        (entry) => {
            const line = document.createElement("p");
            line.className = `live-feed-line${entry.highlight ? " is-highlight" : ""}`;
            const time = document.createElement("span");
            time.className = "live-feed-time";
            time.textContent = `[${entry.time}]`;
            line.append(time, document.createTextNode(entry.text));
            return line;
        },
    );
    renderLiveFeed(
        document.querySelector("#live-chat-messages"), state.chatEnabled ? state.recentMessages : [],
        !state.chatEnabled ? "Ative o chat para acompanhar as mensagens."
            : state.liveWatchChatWarning || "Aguardando mensagens do chat.",
        (entry) => {
            const line = document.createElement("p");
            line.className = `live-feed-line${entry.highlight ? " is-highlight" : ""}`;
            const author = document.createElement("strong");
            author.className = "live-feed-author";
            author.textContent = `${entry.author}:`;
            line.append(author, document.createTextNode(entry.text));
            return line;
        },
    );
    document.querySelector("#chat-state-title").textContent =
        state.chatEnabled ? "Análise de chat ativa" : "Análise desativada";
    document.querySelector("#chat-state-copy").textContent = state.chatEnabled
        ? state.liveWatchChatWarning || "Mensagens públicas e reações da transmissão."
        : "O chat permanece isolado e não interfere nos cortes.";
    document.querySelector("#chat-insight").classList.toggle("is-active", state.chatEnabled);
    document.querySelector("#chat-insight span:last-child").textContent =
        state.chatEnabled && state.chatSpikes.length
            ? `${state.chatSpikes.length} pico(s) de atividade`
            : state.chatEnabled ? "Aguardando atividade da live" : "Análise de chat desativada";
}

async function requestJson(url, options = {}) {
    const headers = { ...options.headers };
    if (options.body && !(options.body instanceof FormData)) {
        headers["Content-Type"] = "application/json";
    }
    const response = await fetch(url, { ...options, headers });
    const result = await response.json();
    if (!response.ok || result.status !== "ok") {
        throw new Error(result.error?.message || "A solicitação não foi concluída.");
    }
    return result.data;
}

function setView(viewName) {
    if (viewName === "edited" && !requireFeature("editor")) return false;
    if (viewName === "connections" && !requireFeature("publisher")) return false;
    document.querySelectorAll("[data-view]").forEach((panel) => {
        const isActive = panel.dataset.view === viewName;
        panel.hidden = !isActive;
        panel.classList.toggle("is-visible", isActive);
    });
    document.querySelectorAll("[data-view-target]").forEach((button) => {
        const isActive = button.dataset.viewTarget === viewName;
        button.classList.toggle("is-active", isActive);
        if (button.classList.contains("drawer-link")) {
            button.setAttribute("aria-current", isActive ? "page" : "false");
        }
    });
    closeMobileMenu();
    if (viewName === "captured") void loadClipLibrary("captured");
    if (viewName === "edited") void loadClipLibrary("edited");
    if (viewName === "connections") {
        void refreshPublications();
    }
    return true;
}

function closeMobileMenu() {
    const drawer = document.querySelector("#mobile-drawer");
    const toggle = document.querySelector("#mobile-menu-toggle");
    drawer.hidden = true;
    toggle.setAttribute("aria-expanded", "false");
    toggle.setAttribute("aria-label", "Abrir navegação");
}

function initializeNavigation() {
    document.querySelectorAll("[data-view-target]").forEach((button) => {
        button.addEventListener("click", () => setView(button.dataset.viewTarget));
    });
    document.querySelector("#mobile-menu-toggle").addEventListener("click", (event) => {
        const drawer = document.querySelector("#mobile-drawer");
        const open = drawer.hidden;
        drawer.hidden = !open;
        event.currentTarget.setAttribute("aria-expanded", String(open));
        event.currentTarget.setAttribute("aria-label", open ? "Fechar navegação" : "Abrir navegação");
    });
    document.addEventListener("click", (event) => {
        const drawer = document.querySelector("#mobile-drawer");
        const toggle = document.querySelector("#mobile-menu-toggle");
        if (!drawer.hidden && !drawer.contains(event.target) && !toggle.contains(event.target)) {
            closeMobileMenu();
        }
    });
    document.addEventListener("keydown", (event) => {
        if (event.key === "Escape") {
            closeMobileMenu();
        }
    });
}

function formatTime(seconds) {
    const total = Math.max(0, Math.floor(Number(seconds) || 0));
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const remainder = total % 60;
    return hours
        ? `${hours}:${String(minutes).padStart(2, "0")}:${String(remainder).padStart(2, "0")}`
        : `${minutes}:${String(remainder).padStart(2, "0")}`;
}

function platformLabel(platform) {
    return {
        youtube: "YouTube",
        tiktok: "TikTok",
        twitch: "Twitch",
        instagram: "Instagram",
        ig: "Instagram",
        kick: "Kick",
    }[platform] || platform;
}

function updateTwitchStreamerInfo(context) {
    const isTwitchLive = context?.platform?.toLowerCase() === "twitch" && context.is_live;
    document.querySelector(".player-card").classList.toggle("is-twitch-live", Boolean(isTwitchLive));
    const info = document.querySelector("#twitch-streamer-info");
    info.hidden = !isTwitchLive;
    if (!isTwitchLive) return;

    const metadata = context.raw_metadata || {};
    const name = context.channel_name || context.channel_handle || "Canal";
    const title = metadata.description || context.title || name;
    const category = context.category || context.game || context.game_name
        || metadata.category || metadata.game || metadata.game_name
        || (Array.isArray(metadata.categories) ? metadata.categories[0] : "");
    document.querySelector("#twitch-streamer-name").textContent = name;
    document.querySelector("#twitch-streamer-title").textContent = title;
    const categoryElement = document.querySelector("#twitch-streamer-category");
    categoryElement.textContent = typeof category === "string" ? category : "";
    categoryElement.hidden = !categoryElement.textContent;
    document.querySelector("#twitch-streamer-initial").textContent = name.trim().charAt(0).toUpperCase() || "?";
    const avatar = document.querySelector("#twitch-streamer-avatar");
    const avatarUrl = context.avatar_url || "";
    if (avatar.getAttribute("src") !== avatarUrl) {
        avatar.hidden = !avatarUrl;
        if (avatarUrl) avatar.src = avatarUrl;
        else avatar.removeAttribute("src");
    }
}

function activateContent(context, channelId, chunks = []) {
    void gameplayCapture.activate(channelId, context);
    state.activeContext = context;
    state.activeChannelId = channelId;
    renderRecentChannels();
    state.analyzedClip = null;
    state.suggestions = [];
    state.liveTranscript = [];
    state.recentMessages = [];
    state.chatSpikes = [];
    state.liveWatchChatWarning = "";
    updateTwitchStreamerInfo(context);
    document.querySelector("#player-title").textContent =
        context?.title || context?.channel_name || "Nenhum conteúdo selecionado";
    document.querySelector("#source-description").textContent = context
        ? `${platformLabel(context.platform)} · ${context.is_live ? "Transmissão ao vivo" : context.content_type === "vod" ? "Vídeo / VOD" : "Canal offline"}`
        : "Aguardando fonte de mídia";
    const pill = document.querySelector("#live-pill");
    pill.textContent = context?.is_live ? "AO VIVO" : context?.content_type === "vod" ? "VOD" : context ? "OFFLINE" : "AGUARDANDO";
    pill.classList.toggle("is-live", Boolean(context?.is_live));
    document.querySelector("#media-duration").textContent =
        context?.duration_seconds ? formatTime(context.duration_seconds) : "--:--";
    document.querySelector("#clip-title").value = context?.title || "";
    document.querySelector("#clip-end").value = String(Math.min(Math.max(context?.duration_seconds || 30, 1), 30));
    document.querySelector("#live-clip-hint").hidden = !context?.is_live;
    document.querySelector("#create-clip-button").disabled =
        !channelId || !context?.stream_or_video_url || !(context.is_live || context.content_type === "vod");
    document.querySelector("#hashtag-title").value = context?.title || "";
    document.querySelector("#hashtag-context").value = context?.is_live ? "corte_live" : "video_vod";
    document.querySelector("#suggestions-list").innerHTML = chunks.length
        ? `<p class="muted-copy">VOD longo dividido em ${chunks.length} partes para processamento.</p>`
        : '<p class="empty-note">Os destaques sugeridos aparecerão aqui.</p>';
    window.dispatchEvent(new CustomEvent("cube:active-context", { detail: context }));
    updateChatStream();
    renderLivePanels();
    void loadActiveClips();
}

function renderStreamPlayers() {
    const root = document.querySelector("#studio-player-container");
    const keys = new Set(state.activeStreams.map((stream) => stream.channel_key));
    for (const slot of root.querySelectorAll(".player-slot[data-channel-key]")) {
        if (!keys.has(slot.dataset.channelKey)) {
            PlayerAdapter.clear(slot);
            slot.remove();
        }
    }
    for (const stream of state.activeStreams) {
        let slot = document.getElementById(`player-slot-${stream.channel_key}`);
        if (!slot) {
            slot = document.createElement("div");
            slot.id = `player-slot-${stream.channel_key}`;
            slot.className = "player-slot";
            slot.dataset.channelKey = stream.channel_key;
            root.append(slot);
            PlayerAdapter.mount(stream.context, slot, stream.channel_key);
        }
        slot.hidden = state.viewingExternal || (!state.streamGrid && stream.channel_key !== state.focusedKey);
    }
    const external = document.getElementById("player-slot-external");
    if (external) external.hidden = !state.viewingExternal;
    const grid = state.streamGrid && !state.viewingExternal && state.activeStreams.length > 1;
    root.classList.toggle("is-grid", grid);
    document.querySelector("#player-frame").classList.toggle("is-grid", grid);
    document.querySelector("#player-frame").classList.toggle(
        "has-video", [...root.children].some((slot) => !slot.hidden && slot.hasChildNodes()),
    );
    const toggle = document.querySelector("#stream-layout-toggle");
    toggle.setAttribute("aria-pressed", String(state.streamGrid));
    toggle.textContent = state.streamGrid ? "Foco Único" : "Grade Multi-Live";
}

function renderStreamChips() {
    const list = document.querySelector("#active-streams-list");
    const key = JSON.stringify([state.focusedKey, state.viewingExternal, state.activeStreams.map((stream) =>
        [stream.channel_key, stream.context.channel_name, stream.context.channel_handle, stream.context.platform, stream.queued])]);
    if (list.dataset.renderKey === key) return;
    list.dataset.renderKey = key;
    list.replaceChildren();
    if (!state.activeStreams.length) {
        const empty = document.createElement("p");
        empty.className = "muted-copy";
        empty.textContent = "Nenhuma live aberta.";
        list.append(empty);
        return;
    }
    for (const stream of state.activeStreams) {
        const name = stream.context.channel_name || stream.context.channel_handle;
        const chip = document.createElement("div");
        chip.className = "multi-stream-chip";
        chip.classList.toggle("is-focused", !state.viewingExternal && stream.channel_key === state.focusedKey);
        const focus = document.createElement("button");
        focus.type = "button";
        focus.className = "multi-stream-focus";
        if (stream.context.platform === "kick") {
            focus.append(createKickIcon(), document.createTextNode(" "));
        }
        focus.append(document.createTextNode(`${name}${stream.queued ? " · IA em fila" : ""}`));
        focus.setAttribute("aria-pressed", String(!state.viewingExternal && stream.channel_key === state.focusedKey));
        focus.addEventListener("click", () => void changeStream(stream.channel_key, "focus"));
        const remove = document.createElement("button");
        remove.type = "button";
        remove.className = "multi-stream-remove";
        remove.textContent = "×";
        remove.setAttribute("aria-label", `Fechar live de ${name}`);
        remove.addEventListener("click", () => void changeStream(stream.channel_key, "remove"));
        chip.append(focus, remove);
        list.append(chip);
    }
}

function applyStreamStatus(data, chatRevision) {
    const previousKey = state.focusedKey;
    const previousChannels = state.activeStreams.map((stream) => stream.channel_id).join(",");
    const previousClipIds = new Set(state.activeStreams.flatMap((stream) => stream.clips).map((clip) => String(clip.id)));
    const previousEdits = new Map(state.activeStreams.flatMap((stream) => stream.clips)
        .map((clip) => [String(clip.id), clip.media?.edited_video || ""]));
    state.activeStreams = data.active_streams;
    state.focusedKey = data.focused_key;
    const focused = state.activeStreams.find((stream) => stream.channel_key === state.focusedKey);
    const focusChanged = !state.viewingExternal && (
        previousKey !== state.focusedKey
        || (focused && (!state.activeContext?.is_live || state.activeChannelId !== focused.channel_id))
    );
    if (focusChanged) activateContent(focused?.context || null, focused?.channel_id || null);
    else if (!state.viewingExternal && focused) updateTwitchStreamerInfo(focused.context);
    renderStreamPlayers();
    renderStreamChips();
    updateChatStream();
    const visible = !state.viewingExternal ? focused : null;
    document.querySelector("#live-watch-badge").hidden = !visible?.active;
    document.querySelector("#twitch-watch-badge").hidden = !visible?.active;
    const error = visible?.error || "";
    if (error && error !== liveWatchError) showToast(`Vigilância IA: ${error}`, "error");
    liveWatchError = error;
    if (visible) {
        state.liveTranscript = visible.live_transcript;
        if (focusChanged || chatRevision === chatStreamRevision) {
            state.liveWatchChatWarning = visible.chat_warning || "";
            state.recentMessages = visible.recent_messages;
            state.chatSpikes = visible.spikes;
        }
        renderLivePanels();
    }
    const streamClips = state.activeStreams.flatMap((stream) => stream.clips);
    const newClips = streamClips.some((clip) => !previousClipIds.has(String(clip.id)));
    clipNotifications.record(streamClips);
    const completedEdits = state.activeStreams.flatMap((stream) => stream.clips).some((clip) =>
        previousEdits.has(String(clip.id)) && previousEdits.get(String(clip.id)) !== (clip.media?.edited_video || ""));
    if (newClips || previousChannels !== state.activeStreams.map((stream) => stream.channel_id).join(",")) {
        void loadActiveClips();
    }
    if (newClips) {
        void loadClipLibrary("captured");
        void loadClipLibrary("edited");
    }
    if (completedEdits) void refreshClipViews();
}

async function refreshStreamStatus(force = false) {
    if (streamMutation && !force) return;
    const revision = ++streamStatusRevision;
    const chatRevision = chatStreamRevision;
    try {
        const data = await requestJson("/api/studio/live-watch/status");
        if (revision === streamStatusRevision) applyStreamStatus(data, chatRevision);
    } catch (error) {
        if (revision === streamStatusRevision && liveWatchError !== error.message) {
            liveWatchError = error.message;
            showToast(error.message, "error");
        }
    }
}

async function changeStream(channelKey, action) {
    if (streamMutation) return;
    streamMutation = true;
    const revision = ++streamStatusRevision;
    try {
        const suffix = action === "focus" ? "/focus" : "";
        const data = await requestJson(`/api/studio/live-watch/streams/${encodeURIComponent(channelKey)}${suffix}`, {
            method: action === "focus" ? "POST" : "DELETE",
        });
        if (revision !== streamStatusRevision) return;
        if (action === "focus") state.viewingExternal = false;
        applyStreamStatus(data, chatStreamRevision);
    } catch (error) {
        showToast(error.message, "error");
    } finally {
        streamMutation = false;
    }
}

function createKickIcon() {
    const icon = document.createElement("i");
    icon.className = "fa-brands fa-kickstarter pf-kick";
    icon.setAttribute("aria-hidden", "true");
    return icon;
}

function createChannelAvatar(name, platform, avatarUrl) {
    const avatar = document.createElement("span");
    avatar.className = "channel-avatar";
    avatar.textContent = name.trim().charAt(0).toUpperCase() || "?";
    if (avatarUrl) {
        const image = document.createElement("img");
        image.className = "streamer-avatar";
        image.alt = "";
        image.addEventListener("error", () => image.remove());
        image.src = avatarUrl;
        avatar.append(image);
    }
    if (platform) {
        const badge = document.createElement("span");
        badge.className = `channel-platform-badge platform-badge-${platform}`;
        badge.setAttribute("aria-hidden", "true");
        const icon = platform === "kick" ? createKickIcon() : document.createElement("i");
        if (platform !== "kick") {
            icon.className = {
                youtube: "fa-brands fa-youtube",
                tiktok: "fa-brands fa-tiktok",
                twitch: "fa-brands fa-twitch",
                instagram: "fa-brands fa-instagram",
                ig: "fa-brands fa-instagram",
            }[platform] || "fa-solid fa-globe";
        }
        badge.append(icon);
        avatar.append(badge);
    }
    return avatar;
}

function renderRecentChannels() {
    const container = document.querySelector("#channel-chips");
    container.replaceChildren();
    if (!state.recentChannels.length) {
        const empty = document.createElement("p");
        empty.className = "muted-copy";
        empty.textContent = "Suas buscas recentes aparecerão aqui.";
        container.append(empty);
        return;
    }
    for (const channel of state.recentChannels) {
        const name = channel.channel_name || channel.channel_handle || channel.channel_url || "Canal";
        const chip = document.createElement("div");
        chip.className = "channel-chip";
        const selected = channel.id === state.activeChannelId;
        chip.classList.toggle("is-selected", selected);
        const button = document.createElement("button");
        button.type = "button";
        button.className = "channel-chip-select";
        button.title = `${platformLabel(channel.platform)} · ${name}`;
        button.setAttribute("aria-label", `${platformLabel(channel.platform)} · ${name}`);
        button.setAttribute("aria-pressed", String(selected));
        const avatar = createChannelAvatar(name, channel.platform, channel.avatar_url);
        const label = document.createElement("span");
        label.className = "channel-name";
        label.textContent = name;
        button.append(avatar, label);
        button.addEventListener("click", () => {
            const query = channel.channel_url || channel.channel_handle;
            document.querySelector("#search-query").value = query;
            if (query && query.trim()) {
                void searchContent(query.trim(), channel.platform === "instagram" ? "instagram" : undefined);
            }
        });
        const remove = document.createElement("button");
        remove.type = "button";
        remove.className = "channel-chip-remove";
        remove.setAttribute("aria-label", `Remover ${name} dos canais pesquisados`);
        remove.title = "Remover canal";
        remove.textContent = "×";
        remove.addEventListener("click", (event) => {
            event.stopPropagation();
            void confirmRecentChannelRemoval(channel);
        });
        chip.append(button, remove);
        container.append(chip);
    }
}

function setChannelRemovalCount(count) {
    channelToRemove.clipsCount = count;
    const warning = document.querySelector("#channel-delete-warning");
    warning.hidden = count === 0;
    warning.textContent = count
        ? `Existem ${count} clipe(s) vinculado(s). Os clipes, seus arquivos locais e suas publicações associadas serão apagados permanentemente. Arquivos compartilhados com outros clipes serão preservados.`
        : "";
    document.querySelector("#channel-delete-confirm").textContent =
        count ? "Apagar clipes e remover canal" : "Remover canal";
}

async function confirmRecentChannelRemoval(channel) {
    const modal = document.querySelector("#channel-delete-modal");
    if (modal.open || channelRemovalBusy || pendingChannelDeletions.has(channel.id)) return;
    const selection = { channel, clipsCount: 0 };
    channelToRemove = selection;
    const name = channel.channel_name || channel.channel_handle || channel.channel_url || "Canal";
    document.querySelector("#channel-delete-description").textContent =
        `Tem certeza de que deseja remover o canal ${name}?`;
    document.querySelector("#channel-delete-warning").hidden = true;
    const feedback = document.querySelector("#channel-delete-feedback");
    feedback.className = "inline-feedback";
    feedback.textContent = "Consultando clipes vinculados…";
    const confirm = document.querySelector("#channel-delete-confirm");
    confirm.disabled = true;
    modal.showModal();
    document.querySelector("#channel-delete-cancel").focus();
    try {
        const data = await requestJson("/api/studio/channels");
        if (channelToRemove !== selection || !modal.open) return;
        const current = data.channels.find((item) => item.id === channel.id);
        if (!current) throw new Error("Canal não encontrado.");
        if (!Number.isInteger(current.clips_count) || current.clips_count < 0) {
            throw new Error("Quantidade de clipes inválida.");
        }
        setChannelRemovalCount(current.clips_count);
        feedback.textContent = "";
        confirm.disabled = false;
    } catch (error) {
        if (channelToRemove !== selection || !modal.open) return;
        feedback.className = "inline-feedback is-error";
        feedback.textContent = error.message || "Não foi possível consultar os clipes vinculados.";
    }
}

async function removeRecentChannel() {
    const selection = channelToRemove;
    if (!selection || channelRemovalBusy) return;
    const { channel, clipsCount } = selection;
    const activeContext = state.activeContext;
    const modal = document.querySelector("#channel-delete-modal");
    const confirm = document.querySelector("#channel-delete-confirm");
    const cancel = document.querySelector("#channel-delete-cancel");
    const feedback = document.querySelector("#channel-delete-feedback");
    channelRemovalBusy = true;
    confirm.disabled = true;
    cancel.disabled = true;
    feedback.className = "inline-feedback";
    feedback.textContent = "Removendo canal…";
    pendingChannelDeletions.add(channel.id);
    recentChannelsRevision += 1;
    try {
        const suffix = clipsCount ? "?delete_clips=true" : "";
        const response = await fetch(`/api/studio/channels/${channel.id}${suffix}`, { method: "DELETE" });
        const result = await response.json();
        if (response.status === 409 && result.status === "blocked" && result.reason === "has_clips") {
            setChannelRemovalCount(result.clips_count);
            feedback.textContent = "A quantidade de clipes mudou. Confirme a exclusão permanente.";
            return;
        }
        if (!response.ok || result.ok !== true) {
            throw new Error(result.error?.message || "Não foi possível remover o canal.");
        }
        state.recentChannels = state.recentChannels.filter((item) => item.id !== channel.id);
        renderRecentChannels();
        if (state.activeChannelId === channel.id && state.activeContext === activeContext) {
            state.activeChannelId = null;
            void gameplayCapture.activate(null);
            document.querySelector("#create-clip-button").disabled = true;
        }
        const deletedIds = new Set((result.deleted_clip_ids || []).map(String));
        deletedIds.forEach((id) => selectedClipIds.delete(id));
        if (deletedIds.has(selectedEditorClipId)) {
            selectedEditorClipId = null;
            document.querySelector("#editor-clip-analysis").hidden = true;
        }
        clipNotifications.forget(deletedIds);
        if (openDetailClip && deletedIds.has(String(openDetailClip.id))) closeClipDetails();
        updateBatchControls();
        modal.close();
        await refreshClipViews();
        if (deletedIds.size) await refreshPublications();
        if (result.cleanup_warning) showToast(result.cleanup_warning, "error");
        else showToast("Canal removido.");
    } catch (error) {
        feedback.className = "inline-feedback is-error";
        feedback.textContent = error.message || "Não foi possível remover o canal.";
    } finally {
        pendingChannelDeletions.delete(channel.id);
        channelRemovalBusy = false;
        confirm.disabled = false;
        cancel.disabled = false;
    }
}

async function searchContent(query, platform) {
    if (streamMutation) return;
    streamMutation = true;
    streamStatusRevision += 1;
    const feedback = document.querySelector("#search-feedback");
    const recent = document.querySelector("#instagram-recent");
    recent.replaceChildren();
    recent.hidden = true;
    feedback.className = "inline-feedback";
    feedback.textContent = "Resolvendo canal e fonte de mídia…";
    const platformBadge = document.querySelector("#search-platform-badge");
    platformBadge.hidden = true;
    platformBadge.className = "search-platform-badge";
    const submitButton = document.querySelector("#search-submit");
    submitButton.disabled = true;
    try {
        const data = await requestJson("/api/studio/search", {
            method: "POST",
            body: JSON.stringify({ query, platform }),
        });
        if (data.context.is_live) {
            state.viewingExternal = false;
        } else {
            state.viewingExternal = true;
            let slot = document.getElementById("player-slot-external");
            if (!slot) {
                slot = document.createElement("div");
                slot.id = "player-slot-external";
                slot.className = "player-slot";
                document.querySelector("#studio-player-container").append(slot);
            }
            PlayerAdapter.mount(data.context, slot);
            activateContent(data.context, data.channel_id, data.chunks || []);
        }
        await refreshStreamStatus(true);
        const platformBadges = {
            youtube: ["YT", "is-youtube"],
            tiktok: ["TT", "is-tiktok"],
            twitch: ["TW", "is-twitch"],
            instagram: ["IG", "is-instagram"],
            ig: ["IG", "is-instagram"],
            kick: ["", "is-kick"],
        };
        const [badgeText, badgeClass] = platformBadges[data.context.platform] || ["", ""];
        platformBadge.textContent = badgeText;
        platformBadge.classList.add(badgeClass);
        if (data.context.platform === "instagram" || data.context.platform === "ig") {
            const icon = document.createElement("i");
            icon.className = "fa-brands fa-instagram";
            icon.setAttribute("aria-hidden", "true");
            platformBadge.replaceChildren(icon);
            platformBadge.setAttribute("aria-label", "Instagram");
        } else if (data.context.platform === "kick") {
            platformBadge.append(createKickIcon());
            platformBadge.setAttribute("aria-label", "Kick");
        } else {
            platformBadge.removeAttribute("aria-label");
        }
        platformBadge.hidden = !badgeText && data.context.platform !== "kick";
        feedback.textContent = data.context.is_live
            ? "Transmissão ativa carregada."
            : data.context.content_type === "vod"
                ? "Vídeo carregado. Defina um intervalo para gerar o corte."
                : "Canal localizado; nenhuma transmissão ativa no momento.";
        feedback.classList.add("is-success");
        if (data.context.platform === "instagram" && data.context.content_type === "channel") {
            try {
                const list = await requestJson(`/api/studio/instagram/videos?query=${encodeURIComponent(query)}`);
                for (const video of list.videos) {
                    const button = document.createElement("button");
                    button.type = "button";
                    button.className = "secondary-button";
                    button.textContent = video.title;
                    button.addEventListener("click", () => {
                        document.querySelector("#search-query").value = video.url;
                        void searchContent(video.url);
                    });
                    recent.append(button);
                }
                recent.hidden = !list.videos.length;
            } catch (error) {
                feedback.textContent = `Canal localizado; não foi possível listar vídeos: ${error.message}`;
            }
        }
        recentChannelsRevision += 1;
        state.recentChannels = data.channels.filter((channel) => !pendingChannelDeletions.has(channel.id));
        renderRecentChannels();
    } catch (error) {
        feedback.textContent = error.message;
        feedback.classList.add("is-error");
    } finally {
        submitButton.disabled = false;
        streamMutation = false;
    }
}

function formatClipDate(value, full = false) {
    const match = typeof value === "string" && value.match(/^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/);
    if (!match) return "Data indisponível";
    return full ? `${match[3]}/${match[2]}/${match[1]} ${match[4]}:${match[5]}`
        : `${match[3]}/${match[2]} · ${match[4]}:${match[5]}`;
}

function createViralBadge(clip) {
    const badge = document.createElement("span");
    const score = Number(clip.viral_score);
    const valid = clip.viral_score != null && Number.isFinite(score) && score >= 0 && score <= 10;
    badge.className = `clip-viral-badge${valid && score >= 7 ? " is-high" : ""}`;
    badge.title = "Estimativa heurística baseada nos sinais disponíveis; não garante viralização.";
    badge.setAttribute("aria-label", valid ? `Nota viral da IA: ${score.toFixed(1)} de 10` : "Nota viral indisponível");
    const icon = document.createElement("i");
    icon.className = "fa-solid fa-fire";
    icon.setAttribute("aria-hidden", "true");
    badge.append(icon, document.createTextNode(valid ? ` ${score.toFixed(1)}/10` : " —"));
    return badge;
}

function monitorGameplayRender(clip) {
    const id = String(clip.id);
    if (!["queued", "rendering"].includes(clip.gameplay_render_status) || monitoredGameplayRenders.has(id)) return;
    monitoredGameplayRenders.add(id);
    const started = Date.now();
    const poll = async () => {
        try {
            const data = await requestJson(`/api/clips/${encodeURIComponent(id)}/gameplay-status`);
            const current = data.clip;
            if (["queued", "rendering"].includes(current.gameplay_render_status) && Date.now() - started < 900000) {
                window.setTimeout(poll, 3000);
                return;
            }
            monitoredGameplayRenders.delete(id);
            if (current.gameplay_render_status === "failed") {
                showToast(`Falha na composição: ${current.gameplay_render_error || "erro desconhecido"}`, "error");
            } else if (current.gameplay_render_status === "done") {
                showToast("Composição Gameplay concluída.");
            } else {
                showToast("A composição continua em andamento.", "info");
            }
            await refreshClipViews();
        } catch (error) {
            monitoredGameplayRenders.delete(id);
            showToast(`Não foi possível acompanhar a composição: ${error.message}`, "error");
        }
    };
    window.setTimeout(poll, 3000);
}

function createClipCard(clip, viewStatus) {
    monitorGameplayRender(clip);
    const card = document.createElement("article");
    card.className = "clip-card";
    card.dataset.clipId = String(clip.id);
    if (viewStatus === "edited") {
        card.classList.toggle("is-editor-selected", String(clip.id) === selectedEditorClipId);
        card.tabIndex = 0;
        card.setAttribute("aria-label", `Editar ${clip.title || "clipe"}`);
        const open = () => openClipInEditor(clip);
        card.addEventListener("click", (event) => {
            if (!event.target.closest("button, input")) open();
        });
        card.addEventListener("keydown", (event) => {
            if (event.target === card && (event.key === "Enter" || event.key === " ")) {
                event.preventDefault();
                open();
            }
        });
    }
    if (viewStatus === "captured") {
        const checkbox = document.createElement("input");
        checkbox.type = "checkbox";
        checkbox.className = "clip-select";
        checkbox.dataset.clipId = String(clip.id);
        checkbox.checked = selectedClipIds.has(String(clip.id));
        checkbox.setAttribute("aria-label", `Selecionar ${clip.title || "clipe"} para análise`);
        checkbox.addEventListener("change", () => {
            if (checkbox.checked) selectedClipIds.add(String(clip.id));
            else selectedClipIds.delete(String(clip.id));
            updateBatchControls();
        });
        card.append(checkbox);
    }
    const media = document.createElement("div");
    media.className = "clip-card-media";
    if (clip.file_url) {
        const video = document.createElement("video");
        video.preload = "metadata";
        video.playsInline = true;
        video.src = clip.file_url;
        if (clip.thumbnail_url) video.poster = clip.thumbnail_url;
        media.append(video);
    } else if (clip.thumbnail_url) {
        const image = document.createElement("img");
        image.src = clip.thumbnail_url;
        image.alt = `Thumbnail de ${clip.title}`;
        media.append(image);
    } else {
        const placeholder = document.createElement("span");
        placeholder.className = "media-placeholder";
        placeholder.textContent = "Arquivo não disponível";
        media.append(placeholder);
    }

    const body = document.createElement("div");
    body.className = "clip-card-body";
    const title = document.createElement("h3");
    title.className = "clip-card-title";
    title.textContent = clip.title || "Clipe sem título";
    const meta = document.createElement("div");
    meta.className = "clip-card-meta";
    const kind = document.createElement("span");
    kind.textContent = `${clip.source_type === "live" ? "Live" : "VOD"} · ${formatTime(clip.duration_seconds)}`;
    const status = document.createElement("span");
    status.textContent = clip.status === "published"
        ? "Publicado"
        : clip.status === "edited" ? "Editado" : "Capturado";
    const created = document.createElement("span");
    created.textContent = formatClipDate(clip.created_at);
    meta.append(kind, status, created, createViralBadge(clip));
    body.append(title);
    if (viewStatus === "captured" || viewStatus === "edited") {
        const name = clip.channel_name || clip.channel_handle || "Sem canal / Avulso";
        const creator = document.createElement("div");
        creator.className = "clip-creator";
        const streamer = document.createElement("span");
        streamer.className = "clip-streamer";
        streamer.textContent = name;
        creator.append(createChannelAvatar(name, clip.channel_platform, clip.channel_avatar), streamer);
        body.append(creator);
    }
    body.append(meta);
    if (["queued", "rendering", "failed"].includes(clip.gameplay_render_status)) {
        const progress = document.createElement("p");
        progress.className = "muted-copy";
        progress.textContent = clip.gameplay_render_status === "failed"
            ? `Falha na composição: ${clip.gameplay_render_error || "erro desconhecido"}`
            : "Composição Gameplay em andamento…";
        body.append(progress);
    }
    const actions = document.createElement("div");
    actions.className = "clip-quick-actions";
    for (const [label, icon, action, needsVideo] of [
        ["Abrir no Estúdio", "tower-broadcast", () => openClipInStudio(clip), true],
        ["Ver detalhes em Clips", "eye", () => { setView("captured"); openClipDetails(clip); }, false],
        ["Enviar para Editor", "scissors", () => openClipInEditor(clip), true],
        ["Enviar para Publicações", "paper-plane", () => void sendClipToPublications(clip), true],
        ["Excluir clipe", "trash", () => confirmClipDeletion([Number(clip.id)]), false],
    ]) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = `secondary-button clip-quick-button${icon === "trash" ? " clip-delete-button" : ""}`;
        button.title = label;
        button.setAttribute("aria-label", `${label}: ${clip.title || "clipe"}`);
        button.disabled = Boolean(needsVideo && !clip.file_url) || (icon === "trash" && (clipDeletionBusy || batchAnalysis.running || batchStartPending || pendingClipAnalyses.size > 0));
        const symbol = document.createElement("i");
        symbol.className = `fa-solid fa-${icon}`;
        symbol.setAttribute("aria-hidden", "true");
        button.append(symbol);
        button.addEventListener("click", action);
        actions.append(button);
    }
    body.append(actions);
    card.append(media, body);
    return card;
}

function videoEditorOptions(clip) {
    return {
        clipId: clip.id,
        title: clip.title,
        mediaUrl: clip.file_url,
        originalMediaUrl: clip.media?.original_video || clip.file_url,
        thumbnailUrl: clip.thumbnail_url,
        durationSeconds: clip.duration_seconds,
        gameplaySplitRatio: clip.media?.frame_areas?.split_ratio ?? 1 / 3,
        analysisPanel: createClipAnalysisPanel(clip, { allowTrim: false }),
        onLayoutSaved: (layout) => {
            if (clip.media) {
                clip.media.gameplay_crop = layout.gameplay_crop;
                clip.media.facecam_crop = layout.facecam_crop;
            }
        },
        onSaved: (saved) => {
            if (saved?.media_url && clip.media) clip.media.edited_video = saved.media_url;
            showToast("Vídeo editado salvo.");
            void refreshClipViews();
        },
    };
}

function openClipInEditor(clip, { applyTrim = false } = {}) {
    if (!requireFeature("editor")) return;
    if (!clip.file_url) {
        showToast("Este clipe não possui vídeo disponível para edição.", "error");
        return;
    }
    let filtersChanged = false;
    if (clipPreferences.channel && clipPreferences.channel !== String(clip.channel_id)) {
        clipPreferences.channel = "";
        filtersChanged = true;
    }
    if (clipPreferences.platform && clipPreferences.platform !== clip.channel_platform) {
        clipPreferences.platform = "";
        filtersChanged = true;
    }
    if (!matchesClipFilters(clip, clipPreferences)) {
        Object.assign(clipPreferences, { score: "all", date: "", specificDate: "", streamer: "" });
        filtersChanged = true;
    }
    state.clipChannelFilters.captured = clipPreferences.channel;
    state.clipChannelFilters.edited = clipPreferences.channel;
    state.clipPlatformFilters.captured = clipPreferences.platform;
    state.clipPlatformFilters.edited = clipPreferences.platform;
    saveClipPreferences(clipPreferences);
    updateClipPreferenceControls();
    void loadClipLibrary("captured", clipPreferences.platform);
    if (filtersChanged) showToast("Filtros incompatíveis foram limpos para mostrar o clipe no Editor.", "info");
    selectedEditorClipId = String(clip.id);
    const analysisPanel = document.querySelector("#editor-clip-analysis");
    analysisPanel.replaceChildren(createClipAnalysisPanel(clip));
    analysisPanel.hidden = !clip.score_breakdown;
    setView("edited");
    document.querySelectorAll("#edited-clips-groups .clip-card").forEach((card) => {
        card.classList.toggle("is-editor-selected", card.dataset.clipId === selectedEditorClipId);
    });
    const options = videoEditorOptions(clip);
    if (applyTrim) {
        options.mediaUrl = clip.media.original_video;
        options.startSec = Number(clip.suggested_trim_start);
        options.endSec = Number(clip.suggested_trim_end);
        options.useTrimEditor = true;
    }
    void editorRegistry.open("video", options).catch((error) => showToast(error.message, "error"));
}

function openClipInStudio(clip) {
    if (!clip.file_url) {
        showToast("Este clipe não possui vídeo disponível.", "error");
        return;
    }
    state.viewingExternal = true;
    let slot = document.getElementById("player-slot-external");
    if (!slot) {
        slot = document.createElement("div");
        slot.id = "player-slot-external";
        slot.className = "player-slot";
        document.querySelector("#studio-player-container").append(slot);
    }
    const context = {
        platform: "local", content_type: "clip", is_live: false, title: clip.title,
        channel_name: clip.channel_name, stream_or_video_url: clip.file_url,
        thumbnail_url: clip.thumbnail_url, duration_seconds: clip.duration_seconds,
    };
    PlayerAdapter.mount(context, slot);
    activateContent(context, clip.channel_id);
    document.querySelector("#source-description").textContent = `${clip.channel_name || "Sem canal / Avulso"} · Clipe`;
    document.querySelector("#live-pill").textContent = "CLIPE";
    renderStreamPlayers();
    renderStreamChips();
    setView("studio");
}

function openClipDetails(clip) {
    const modal = document.querySelector("#clip-details-modal");
    modal.dataset.clipId = String(clip.id);
    openDetailClip = clip;
    renderClipDetails(clip);
    if (!modal.open) modal.showModal();
    document.querySelector("#clip-details-close").focus();
}

function closeClipDetails() {
    const modal = document.querySelector("#clip-details-modal");
    if (modal.open) modal.close();
}

function createClipAnalysisPanel(clip, { allowTrim = true } = {}) {
    const panel = document.createElement("section");
    panel.className = "clip-analysis-panel";
    if (!clip.score_breakdown) return panel;
    const category = document.createElement("span");
    category.className = "clip-analysis-category";
    category.textContent = clip.score_breakdown.category || "Destaque Geral";
    const summary = document.createElement("p");
    summary.textContent = clip.analysis_summary || "";
    panel.append(category, summary);
    for (const [key, label] of [
        ["audio_score", "Áudio / Energia"], ["semantic_score", "Gancho & Ritmo"],
        ["visual_score", "Visual"], ["chat_score", "Chat"],
    ]) {
        const row = document.createElement("div");
        row.className = "clip-analysis-score";
        const name = document.createElement("span");
        name.textContent = label;
        const score = clip.score_breakdown[key];
        const value = document.createElement("span");
        value.textContent = typeof score === "number" ? `${score.toFixed(1)} / 10` : "Indisponível";
        const bar = document.createElement("progress");
        bar.max = 10;
        bar.value = typeof score === "number" ? score : 0;
        bar.setAttribute("aria-label", label);
        row.append(name, bar, value);
        panel.append(row);
    }
    if (clip.suggested_title) {
        const title = document.createElement("p");
        const heading = document.createElement("strong");
        heading.textContent = "Título Viral Sugerido: ";
        title.append(heading, document.createTextNode(clip.suggested_title));
        const copy = document.createElement("button");
        copy.type = "button";
        copy.className = "text-button";
        copy.textContent = "Copiar título";
        copy.addEventListener("click", async () => {
            try {
                await navigator.clipboard.writeText(clip.suggested_title);
                showToast("Título copiado.");
            } catch (error) {
                showToast(`Não foi possível copiar o título: ${error.message}`, "error");
            }
        });
        panel.append(title, copy);
    }
    const start = clip.suggested_trim_start;
    const end = clip.suggested_trim_end;
    const duration = Number(clip.duration_seconds);
    if (typeof start === "number" && typeof end === "number" && end > start
        && (start > 0 || end < duration - 0.05)) {
        const hint = document.createElement("p");
        hint.textContent = `Sugestão de corte: iniciar em ${start.toFixed(1)}s e encerrar em ${end.toFixed(1)}s.`;
        const edit = document.createElement("button");
        edit.type = "button";
        edit.className = "secondary-button";
        edit.textContent = "Abrir no Editor com este corte";
        edit.disabled = !clip.media?.original_video;
        edit.addEventListener("click", () => {
            closeClipDetails();
            openClipInEditor(clip, { applyTrim: true });
        });
        panel.append(hint);
        if (allowTrim) panel.append(edit);
    }
    return panel;
}

function renderClipDetails(clip) {
    const header = document.querySelector("#clip-details-metadata");
    const created = document.createElement("span");
    created.textContent = `Criado em ${formatClipDate(clip.created_at, true)}`;
    header.replaceChildren(createViralBadge(clip), created);
    const content = document.querySelector("#clip-details-content");
    const media = document.createElement("div");
    media.className = "clip-details-preview";
    const player = document.createElement("video");
    player.controls = true;
    player.playsInline = true;
    player.preload = "metadata";
    if (clip.thumbnail_url) player.poster = clip.thumbnail_url;
    const original = clip.media?.original_video;
    const edited = clip.media?.edited_video;
    const initialUrl = edited || original || clip.file_url;
    if (initialUrl) player.src = initialUrl;
    media.append(player);
    if (original && edited) {
        const switcher = document.createElement("div");
        switcher.className = "clip-video-switch";
        for (const [label, url] of [["Vídeo Original", original], ["Vídeo Editado", edited]]) {
            const button = document.createElement("button");
            button.type = "button";
            button.className = "secondary-button";
            button.textContent = label;
            button.setAttribute("aria-pressed", String(url === initialUrl));
            button.addEventListener("click", () => {
                if (player.getAttribute("src") !== url) {
                    player.pause();
                    player.src = url;
                    player.load();
                }
                switcher.querySelectorAll("button").forEach((item) => item.setAttribute("aria-pressed", String(item === button)));
            });
            switcher.append(button);
        }
        media.append(switcher);
    } else if (!initialUrl) {
        const unavailable = document.createElement("p");
        unavailable.className = "muted-copy";
        unavailable.textContent = "Vídeo indisponível.";
        media.append(unavailable);
    }

    const details = document.createElement("div");
    details.className = "clip-details-info";
    const title = document.createElement("h3");
    title.textContent = clip.title || "Clipe sem título";
    details.append(title);
    details.append(createClipAnalysisPanel(clip));
    for (const [label, value] of [
        ["Resumo da IA", clip.ai_summary || "Resumo indisponível."],
        ["Descrição", clip.description || "Descrição indisponível."],
    ]) {
        const heading = document.createElement("strong");
        heading.textContent = label;
        const text = document.createElement("p");
        text.textContent = value;
        details.append(heading, text);
    }
    const tagsHeading = document.createElement("strong");
    tagsHeading.textContent = "Hashtags";
    const tags = document.createElement("p");
    tags.textContent = clip.hashtags?.length ? clip.hashtags.join(" ") : "Nenhuma hashtag disponível.";
    details.append(tagsHeading, tags);
    if (clip.hashtags?.length) {
        const copy = document.createElement("button");
        copy.type = "button";
        copy.className = "text-button";
        copy.textContent = "Copiar hashtags";
        copy.addEventListener("click", async () => {
            try {
                await navigator.clipboard.writeText(clip.hashtags.join(" "));
                showToast("Hashtags copiadas.");
            } catch (error) {
                showToast(`Não foi possível copiar as hashtags: ${error.message}`, "error");
            }
        });
        details.append(copy);
    }
    for (const [label, url] of [
        ["Vídeo Original", clip.media?.original_video],
        ["Vídeo Editado", clip.media?.edited_video],
    ]) {
        const line = document.createElement("p");
        line.className = "clip-media-status";
        if (url) {
            const link = document.createElement("a");
            link.href = url;
            link.target = "_blank";
            link.rel = "noopener noreferrer";
            link.textContent = `${label}: disponível`;
            line.append(link);
        } else {
            line.textContent = `${label}: indisponível`;
        }
        details.append(line);
    }
    content.replaceChildren(media, details);

    {
        const actions = document.createElement("div");
        actions.className = "clip-card-actions";
        const analyze = document.createElement("button");
        analyze.type = "button";
        analyze.className = "analyze-clip-button";
        analyze.innerHTML = '<i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> <span>Analisar Clipe</span>';
        const id = String(clip.id);
        analyze.disabled = !clip.media?.original_video || pendingClipAnalyses.size > 0
            || batchAnalysis.running || batchStartPending;
        if (pendingClipAnalyses.has(id)) analyze.querySelector("span").textContent = "Analisando...";
        analyze.addEventListener("click", async () => {
            if (pendingClipAnalyses.has(id)) return;
            pendingClipAnalyses.add(id);
            updateBatchControls();
            analyze.disabled = true;
            analyze.querySelector("span").textContent = "Analisando...";
            try {
                const data = await requestJson(`/api/clips/${encodeURIComponent(id)}/analyze`, { method: "POST" });
                Object.assign(clip, data.clip);
                if (data.warnings?.length) showToast(data.warnings.join(" "), "info");
                else showToast("Clipe analisado com sucesso.");
                await refreshClipViews();
            } catch (error) {
                showToast(error.message || "Não foi possível analisar o clipe.", "error");
            } finally {
                pendingClipAnalyses.delete(id);
                updateBatchControls();
                const modal = document.querySelector("#clip-details-modal");
                if (modal.open && modal.dataset.clipId === id) renderClipDetails(clip);
            }
        });
        const editVideo = document.createElement("button");
        editVideo.type = "button";
        editVideo.textContent = "Editar vídeo";
        editVideo.disabled = !clip.file_url;
        editVideo.addEventListener("click", () => {
            if (!requireFeature("editor")) return;
            const options = videoEditorOptions(clip);
            closeClipDetails();
            const overlay = document.createElement("div");
            overlay.className = "editor-overlay";
            overlay.innerHTML = `
                <section class="video-mode-modal" role="dialog" aria-modal="true" aria-labelledby="video-mode-title">
                    <h2 id="video-mode-title">Como deseja editar?</h2>
                    <button class="primary-button" type="button" data-direct>Edição Direta (Padrão)</button>
                    <button class="secondary-button" type="button" data-gameplay>Modo Gameplay (Câmera + Jogo)</button>
                    <button class="text-button" type="button" data-cancel>Cancelar</button>
                </section>`;
            const close = () => {
                document.removeEventListener("keydown", onKeyDown);
                overlay.remove();
            };
            const onKeyDown = (event) => { if (event.key === "Escape") close(); };
            document.addEventListener("keydown", onKeyDown);
            overlay.querySelector("[data-cancel]").addEventListener("click", close);
            overlay.addEventListener("click", (event) => { if (event.target === overlay) close(); });
            overlay.querySelector("[data-direct]").addEventListener("click", () => {
                close();
                void editorRegistry.open("video", options).catch((error) => showToast(error.message, "error"));
            });
            overlay.querySelector("[data-gameplay]").addEventListener("click", () => {
                close();
                try {
                    gameplayPreEditor.open({
                        clipId: clip.id, mediaUrl: options.originalMediaUrl,
                        gameplayCrop: clip.media?.gameplay_crop, facecamCrop: clip.media?.facecam_crop,
                        splitRatio: options.gameplaySplitRatio,
                        onConfirm: async (layout) => {
                            options.onLayoutSaved(layout);
                            await editorRegistry.open("video", {
                                ...options, mediaUrl: options.originalMediaUrl, gameplayLayout: layout,
                            });
                        },
                    });
                } catch (error) {
                    showToast(error.message, "error");
                }
            });
            document.querySelector("#editor-modal-root").append(overlay);
            overlay.querySelector("[data-direct]").focus();
        });
        const composeGameplay = document.createElement("button");
        composeGameplay.type = "button";
        composeGameplay.textContent = "Ajustar e gerar Gameplay";
        composeGameplay.disabled = !clip.media?.original_video;
        composeGameplay.addEventListener("click", () => {
            if (!requireFeature("editor")) return;
            closeClipDetails();
            try {
                gameplayPreEditor.open({
                    clipId: clip.id, mediaUrl: clip.media.original_video,
                    gameplayCrop: clip.media.gameplay_crop, facecamCrop: clip.media.facecam_crop,
                    splitRatio: clip.media.frame_areas?.split_ratio ?? 0.35,
                    onConfirm: async (layout) => {
                        await requestJson(`/api/clips/${encodeURIComponent(clip.id)}/compose-gameplay`, {
                            method: "POST",
                            body: JSON.stringify({
                                cam_rect: layout.facecam_crop,
                                gameplay_rect: layout.gameplay_crop,
                                split_ratio: clip.media.frame_areas?.split_ratio ?? 0.35,
                            }),
                        });
                        showToast("Composição Gameplay salva.");
                        await refreshClipViews();
                    },
                });
            } catch (error) {
                showToast(error.message, "error");
            }
        });
        const autoEdit = document.createElement("button");
        autoEdit.type = "button";
        autoEdit.className = "auto-edit-clip-button";
        autoEdit.dataset.autoEditClip = String(clip.id);
        autoEdit.innerHTML = '<i class="fa-solid fa-wand-magic-sparkles" aria-hidden="true"></i> <span>Auto-Editar IA</span>';
        autoEdit.disabled = !clip.file_url || pendingAutoEdits.has(String(clip.id));
        if (pendingAutoEdits.has(String(clip.id))) autoEdit.querySelector("span").textContent = "Autoeditando…";
        autoEdit.addEventListener("click", async () => {
            if (!requireFeature("editor")) return;
            const id = String(clip.id);
            if (pendingAutoEdits.has(id)) return;
            pendingAutoEdits.add(id);
            const buttons = () => [...document.querySelectorAll("[data-auto-edit-clip]")]
                .filter((button) => button.dataset.autoEditClip === id);
            buttons().forEach((button) => {
                button.disabled = true;
                button.querySelector("span").textContent = "Autoeditando…";
            });
            try {
                const data = await requestJson(`/api/clips/${encodeURIComponent(id)}/auto-edit`, {
                    method: "POST", headers: { "Content-Type": "application/json" }, body: "{}",
                });
                showToast("Clipe auto-editado com sucesso!");
                if (data.clip.auto_edit_warnings?.length) showToast(data.clip.auto_edit_warnings.join(" "), "info");
                Object.assign(clip, data.clip);
                await refreshClipViews();
            } catch (error) {
                showToast(error.message || "Não foi possível autoeditar o clipe.", "error");
            } finally {
                pendingAutoEdits.delete(id);
                buttons().forEach((button) => {
                    button.disabled = false;
                    button.querySelector("span").textContent = "Auto-Editar IA";
                });
                const modal = document.querySelector("#clip-details-modal");
                if (modal.open && modal.dataset.clipId === id) renderClipDetails(clip);
            }
        });
        const editImage = document.createElement("button");
        editImage.type = "button";
        editImage.textContent = clip.file_url ? "Editar Thumbnail (com Frame)" : "Editar thumbnail";
        editImage.disabled = !clip.file_url && !clip.thumbnail_url;
        const openImageEditor = async (blank) => {
            if (!requireFeature("editor")) return;
            try {
                const player = media.querySelector("video");
                const imageUrl = blank ? null : clip.file_url
                    ? await captureVideoFrame(player?.getAttribute("src") || clip.file_url, player)
                    : clip.thumbnail_url;
                player?.pause();
                closeClipDetails();
                await editorRegistry.open(blank ? "konva" : "image", {
                    clipId: clip.id,
                    imageUrl,
                    blank,
                    mediaUrl: player?.getAttribute("src") || clip.file_url,
                    currentTime: player?.currentTime,
                    channelId: clip.channel_id,
                    title: clip.title,
                    platform: clip.platform,
                    onSaved: (saved) => {
                        if (saved?.media_url) {
                            clip.thumbnail_url = saved.media_url;
                            if (clip.media) clip.media.cover_image = saved.media_url;
                            const video = media.querySelector("video");
                            if (video) video.poster = saved.media_url;
                        }
                        showToast("Thumbnail salva.");
                        void refreshClipViews();
                    },
                });
            } catch (error) {
                showToast(error.message, "error");
            }
        };
        editImage.addEventListener("click", () => void openImageEditor(false));
        const blankCover = document.createElement("button");
        blankCover.type = "button";
        blankCover.textContent = "Criar Capa em Branco";
        blankCover.addEventListener("click", () => void openImageEditor(true));
        actions.append(analyze, editVideo, composeGameplay, autoEdit, editImage, blankCover);
        const sendButton = document.createElement("button");
        sendButton.type = "button";
        sendButton.className = "publish-clip-button";
        sendButton.textContent = "Enviar para Publicações";
        sendButton.disabled = !clip.file_url;
        sendButton.addEventListener("click", () => {
            closeClipDetails();
            void sendClipToPublications(clip);
        });
        actions.append(sendButton);
        details.append(actions);
    }
}

function updateClipCarouselControls(carousel) {
    const { container, clips } = carousel;
    if (carousel.wrapper.dataset.clipsLayout === "grid" || carousel.wrapper.dataset.clipsLayout === "list") {
        carousel.viewport.classList.remove("has-previous", "has-next");
        return;
    }
    const maxScroll = Math.max(0, container.scrollWidth - container.clientWidth);
    const card = container.querySelector(".clip-card");
    const step = card ? card.getBoundingClientRect().width + parseFloat(getComputedStyle(container).columnGap) : 0;
    const pages = step && maxScroll > 1 ? Math.ceil((maxScroll - 1) / step) + 1 : 1;
    const position = maxScroll > 1 && maxScroll - container.scrollLeft <= 1
        ? pages : step ? Math.min(pages, Math.round(container.scrollLeft / step) + 1) : 1;
    const start = Math.floor((position - 1) / 5) * 5;
    carousel.previous.disabled = start === 0 || !container.clientWidth;
    carousel.next.disabled = start + 5 >= pages || !container.clientWidth;
    carousel.viewport.classList.toggle("has-previous", container.scrollLeft > 1);
    carousel.viewport.classList.toggle("has-next", maxScroll - container.scrollLeft > 1);
    carousel.indicator.hidden = clips.length === 0;
    const windowKey = `${start}:${pages}`;
    if (carousel.indicator.dataset.windowKey !== windowKey) {
        carousel.indicator.replaceChildren();
        carousel.indicator.dataset.windowKey = windowKey;
        for (let index = start; index < Math.min(start + 5, pages); index += 1) {
            const tab = document.createElement("button");
            tab.type = "button";
            tab.className = "carousel-tab";
            tab.textContent = String(index + 1);
            tab.setAttribute("aria-label", `Página ${index + 1} de ${pages}`);
            tab.setAttribute("aria-controls", container.id);
            tab.addEventListener("click", () => scrollClipCarouselTo(carousel, index));
            carousel.indicator.append(tab);
        }
    }
    [...carousel.indicator.children].forEach((tab, index) => {
        const active = start + index + 1 === position;
        tab.classList.toggle("is-active", active);
        if (active) tab.setAttribute("aria-current", "page");
        else tab.removeAttribute("aria-current");
    });
}

function scrollClipCarouselTo(carousel, index) {
    const card = carousel.container.querySelector(".clip-card");
    if (!card) return;
    const gap = parseFloat(getComputedStyle(carousel.container).columnGap);
    carousel.container.scrollTo({
        left: index * (card.getBoundingClientRect().width + gap),
        behavior: "auto",
    });
    updateClipCarouselControls(carousel);
}

function scrollClipCarousel(carousel, direction) {
    const active = carousel.indicator.querySelector('[aria-current="page"]');
    if (!active) return;
    const start = Math.floor((Number(active.textContent) - 1) / 5) * 5;
    scrollClipCarouselTo(carousel, Math.max(0, start + direction * 5));
}

function registerClipCarousel(wrapper) {
    const container = wrapper.querySelector(".clip-grid");
    const carousel = {
        wrapper,
        container,
        viewport: wrapper.querySelector(".clip-carousel-viewport"),
        previous: wrapper.querySelector(".carousel-previous"),
        next: wrapper.querySelector(".carousel-next"),
        indicator: wrapper.querySelector(".carousel-page"),
        clips: [],
        renderKey: null,
    };
    clipCarousels.set(container.id, carousel);
    carousel.previous.addEventListener("click", () => scrollClipCarousel(carousel, -1));
    carousel.next.addEventListener("click", () => scrollClipCarousel(carousel, 1));
    container.addEventListener("scroll", () => updateClipCarouselControls(carousel), { passive: true });
    clipCarouselObserver.observe(container);
}

function initializeClipCarousels() {
    clipCarouselObserver = new ResizeObserver((entries) => {
        entries.forEach((entry) => {
            const carousel = clipCarousels.get(entry.target.id);
            if (carousel) updateClipCarouselControls(carousel);
        });
    });
    document.querySelectorAll("[data-clip-carousel]").forEach(registerClipCarousel);
}

function renderClipList(container, clips, emptyMessage, isError = false, status = "") {
    const carousel = clipCarousels.get(container.id);
    carousel.clips = clips;
    const key = JSON.stringify([clips, emptyMessage, isError]);
    if (carousel.renderKey !== key) {
        const scrollLeft = container.scrollLeft;
        carousel.renderKey = key;
        container.classList.toggle("is-empty", clips.length === 0);
        container.replaceChildren();
        if (!clips.length) {
            const empty = document.createElement("p");
            empty.className = isError ? "inline-feedback is-error" : "empty-note";
            empty.textContent = emptyMessage;
            container.append(empty);
        } else {
            for (const clip of clips) container.append(createClipCard(clip, status));
        }
        container.scrollLeft = scrollLeft;
    }
    updateClipCarouselControls(carousel);
}

async function fetchClips(parameters = "") {
    const data = await requestJson(`/api/clips${parameters}`);
    return data.clips;
}

async function loadClipLibrary(status, platform = state.clipPlatformFilters[status] || "") {
    state.clipPlatformFilters[status] = platform;
    const revision = ++clipLibraryRevisions[status];
    const container = document.querySelector(`#${status}-clips-groups`);
    try {
        const filters = new URLSearchParams();
        if (platform) filters.set("platform", platform);
        const query = filters.toString();
        const clips = await fetchClips(query ? `?${query}` : "");
        if (revision !== clipLibraryRevisions[status]) return;
        if (status === "edited" && selectedEditorClipId) {
            const selected = clips.find((clip) => String(clip.id) === selectedEditorClipId);
            if (selected) {
                const panel = document.querySelector("#editor-clip-analysis");
                panel.replaceChildren(createClipAnalysisPanel(selected));
                panel.hidden = !selected.score_breakdown;
            }
        }
        renderClipGroups(status, clips);
    } catch (error) {
        if (revision !== clipLibraryRevisions[status]) return;
        if (status === "captured") {
            visibleCapturedClips = [];
            updateBatchControls();
        }
        clearClipGroups(container);
        const message = document.createElement("p");
        message.className = "inline-feedback is-error";
        message.textContent = error.message;
        container.append(message);
    }
}

function renderLibraryChannelFilters(groups, status) {
    const container = document.querySelector(`#${status}-channel-avatars`);
    const entries = [...groups].filter(([key]) => key !== "unassigned").map(([key, clips]) => {
        const clip = clips[0];
        return [key, clip.channel_name || clip.channel_handle || "Canal", clip.channel_platform, clip.channel_avatar];
    });
    const renderKey = JSON.stringify(entries);
    if (container.dataset.renderKey !== renderKey) {
        const scrollLeft = container.scrollLeft;
        container.dataset.renderKey = renderKey;
        container.replaceChildren();
        for (const [key, name, platform, avatarUrl] of entries) {
            const chip = document.createElement("div");
            chip.className = "channel-chip";
            const button = document.createElement("button");
            button.type = "button";
            button.className = "channel-chip-select";
            button.dataset.channelKey = key;
            button.setAttribute("aria-label", `${name}${platform ? ` · ${platformLabel(platform)}` : ""}`);
            const label = document.createElement("span");
            label.className = "channel-name";
            label.textContent = name;
            button.append(createChannelAvatar(name, platform, avatarUrl), label);
            button.addEventListener("click", () => {
                clipPreferences.channel = clipPreferences.channel === key ? "" : key;
                state.clipChannelFilters.captured = clipPreferences.channel;
                state.clipChannelFilters.edited = clipPreferences.channel;
                saveClipPreferences(clipPreferences);
                refreshLibraryPreferences();
            });
            chip.append(button);
            container.append(chip);
        }
        container.scrollLeft = scrollLeft;
    }
    container.querySelectorAll(".channel-chip-select").forEach((button) => {
        const selected = button.dataset.channelKey === clipPreferences.channel;
        button.setAttribute("aria-pressed", String(selected));
        button.parentElement.classList.toggle("is-selected", selected);
    });
    updateCapturedChannelFade(container);
}

function updateCapturedChannelFade(container) {
    container.classList.toggle("has-next", container.scrollWidth - container.clientWidth - container.scrollLeft > 1);
}

function initializeChannelDrag(container) {
    let pointer = null;
    let suppressClick = false;
    container.addEventListener("pointerdown", (event) => {
        if (event.pointerType !== "mouse" || event.button !== 0) return;
        suppressClick = false;
        pointer = { id: event.pointerId, x: event.clientX, scrollLeft: container.scrollLeft, dragging: false };
    });
    container.addEventListener("pointermove", (event) => {
        if (!pointer || event.pointerId !== pointer.id) return;
        const distance = event.clientX - pointer.x;
        if (!pointer.dragging && Math.abs(distance) > 5) {
            pointer.dragging = true;
            suppressClick = true;
            container.classList.add("is-dragging");
            container.setPointerCapture(event.pointerId);
        }
        if (pointer.dragging) {
            container.scrollLeft = pointer.scrollLeft - distance;
            event.preventDefault();
        }
    });
    const finish = (event) => {
        if (!pointer || event.pointerId !== pointer.id) return;
        if (container.hasPointerCapture(event.pointerId)) container.releasePointerCapture(event.pointerId);
        container.classList.remove("is-dragging");
        pointer = null;
    };
    container.addEventListener("pointerup", finish);
    container.addEventListener("pointercancel", finish);
    container.addEventListener("dragstart", (event) => event.preventDefault());
    container.addEventListener("click", (event) => {
        if (!suppressClick || event.detail === 0) return;
        event.preventDefault();
        event.stopPropagation();
        suppressClick = false;
    }, true);
    container.addEventListener("scroll", () => updateCapturedChannelFade(container), { passive: true });
    new ResizeObserver(() => updateCapturedChannelFade(container)).observe(container);
}

function clearClipGroups(container) {
    container.querySelectorAll(".clip-grid").forEach((grid) => {
        clipCarouselObserver.unobserve(grid);
        clipCarousels.delete(grid.id);
    });
    container.replaceChildren();
}

function renderClipGroups(status, clips, emptyMessage = "", isError = false) {
    const groups = new Map();
    const ordered = [...clips].sort((a, b) => {
        const left = a.created_at || "";
        const right = b.created_at || "";
        return (left < right ? 1 : left > right ? -1 : 0) || Number(b.id) - Number(a.id);
    });
    for (const clip of ordered) {
        const key = clip.channel_id == null ? "unassigned" : String(clip.channel_id);
        if (!groups.has(key)) groups.set(key, []);
        groups.get(key).push(clip);
    }
    const isLibrary = status === "captured" || status === "edited";
    if (isLibrary) {
        const selected = state.clipChannelFilters[status];
        if (selected && !groups.has(selected)) {
            state.clipChannelFilters.captured = "";
            state.clipChannelFilters.edited = "";
            clipPreferences.channel = "";
            saveClipPreferences(clipPreferences);
        }
        renderLibraryChannelFilters(groups, status);
    }

    const container = document.querySelector(`#${status}-clips-groups`);
    const channelFilter = state.clipChannelFilters[status];
    if (isLibrary) {
        const visibleClips = filterLibraryClips(ordered, status, channelFilter, clipPreferences);
        if (status === "captured") visibleCapturedClips = visibleClips;
        let wrapper = container.querySelector(".clip-carousel");
        if (!wrapper) {
            wrapper = document.querySelector("#channel-clip-carousel-template").content.firstElementChild.cloneNode(true);
            const grid = wrapper.querySelector(".clip-grid");
            grid.id = `${status}-clips-list`;
            grid.setAttribute("aria-label", status === "captured" ? "Clipes capturados" : "Clipes do Editor");
            wrapper.querySelectorAll(".carousel-button").forEach((button) => button.setAttribute("aria-controls", grid.id));
            container.replaceChildren(wrapper);
            registerClipCarousel(wrapper);
        }
        wrapper.dataset.clipsLayout = clipPreferences.mode;
        wrapper.style.setProperty("--clip-rows", clipPreferences.rows);
        wrapper.querySelector(".carousel-navigation").hidden = !["slides", "slide-grid"].includes(clipPreferences.mode);
        renderClipList(wrapper.querySelector(".clip-grid"), visibleClips,
            emptyMessage || "Nenhum clipe encontrado para os filtros atuais.", isError, status);
        updateClipPreferenceControls();
        updateBatchControls();
        return;
    }
    const visible = [...groups].filter(([key]) => !channelFilter || channelFilter === key);
    const visibleKeys = new Set(visible.map(([key]) => key));
    container.querySelectorAll(".clip-channel-group").forEach((section) => {
        if (visibleKeys.has(section.dataset.channelKey)) return;
        const grid = section.querySelector(".clip-grid");
        clipCarouselObserver.unobserve(grid);
        clipCarousels.delete(grid.id);
        section.remove();
    });
    if (!visible.length) {
        container.replaceChildren();
        const empty = document.createElement("p");
        empty.className = isError ? "inline-feedback is-error" : "empty-note";
        empty.textContent = emptyMessage || "Ainda não há clipes editados.";
        container.append(empty);
        return;
    }
    container.querySelector(".empty-note, .inline-feedback")?.remove();
    for (const [index, [key, items]] of visible.entries()) {
        const clip = items[0];
        const name = clip.channel_name || clip.channel_handle || "Canal";
        let section = [...container.children].find((item) => item.dataset.channelKey === key);
        if (!section) {
            section = document.createElement("details");
            section.className = "clip-channel-group channel-clips-accordion";
            section.dataset.channelKey = key;
            section.open = !closedChannelAccordions.has(key);
            section.addEventListener("toggle", () => {
                if (section.open) closedChannelAccordions.delete(key);
                else closedChannelAccordions.add(key);
                document.querySelectorAll("#active-clips-groups .channel-clips-accordion, #edited-clips-groups .channel-clips-accordion").forEach((other) => {
                    if (other !== section && other.dataset.channelKey === key && other.open !== section.open) {
                        other.open = section.open;
                    }
                });
            });
            const heading = document.createElement("summary");
            heading.className = "clip-channel-heading";
            const wrapper = document.querySelector("#channel-clip-carousel-template").content.firstElementChild.cloneNode(true);
            const grid = wrapper.querySelector(".clip-grid");
            grid.id = `${status}-clips-channel-${key}`;
            wrapper.querySelectorAll(".carousel-button").forEach((button) => button.setAttribute("aria-controls", grid.id));
            section.append(heading);
            section.append(wrapper);
            container.append(section);
            registerClipCarousel(wrapper);
        }
        if (container.children[index] !== section) container.insertBefore(section, container.children[index] || null);
        const heading = section.querySelector(".clip-channel-heading");
        const headingKey = JSON.stringify([name, clip.channel_platform, clip.channel_avatar]);
        if (heading.dataset.renderKey !== headingKey) {
            const title = document.createElement("h2");
            title.textContent = name;
            const chevron = document.createElement("span");
            chevron.className = "accordion-chevron";
            chevron.setAttribute("aria-hidden", "true");
            heading.replaceChildren(createChannelAvatar(name, clip.channel_platform, clip.channel_avatar), title, chevron);
            heading.dataset.renderKey = headingKey;
        }
        const grid = section.querySelector(".clip-grid");
        grid.setAttribute("aria-label", `Clipes de ${name}`);
        renderClipList(grid, items, "", false, status);
    }
}

async function loadActiveClips() {
    const revision = ++activeClipsRevision;
    const channelIds = [...new Set([
        ...state.activeStreams.map((stream) => stream.channel_id),
        state.activeChannelId,
    ].filter((id) => id != null))];
    if (!channelIds.length) {
        state.activeClips = [];
        state.activeClipsCount = 0;
        renderClipGroups("active", [], "Busque um conteúdo para ver os clipes desta sessão.");
        updateTopClips();
        document.querySelector("#clear-active-clips").disabled = true;
        document.querySelector("#analyze-highlights-button").disabled = true;
        return;
    }
    try {
        const clips = (await Promise.all(channelIds.map((id) =>
            fetchClips(`?channel_id=${encodeURIComponent(id)}`)))).flat();
        if (revision !== activeClipsRevision) return;
        const hadClips = state.activeClipsCount > 0;
        state.activeClips = clips;
        state.activeClipsCount = state.activeClips.length;
        if (!hadClips && state.activeClipsCount) document.querySelector("#active-clips-accordion").open = true;
        renderClipGroups("active", state.activeClips, "Nenhum clipe associado aos canais ativos ainda.");
        updateTopClips();
        document.querySelector("#clear-active-clips").disabled = state.activeClipsCount === 0;
        document.querySelector("#analyze-highlights-button").disabled =
            !state.aiEnabled || !state.activeClips.some((clip) => clip.channel_id === state.activeChannelId && clip.file_url);
    } catch (error) {
        if (revision !== activeClipsRevision) return;
        renderClipGroups("active", [], error.message, true);
        updateTopClips(error.message);
    }
}

function updateTopClips(error = "") {
    const clips = error ? [] : state.activeClips;
    renderTopClips(
        document.querySelector("#top-clips-list"),
        document.querySelector("#top-clips-count"),
        clips,
        openClipDetails,
        formatTime,
        error,
    );
}

async function refreshClipViews() {
    await Promise.all([
        loadActiveClips(),
        loadClipLibrary("captured"),
        loadClipLibrary("edited"),
    ]);
}

function updateBatchControls() {
    const disabled = batchAnalysis.running || batchStartPending || pendingClipAnalyses.size > 0 || clipDeletionBusy;
    document.querySelectorAll(".clip-select").forEach((checkbox) => {
        checkbox.checked = selectedClipIds.has(checkbox.dataset.clipId);
    });
    document.querySelectorAll("[data-analyze-selected]").forEach((button) => {
        button.querySelector("span").textContent = `Analisar (${selectedClipIds.size})`;
        button.disabled = disabled || selectedClipIds.size === 0;
    });
    const selectAll = document.querySelector("#clips-select-all");
    if (selectAll) {
        const all = visibleCapturedClips.length > 0 && visibleCapturedClips.every((clip) => selectedClipIds.has(String(clip.id)));
        selectAll.disabled = visibleCapturedClips.length === 0;
        selectAll.textContent = all ? "Desmarcar Tudo" : "Selecionar Tudo";
    }
    const removeSelected = document.querySelector("#clips-delete-selected");
    if (removeSelected) {
        removeSelected.querySelector("span").textContent = `Excluir (${selectedClipIds.size})`;
        removeSelected.disabled = selectedClipIds.size === 0 || disabled || clipDeletionBusy;
    }
    document.querySelectorAll("[data-analyze-pending]").forEach((button) => {
        button.disabled = disabled;
        button.title = "Analisa todos os clipes pendentes da biblioteca, em todos os canais.";
    });
    document.querySelectorAll(".clip-delete-button").forEach((button) => {
        button.disabled = disabled;
    });
    document.querySelectorAll("[data-batch-progress]").forEach((element) => {
        element.hidden = !batchAnalysis.running;
        const label = element.querySelector("[data-batch-label]");
        if (label) {
            label.textContent = `Analisando fila: ${batchAnalysis.completed} / ${batchAnalysis.total}...${batchAnalysis.current_title ? ` ${batchAnalysis.current_title}` : ""}`;
        }
        const progress = element.querySelector("progress");
        if (progress) {
            progress.max = Math.max(1, batchAnalysis.total);
            progress.value = batchAnalysis.completed;
        }
    });
    const analyze = document.querySelector(".analyze-clip-button");
    if (analyze && openDetailClip) {
        analyze.disabled = disabled || !openDetailClip.media?.original_video;
    }
}

async function pollBatchAnalysis() {
    if (batchPollInFlight) return;
    batchPollInFlight = true;
    const revision = batchStatusRevision;
    try {
        const previous = batchAnalysis;
        const data = await requestJson("/api/clips/analyze-batch/status");
        if (revision !== batchStatusRevision) return;
        batchAnalysis = data;
        updateBatchControls();
        const completedIds = batchStatusInitialized
            ? (data.updated_ids || []).filter((id) => !(previous.updated_ids || []).includes(id)) : [];
        batchStatusInitialized = true;
        if (data.completed !== previous.completed || (previous.running && !data.running)) {
            await refreshClipViews();
            if (completedIds.length) {
                const updatedClips = await fetchClips();
                for (const id of completedIds) {
                    const clip = updatedClips.find((item) => item.id === id);
                    if (!clip) {
                        console.warn(`Clipe analisado #${id} não está mais disponível.`);
                        continue;
                    }
                    ToastNotifier.show({
                        title: "Análise concluída",
                        message: `${clip.title || "Clipe sem título"} · ${clip.channel_name || "Sem canal / Avulso"} · ${Number(clip.viral_score).toFixed(1)}/10`,
                        type: "success",
                        thumbnailUrl: clip.thumbnail_url,
                        onClick: () => openClipDetails(clip),
                    });
                }
            }
            const detail = openDetailClip;
            if (detail && data.updated_ids?.includes(Number(detail.id))) {
                const updated = (await fetchClips()).find((clip) => clip.id === detail.id);
                if (openDetailClip === detail && updated && JSON.stringify(updated) !== JSON.stringify(detail)) {
                    Object.assign(detail, updated);
                    if (document.querySelector("#clip-details-modal").open) renderClipDetails(detail);
                }
            }
        }
        if (previous.running && !data.running) {
            if (data.failed?.length) {
                showToast(`Falha em ${data.failed.length} clipe(s): ${data.failed.map((item) => `#${item.id} ${item.message}`).join("; ")}`, "error");
            } else {
                showToast(`Análise concluída: ${data.completed} clipe(s).`);
            }
            if (data.warnings?.length) {
                showToast(`${data.warnings.length} clipe(s) analisado(s) sem transcrição completa.`, "info");
            }
        }
    } catch (error) {
        console.error("Não foi possível consultar a fila de análise:", error);
        if (batchAnalysis.running) showToast("Não foi possível atualizar o progresso da fila.", "error");
    } finally {
        batchPollInFlight = false;
        batchPollTimer = window.setTimeout(() => void pollBatchAnalysis(), 2000);
    }
}

async function startBatchAnalysis(payload) {
    if (batchAnalysis.running || batchStartPending) return;
    batchStartPending = true;
    batchStatusRevision += 1;
    updateBatchControls();
    try {
        batchAnalysis = await requestJson("/api/clips/analyze-batch", {
            method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
        });
        batchStatusInitialized = true;
        if (payload.clip_ids) selectedClipIds.clear();
        if (!batchAnalysis.total) showToast("Nenhum clipe pendente para analisar.", "info");
        if (batchPollTimer !== null) window.clearTimeout(batchPollTimer);
        void pollBatchAnalysis();
    } catch (error) {
        showToast(error.message || "Não foi possível iniciar a fila.", "error");
    } finally {
        batchStartPending = false;
        updateBatchControls();
    }
}

function confirmClipDeletion(ids) {
    if (!ids.length || clipDeletionBusy) return;
    clipsToDelete = ids;
    document.querySelector("#clip-delete-description").textContent =
        `Excluir permanentemente ${ids.length} clipe(s)?`;
    document.querySelector("#clip-delete-feedback").textContent = "";
    document.querySelector("#clip-delete-modal").showModal();
    document.querySelector("#clip-delete-cancel").focus();
}

async function deleteConfirmedClips() {
    if (clipDeletionBusy || !clipsToDelete.length) return;
    const ids = [...clipsToDelete];
    clipDeletionBusy = true;
    const confirm = document.querySelector("#clip-delete-confirm");
    const cancel = document.querySelector("#clip-delete-cancel");
    confirm.disabled = true;
    cancel.disabled = true;
    updateBatchControls();
    try {
        const data = await requestJson(ids.length === 1 ? `/api/clips/${ids[0]}` : "/api/clips/bulk-delete", {
            method: ids.length === 1 ? "DELETE" : "POST",
            ...(ids.length === 1 ? {} : { body: JSON.stringify({ clip_ids: ids }) }),
        });
        const deleted = new Set(data.deleted_clip_ids.map(String));
        deleted.forEach((id) => selectedClipIds.delete(id));
        if (deleted.has(selectedEditorClipId)) {
            selectedEditorClipId = null;
            document.querySelector("#editor-clip-analysis").hidden = true;
        }
        clipNotifications.forget(deleted);
        if (openDetailClip && deleted.has(String(openDetailClip.id))) closeClipDetails();
        document.querySelector("#clip-delete-modal").close();
        await refreshClipViews();
        await refreshPublications();
        if (data.cleanup_warning) showToast(data.cleanup_warning, "error");
        else showToast(`${deleted.size} clipe(s) excluído(s).`);
    } catch (error) {
        document.querySelector("#clip-delete-feedback").textContent = error.message || "Não foi possível excluir os clipes.";
    } finally {
        clipDeletionBusy = false;
        confirm.disabled = false;
        cancel.disabled = false;
        updateBatchControls();
    }
}

function updateClipPreferenceControls() {
    document.querySelectorAll("[data-clips-mode]").forEach((button) => {
        const active = button.dataset.clipsMode === clipPreferences.mode;
        button.classList.toggle("is-active", active);
        button.setAttribute("aria-pressed", String(active));
    });
    document.querySelectorAll("#clips-rows-control, [data-clips-rows-control]").forEach((label) => {
        label.hidden = clipPreferences.mode !== "slide-grid";
        label.querySelector("select").value = String(clipPreferences.rows);
    });
    document.querySelector("#clips-specific-date-control").hidden = clipPreferences.date !== "specific";
    document.querySelectorAll("[data-specific-date-control]").forEach((label) => {
        label.hidden = clipPreferences.date !== "specific";
    });
    for (const [id, key] of [["clips-score", "score"], ["clips-date", "date"],
        ["clips-specific-date", "specificDate"], ["clips-streamer", "streamer"]]) {
        document.getElementById(id).value = String(clipPreferences[key]);
    }
    document.querySelectorAll("[data-clip-preference]").forEach((input) => {
        if (input !== document.activeElement) input.value = String(clipPreferences[input.dataset.clipPreference]);
    });
    document.querySelectorAll("[data-clip-platform]").forEach((button) => {
        const active = button.dataset.clipPlatform === clipPreferences.platform;
        button.classList.toggle("is-active", active);
        button.setAttribute("aria-pressed", String(active));
    });
}

function refreshLibraryPreferences() {
    updateClipPreferenceControls();
    void loadClipLibrary("captured", clipPreferences.platform);
    void loadClipLibrary("edited", clipPreferences.platform);
}

function initializeClipPreferences() {
    document.addEventListener("click", (event) => {
        const mode = event.target.closest("[data-clips-mode]");
        if (mode) {
            clipPreferences.mode = mode.dataset.clipsMode;
            saveClipPreferences(clipPreferences);
            refreshLibraryPreferences();
        }
    });
    document.addEventListener("change", (event) => {
        if (!event.target.matches("[data-clips-rows]")) return;
        clipPreferences.rows = Number(event.target.value);
        saveClipPreferences(clipPreferences);
        refreshLibraryPreferences();
    });
    for (const [id, key] of [["clips-score", "score"], ["clips-date", "date"],
        ["clips-specific-date", "specificDate"], ["clips-streamer", "streamer"]]) {
        const input = document.getElementById(id);
        input.value = String(clipPreferences[key]);
        input.addEventListener(id === "clips-streamer" ? "input" : "change", () => {
            clipPreferences[key] = input.value;
            saveClipPreferences(clipPreferences);
            refreshLibraryPreferences();
        });
    }
    document.querySelectorAll("[data-clip-preference]").forEach((input) => {
        const key = input.dataset.clipPreference;
        input.addEventListener(key === "streamer" ? "input" : "change", () => {
            clipPreferences[key] = input.value;
            saveClipPreferences(clipPreferences);
            refreshLibraryPreferences();
        });
    });
    document.querySelector("#clips-filter-toggle").addEventListener("click", (event) => {
        const panel = document.querySelector("#clips-filters");
        panel.hidden = !panel.hidden;
        event.currentTarget.setAttribute("aria-expanded", String(!panel.hidden));
    });
    document.querySelectorAll("[data-filter-toggle]").forEach((button) => {
        button.addEventListener("click", () => {
            const panel = document.getElementById(button.dataset.filterToggle);
            panel.hidden = !panel.hidden;
            button.setAttribute("aria-expanded", String(!panel.hidden));
        });
    });
    document.querySelector("#clips-select-all").addEventListener("click", () => {
        const all = visibleCapturedClips.every((clip) => selectedClipIds.has(String(clip.id)));
        visibleCapturedClips.forEach((clip) => {
            if (all) selectedClipIds.delete(String(clip.id));
            else selectedClipIds.add(String(clip.id));
        });
        updateBatchControls();
    });
    document.querySelector("#clips-delete-selected").addEventListener("click", () =>
        confirmClipDeletion([...selectedClipIds].map(Number)));
    document.querySelector("#clip-delete-confirm").addEventListener("click", () => void deleteConfirmedClips());
    document.querySelector("#clip-delete-cancel").addEventListener("click", () => document.querySelector("#clip-delete-modal").close());
    document.querySelector("#clip-delete-modal").addEventListener("cancel", (event) => {
        if (clipDeletionBusy) event.preventDefault();
    });
    updateClipPreferenceControls();
}

async function captureVideoFrame(videoUrl, currentVideo = null) {
    if (!videoUrl) throw new Error("Este clipe não possui um arquivo de vídeo.");
    let video = currentVideo;
    if (!video || video.readyState < 2) {
        const targetTime = Math.max(0, currentVideo?.currentTime || 0);
        video = document.createElement("video");
        video.crossOrigin = "anonymous";
        video.muted = true;
        video.preload = "auto";
        video.src = videoUrl;
        await new Promise((resolve, reject) => {
            video.addEventListener("loadeddata", resolve, { once: true });
            video.addEventListener("error", () => reject(new Error("Não foi possível carregar um frame do vídeo.")), { once: true });
            video.load();
        });
        if (targetTime > 0) {
            const time = Number.isFinite(video.duration) ? Math.min(targetTime, Math.max(0, video.duration - 0.05)) : targetTime;
            if (time > 0) {
                await new Promise((resolve, reject) => {
                    video.addEventListener("seeked", resolve, { once: true });
                    video.addEventListener("error", () => reject(new Error("Não foi possível selecionar o frame.")), { once: true });
                    video.currentTime = time;
                });
            }
        }
    }
    const canvas = document.createElement("canvas");
    canvas.width = video.videoWidth || 1280;
    canvas.height = video.videoHeight || 720;
    const context = canvas.getContext("2d");
    if (!context) throw new Error("Não foi possível preparar a thumbnail.");
    context.drawImage(video, 0, 0, canvas.width, canvas.height);
    return canvas.toDataURL("image/png");
}

function renderSuggestions(suggestions, clip) {
    const container = document.querySelector("#suggestions-list");
    container.replaceChildren();
    if (!suggestions.length) {
        const empty = document.createElement("p");
        empty.className = "empty-note";
        empty.textContent = "Nenhum destaque identificado neste clipe.";
        container.append(empty);
        return;
    }
    suggestions.forEach((suggestion, index) => {
        const row = document.createElement("div");
        row.className = "suggestion-row";
        const meta = document.createElement("div");
        meta.className = "suggestion-meta";
        const title = document.createElement("strong");
        title.textContent = `${formatTime(suggestion.start)} – ${formatTime(suggestion.end)}`;
        const description = document.createElement("span");
        description.textContent = `${suggestion.reason} · ${Math.round(suggestion.score * 100)}%`;
        meta.append(title, description);
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = "Criar corte";
        button.addEventListener("click", async () => {
            button.disabled = true;
            try {
                await requestJson(`/api/studio/clips/${clip.id}/cuts`, {
                    method: "POST",
                    body: JSON.stringify({
                        start_sec: Math.floor(suggestion.start),
                        end_sec: Math.max(Math.floor(suggestion.start) + 1, Math.ceil(suggestion.end)),
                        title: `${clip.title || "Destaque"} · ${index + 1}`,
                    }),
                });
                showToast("Corte sugerido criado.");
                await loadActiveClips();
            } catch (error) {
                showToast(error.message, "error");
                button.disabled = false;
            }
        });
        row.append(meta, button);
        container.append(row);
    });
}

function initializeStudioForms() {
    document.querySelector("#search-form").addEventListener("submit", (event) => {
        event.preventDefault();
        const query = document.querySelector("#search-query").value.trim();
        if (query) void searchContent(query);
    });
    document.querySelector("#search-clear").addEventListener("click", () => {
        document.querySelector("#search-query").value = "";
        document.querySelector("#search-query").focus();
    });
    document.querySelector("#clear-active-clips").addEventListener("click", () => {
        activeClipsRevision += 1;
        state.activeClips = [];
        state.activeClipsCount = 0;
        state.analyzedClip = null;
        state.suggestions = [];
        document.querySelector("#clear-active-clips").disabled = true;
        document.querySelector("#analyze-highlights-button").disabled = true;
        renderClipGroups("active", [], "Lista ativa limpa. Os arquivos continuam disponíveis na biblioteca.");
        updateTopClips();
        document.querySelector("#suggestions-list").innerHTML =
            '<p class="empty-note">Os destaques sugeridos aparecerão aqui.</p>';
        showToast("Lista ativa limpa; os arquivos continuam arquivados.");
    });
    document.querySelector("#manual-clip-form").addEventListener("submit", async (event) => {
        event.preventDefault();
        if (!state.activeContext || !state.activeChannelId) {
            showToast("Busque um conteúdo antes de criar um corte.", "error");
            return;
        }
        const start = Number.parseInt(document.querySelector("#clip-start").value, 10);
        const end = Number.parseInt(document.querySelector("#clip-end").value, 10);
        if (!Number.isInteger(start) || !Number.isInteger(end) || end <= start) {
            showToast("Informe um intervalo de corte válido.", "error");
            return;
        }
        const button = document.querySelector("#create-clip-button");
        button.disabled = true;
        try {
            const clip = await requestJson("/api/studio/clip/manual", {
                method: "POST",
                body: JSON.stringify({
                    source_url: state.activeContext.platform === "instagram" && !state.activeContext.is_live
                        ? state.activeContext.raw_metadata?.webpage_url || state.activeContext.stream_or_video_url
                        : state.activeContext.stream_or_video_url,
                    source_type: state.activeContext.is_live ? "live" : "vod",
                    title: document.querySelector("#clip-title").value.trim(),
                    start_sec: start,
                    end_sec: end,
                    channel_id: state.activeChannelId,
                    ...gameplayCapture.captureOptions(),
                }),
            });
            monitorGameplayRender(clip);
            clipNotifications.record([clip], { created: true });
            await Promise.all([loadActiveClips(), loadClipLibrary("captured")]);
        } catch (error) {
            showToast(error.message, "error");
        } finally {
            button.disabled = !state.activeChannelId || !state.activeContext
                || !(state.activeContext.is_live || state.activeContext.content_type === "vod")
                || !state.activeContext.stream_or_video_url;
        }
    });
    document.querySelector("#analyze-highlights-button").addEventListener("click", async (event) => {
        const clip = state.activeClips.find((item) => item.channel_id === state.activeChannelId && item.file_url);
        if (!clip) {
            showToast("Gere ou capture um clipe local antes da análise.", "error");
            return;
        }
        const button = event.currentTarget;
        button.disabled = true;
        document.querySelector("#suggestions-list").innerHTML =
            '<p class="empty-note">Analisando transcrição, áudio e cenas…</p>';
        try {
            const data = await requestJson("/api/studio/highlights/analyze", {
                method: "POST",
                body: JSON.stringify({ clip_id: clip.id, profile: "auto" }),
            });
            state.analyzedClip = clip;
            state.suggestions = data.suggestions;
            renderSuggestions(data.suggestions, clip);
        } catch (error) {
            document.querySelector("#suggestions-list").textContent = error.message;
            showToast(error.message, "error");
        } finally {
            button.disabled = !state.aiEnabled || !state.activeClips.some((item) => item.channel_id === state.activeChannelId && item.file_url);
        }
    });
    document.querySelectorAll("[data-refresh-clips]").forEach((button) => {
        button.addEventListener("click", () => void loadClipLibrary(button.dataset.refreshClips));
    });
    document.querySelectorAll("[data-clip-platform]").forEach((button) => {
        button.addEventListener("click", () => {
            const { clipStatus, clipPlatform } = button.dataset;
            document
                .querySelectorAll(`[data-clip-filters="${clipStatus}"] [data-clip-platform]`)
                .forEach((filter) => {
                    const active = filter === button;
                    filter.classList.toggle("is-active", active);
                    filter.setAttribute("aria-pressed", String(active));
                });
            clipPreferences.platform = clipPlatform;
            state.clipPlatformFilters.captured = clipPlatform;
            state.clipPlatformFilters.edited = clipPlatform;
            if (!clipPlatform) {
                clipPreferences.channel = "";
                state.clipChannelFilters.captured = "";
                state.clipChannelFilters.edited = "";
            }
            saveClipPreferences(clipPreferences);
            refreshLibraryPreferences();
        });
    });
}

function initializePlayer() {
    document.querySelector("#twitch-streamer-avatar").addEventListener("error", (event) => {
        event.currentTarget.hidden = true;
    });
    window.addEventListener("cube:player-error", (event) => {
        const key = event.detail?.channelKey;
        if (key ? state.viewingExternal || key !== state.focusedKey : !state.viewingExternal) return;
        document.querySelector("#source-description").textContent =
            "Fonte selecionada; o formato pode não ser reproduzido neste navegador.";
    });
    window.addEventListener("cube:player-metadata", (event) => {
        const key = event.detail?.channelKey;
        if (key ? state.viewingExternal || key !== state.focusedKey : !state.viewingExternal) return;
        const duration = Number(event.detail?.duration);
        if (Number.isFinite(duration) && !state.activeContext?.is_live) {
            document.querySelector("#media-duration").textContent = formatTime(duration);
            document.querySelector("#clip-end").value =
                String(Math.max(1, Math.floor(Math.min(duration, 30))));
        }
    });
}

function initializeServiceState() {
    let firstServiceState = true;
    window.addEventListener("cube:service-state", (event) => {
        state.aiEnabled = Boolean(event.detail.ai_enabled);
        state.chatEnabled = Boolean(event.detail.chat_analysis_enabled);
        updateChatStream();
        document.querySelector("#analyze-highlights-button").disabled =
            !state.aiEnabled || !state.activeClips.some((clip) => clip.channel_id === state.activeChannelId && clip.file_url);
        renderLivePanels();
        if (firstServiceState) {
            firstServiceState = false;
            void loadActiveClips();
        }
    });
    window.addEventListener("cube:ai-state", (event) => {
        state.aiEnabled = Boolean(event.detail.enabled);
        renderLivePanels();
        document.querySelector("#analyze-highlights-button").disabled =
            !state.aiEnabled || !state.activeClips.some((clip) => clip.channel_id === state.activeChannelId && clip.file_url);
    });
    window.addEventListener("cube:chat-state", (event) => {
        state.chatEnabled = Boolean(event.detail.enabled);
        updateChatStream();
        state.recentMessages = [];
        state.chatSpikes = [];
        state.liveWatchChatWarning = "";
        renderLivePanels();
    });
}

function initializeToasts() {
    window.addEventListener("cube:toast", (event) => {
        showToast(event.detail?.message || "Concluído.", event.detail?.type);
    });
}

async function initializeRecentChannels() {
    const revision = recentChannelsRevision;
    try {
        const data = await requestJson("/api/studio/channels");
        if (revision !== recentChannelsRevision) return;
        state.recentChannels = data.channels.filter((channel) => !pendingChannelDeletions.has(channel.id));
        renderRecentChannels();
    } catch (error) {
        if (revision !== recentChannelsRevision) return;
        document.querySelector("#channel-chips").textContent = "Não foi possível carregar os canais pesquisados.";
        showToast(error.message || "Não foi possível carregar os canais pesquisados.", "error");
    }
}

initializeClipCarousels();
initializeFeedAccordions();
document.querySelectorAll(".clip-channel-avatars").forEach(initializeChannelDrag);
initializeClipPreferences();
document.querySelector("#channel-delete-confirm").addEventListener("click", () => void removeRecentChannel());
document.querySelector("#channel-delete-cancel").addEventListener("click", () => document.querySelector("#channel-delete-modal").close());
document.querySelector("#channel-delete-modal").addEventListener("cancel", (event) => {
    if (channelRemovalBusy) event.preventDefault();
});
document.querySelector("#channel-delete-modal").addEventListener("close", () => { channelToRemove = null; });
document.querySelectorAll("[data-analyze-selected]").forEach((button) => {
    button.addEventListener("click", () => void startBatchAnalysis({
        clip_ids: [...selectedClipIds].map(Number),
    }));
});
document.querySelectorAll("[data-analyze-pending]").forEach((button) => {
    button.addEventListener("click", () => void startBatchAnalysis({ only_unscored: true }));
});
void pollBatchAnalysis();
document.querySelector("#clip-details-close").addEventListener("click", closeClipDetails);
document.querySelector("#clip-details-modal").addEventListener("close", (event) => {
    event.currentTarget.querySelector("video")?.pause();
    openDetailClip = null;
});
document.querySelector("#clip-details-modal").addEventListener("click", (event) => {
    if (event.target === event.currentTarget) closeClipDetails();
});
document.querySelector("#clip-details-modal").addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
        event.preventDefault();
        closeClipDetails();
    }
});
document.querySelector("#stream-layout-toggle").addEventListener("click", () => {
    state.streamGrid = !state.streamGrid;
    if (state.viewingExternal && state.focusedKey) {
        state.viewingExternal = false;
        const focused = state.activeStreams.find((stream) => stream.channel_key === state.focusedKey);
        if (focused) activateContent(focused.context, focused.channel_id);
    }
    renderStreamPlayers();
    renderStreamChips();
});
initializeLicense();
initializeNavigation();
initializePublications({ requestJson, showToast, setView });
initializeStudioForms();
initializePlayer();
initializeServiceState();
void clipNotifications.initialize();
updateLiveWatchPolling();
void pollLiveAlerts();
window.setInterval(() => void pollLiveAlerts(), 5_000);
initializeHashtagAnalyzer();
initializeTelemetry();
initializeToasts();
initializeUpdateUI({ requestJson, notify: showToast });
void initializeRecentChannels();
