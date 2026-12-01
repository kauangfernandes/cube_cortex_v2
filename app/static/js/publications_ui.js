const PLATFORMS = {
    youtube: { label: "YouTube Shorts", symbol: "YT", captionLabel: "Descrição" },
    tiktok: { label: "TikTok", symbol: "♪", captionLabel: "Descrição (não usada no TikTok)" },
    instagram: { label: "Instagram Reels", symbol: "IG", captionLabel: "Legenda" },
};
const STATUS_LABELS = {
    draft: "Rascunho",
    scheduled: "Agendado",
    publishing: "Publicando",
    published: "Publicado",
    failed: "Falha",
};
const SHORTS_TAG = "#Shorts";

const ui = { clips: [], drafts: {}, activeTab: "youtube", clipId: null };
let api = { requestJson: null, showToast: null, setView: null };

const $ = (selector) => document.querySelector(selector);

function parseTags(text) {
    const seen = new Set();
    return text.split(/[\s,]+/).filter(Boolean).map((tag) => `#${tag.replace(/^#+/, "")}`)
        .filter((tag) => tag.length > 1 && !seen.has(tag.toLowerCase()) && seen.add(tag.toLowerCase()));
}

function selectedPlatforms() {
    return [...document.querySelectorAll('input[name="pub-platform"]:checked')].map((box) => box.value);
}

function currentClip() {
    return ui.clips.find((clip) => clip.id === ui.clipId) || null;
}

function ensureDraft(platform) {
    if (!ui.drafts[platform]) {
        const clip = currentClip();
        ui.drafts[platform] = {
            title: clip?.title || "",
            caption: platform === "tiktok" ? "" : clip?.description || "",
            hashtags: (clip?.hashtags || []).map((tag) => `#${String(tag).replace(/^#/, "")}`).join(" "),
        };
    }
    return ui.drafts[platform];
}

function saveActiveDraft() {
    if (!ui.activeTab) return;
    ui.drafts[ui.activeTab] = {
        title: $("#pub-title").value,
        caption: $("#pub-caption").value,
        hashtags: $("#pub-hashtags").value,
    };
}

function renderCounter() {
    const platform = ui.activeTab;
    const title = $("#pub-title").value.trim();
    const tags = parseTags($("#pub-hashtags").value);
    const caption = $("#pub-caption").value;
    const counter = $("#pub-counter");
    const messages = [];
    let used = 0;
    let limit = 0;
    if (platform === "youtube") {
        const hasShorts = tags.some((tag) => tag.toLowerCase() === SHORTS_TAG.toLowerCase());
        used = [title, ...tags, hasShorts ? "" : SHORTS_TAG].filter(Boolean).join(" ").length;
        limit = 100;
        if (caption.length > 5000) messages.push("Descrição acima de 5.000 caracteres.");
    } else if (platform === "tiktok") {
        used = [title, ...tags.slice(0, 5)].filter(Boolean).join(" ").length;
        limit = 100;
        if (tags.length > 5) messages.push(`TikTok aceita 5 hashtags (${tags.length} informadas; o excedente será removido).`);
    } else {
        used = [title, caption, tags.join(" ")].filter(Boolean).join("\n\n").length;
        limit = 2200;
    }
    if (used > limit) messages.push(`Texto acima de ${limit} caracteres; será cortado ao publicar.`);
    counter.textContent = `${used}/${limit} caracteres${messages.length ? " — " + messages.join(" ") : ""}`;
    counter.classList.toggle("is-warning", messages.length > 0);
}

function loadActiveDraft() {
    const platform = ui.activeTab;
    if (!platform) return;
    const draft = ensureDraft(platform);
    $("#pub-title").value = draft.title;
    $("#pub-caption").value = draft.caption;
    $("#pub-hashtags").value = draft.hashtags;
    $("#pub-caption-label").firstChild.textContent = PLATFORMS[platform].captionLabel;
    $("#pub-caption").disabled = platform === "tiktok";
    renderCounter();
}

function renderTabs() {
    const platforms = selectedPlatforms();
    if (!platforms.includes(ui.activeTab)) ui.activeTab = platforms[0] || null;
    const tabs = $("#pub-tabs");
    tabs.replaceChildren();
    for (const platform of platforms) {
        const button = document.createElement("button");
        button.type = "button";
        button.role = "tab";
        button.className = "pub-tab";
        button.textContent = PLATFORMS[platform].label;
        button.classList.toggle("is-active", platform === ui.activeTab);
        button.addEventListener("click", () => {
            saveActiveDraft();
            ui.activeTab = platform;
            renderTabs();
            loadActiveDraft();
        });
        tabs.append(button);
    }
    $(".pub-editor").hidden = !ui.activeTab;
    for (const id of ["#pub-publish-now", "#pub-schedule-btn", "#pub-assisted"]) {
        $(id).disabled = !ui.activeTab;
    }
}

function selectClip(clipId) {
    ui.clipId = clipId;
    ui.drafts = {};
    const clip = currentClip();
    $("#pub-composer-empty").hidden = Boolean(clip);
    $("#pub-composer-form").hidden = !clip;
    if (!clip) return;
    $("#pub-clip-select").value = String(clip.id);
    const video = $("#pub-clip-preview");
    video.src = clip.file_url || "";
    if (clip.thumbnail_url) video.poster = clip.thumbnail_url;
    renderTabs();
    loadActiveDraft();
}

async function loadClips() {
    const data = await api.requestJson("/api/clips?status=edited");
    ui.clips = data.clips.filter((clip) => clip.file_url);
    const select = $("#pub-clip-select");
    select.replaceChildren();
    for (const clip of ui.clips) {
        const option = document.createElement("option");
        option.value = String(clip.id);
        option.textContent = `#${clip.id} — ${clip.title || "Sem título"}`;
        select.append(option);
    }
    if (ui.clipId && !currentClip()) ui.clipId = null;
    if (ui.clips.length && !ui.clipId) selectClip(ui.clips[0].id);
}

async function loadAccounts() {
    const data = await api.requestJson("/api/publications/accounts");
    const grid = $("#pub-account-grid");
    grid.replaceChildren();
    for (const account of data.accounts) {
        const meta = PLATFORMS[account.platform];
        const card = document.createElement("article");
        card.className = "surface-card pub-account-card";
        const dot = document.createElement("span");
        dot.className = `pub-dot${account.connected ? " is-on" : ""}`;
        const name = document.createElement("h3");
        name.textContent = `${meta.symbol} ${meta.label}`;
        const state = document.createElement("span");
        state.className = "connection-state";
        state.classList.toggle("is-connected", account.connected);
        state.textContent = account.connected ? "Conectado" : "Modo Assistido";
        const detail = document.createElement("p");
        detail.className = "muted-copy";
        detail.textContent = account.account_name || account.handle || account.message;
        const configure = document.createElement("button");
        configure.type = "button";
        configure.className = "secondary-button";
        configure.textContent = "Configurar tokens / OAuth";
        configure.addEventListener("click", () => void configureAccount(account));
        card.append(dot, name, state, detail, configure);
        grid.append(card);
    }
}

async function configureAccount(account) {
    const hints = {
        youtube: "Cole o JSON do token OAuth2 (será salvo em storage/credentials/youtube_token.json). Deixe vazio para usar o arquivo já existente.",
        tiktok: "Cole o access_token OAuth2 do TikTok Content Posting API.",
        instagram: "O Instagram usa IG_ACCESS_TOKEN e IG_USER_ID do arquivo .env. Informe apenas o nome da conta.",
    };
    const value = window.prompt(hints[account.platform], "");
    if (value === null) return;
    const credentials = {};
    const text = value.trim();
    try {
        if (text && account.platform === "youtube") credentials.token_json = JSON.parse(text);
        if (text && account.platform === "tiktok") credentials.access_token = text;
    } catch {
        api.showToast("JSON inválido.", "error");
        return;
    }
    try {
        const result = await api.requestJson(`/api/publications/accounts/${account.platform}`, {
            method: "POST",
            body: JSON.stringify({ action: "connect", account_name: account.account_name || PLATFORMS[account.platform].label, credentials }),
        });
        api.showToast(result.message || "Conta atualizada.");
    } catch (error) {
        api.showToast(error.message, "error");
    }
    await loadAccounts();
}

function buildPayload(scheduledAt) {
    saveActiveDraft();
    const platforms = selectedPlatforms();
    const perPlatform = {};
    for (const platform of platforms) {
        const draft = ensureDraft(platform);
        perPlatform[platform] = {
            title: draft.title.trim(),
            caption: draft.caption,
            hashtags: parseTags(draft.hashtags),
        };
    }
    const clip = currentClip();
    return {
        clip_id: ui.clipId,
        platforms,
        per_platform: perPlatform,
        privacy: $("#pub-privacy").value,
        scheduled_at: scheduledAt || null,
        cover_image: clip?.thumbnail_url || null,
    };
}

async function createPublications(scheduledAt) {
    if (!ui.clipId || !selectedPlatforms().length) {
        api.showToast("Selecione um clipe e ao menos uma plataforma.", "error");
        return [];
    }
    const data = await api.requestJson("/api/publications", {
        method: "POST",
        body: JSON.stringify(buildPayload(scheduledAt)),
    });
    return data.publications;
}

async function guarded(button, action) {
    button.disabled = true;
    try {
        await action();
    } catch (error) {
        api.showToast(error.message, "error");
    } finally {
        button.disabled = !ui.activeTab;
        await loadQueue();
    }
}

async function publishNow() {
    const created = await createPublications(null);
    for (const item of created) {
        const { publication } = await api.requestJson(`/api/publications/${item.id}/publish-now`, { method: "POST" });
        const label = PLATFORMS[publication.platform].label;
        if (publication.status === "published") api.showToast(`${label}: publicado.`);
        else api.showToast(`${label}: ${publication.error_message}`, "info");
    }
}

async function schedule() {
    const value = $("#pub-schedule").value;
    if (!value) {
        api.showToast("Informe a data e hora do agendamento.", "error");
        return;
    }
    if (new Date(value) <= new Date()) {
        api.showToast("O agendamento deve estar no futuro.", "error");
        return;
    }
    const created = await createPublications(value);
    api.showToast(`${created.length} publicação(ões) agendada(s).`);
}

async function copyAndOpenFolder() {
    saveActiveDraft();
    const draft = ensureDraft(ui.activeTab);
    const tags = parseTags(draft.hashtags);
    const text = [draft.title.trim(), ui.activeTab === "tiktok" ? "" : draft.caption.trim(), tags.join(" ")]
        .filter(Boolean).join("\n\n");
    await navigator.clipboard.writeText(text);
    const created = await createPublications(null);
    await api.requestJson(`/api/publications/${created[0].id}/open-folder`, { method: "POST" });
    api.showToast("Texto copiado e pasta do vídeo aberta.");
}

async function adaptCopy() {
    const platform = ui.activeTab;
    const data = await api.requestJson("/api/publications/adapt", {
        method: "POST",
        body: JSON.stringify({ clip_id: ui.clipId, platform }),
    });
    ui.drafts[platform] = {
        title: platform === "instagram" ? currentClip()?.title || data.title : data.title.replace(/(\s#\S+)+$/, ""),
        caption: platform === "tiktok" ? "" : data.description.replace(/(\s*#\S+)+$/, ""),
        hashtags: data.hashtags.join(" "),
    };
    loadActiveDraft();
    api.showToast("Copy adaptada com os metadados do clipe.");
}

function queueCard(item) {
    const card = document.createElement("article");
    card.className = `surface-card pub-queue-item is-${item.status}`;
    const head = document.createElement("strong");
    head.textContent = `${PLATFORMS[item.platform].label} — ${item.clip_title || `Clipe #${item.clip_id}`}`;
    const badge = document.createElement("span");
    badge.className = `pub-status pub-status-${item.status}`;
    badge.textContent = STATUS_LABELS[item.status] || item.status;
    const text = document.createElement("p");
    text.className = "muted-copy";
    text.textContent = item.title || item.caption;
    const when = document.createElement("small");
    when.textContent = item.scheduled_at && item.status === "scheduled"
        ? `Agendado: ${item.scheduled_at.replace("T", " ")}`
        : item.published_at || item.created_at;
    card.append(head, badge, text, when);
    if (item.error_message) {
        const error = document.createElement("p");
        error.className = "pub-error";
        error.textContent = item.error_message;
        card.append(error);
    }
    const actions = document.createElement("div");
    actions.className = "pub-queue-actions";
    if (item.external_url) {
        const link = document.createElement("a");
        link.href = item.external_url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = "Abrir publicação";
        actions.append(link);
    }
    if (item.status !== "published" && item.status !== "publishing") {
        const retry = document.createElement("button");
        retry.type = "button";
        retry.className = "secondary-button";
        retry.textContent = item.status === "failed" ? "Reenviar" : "Publicar agora";
        retry.addEventListener("click", () => void guarded(retry, async () => {
            const { publication } = await api.requestJson(`/api/publications/${item.id}/publish-now`, { method: "POST" });
            api.showToast(publication.status === "published" ? "Publicado." : publication.error_message, publication.status === "published" ? "success" : "info");
        }));
        actions.append(retry);
    }
    const folder = document.createElement("button");
    folder.type = "button";
    folder.className = "secondary-button";
    folder.textContent = "Abrir pasta";
    folder.addEventListener("click", () => void guarded(folder, () =>
        api.requestJson(`/api/publications/${item.id}/open-folder`, { method: "POST" })));
    actions.append(folder);
    card.append(actions);
    return card;
}

async function loadQueue() {
    const params = new URLSearchParams();
    if ($("#pub-filter-platform").value) params.set("platform", $("#pub-filter-platform").value);
    if ($("#pub-filter-status").value) params.set("status", $("#pub-filter-status").value);
    const data = await api.requestJson(`/api/publications?${params}`);
    const list = $("#pub-queue-list");
    list.replaceChildren();
    if (!data.publications.length) {
        const empty = document.createElement("p");
        empty.className = "pub-empty";
        empty.textContent = "Nenhuma publicação encontrada.";
        list.append(empty);
        return;
    }
    list.append(...data.publications.map(queueCard));
}

export async function refreshPublications() {
    try {
        await Promise.all([loadAccounts(), loadClips(), loadQueue()]);
    } catch (error) {
        api.showToast(error.message, "error");
    }
}

export async function sendClipToPublications(clip) {
    api.setView("connections");
    await refreshPublications();
    if (!ui.clips.some((item) => item.id === clip.id)) {
        api.showToast("Este clipe ainda não possui vídeo disponível para publicação.", "error");
        return;
    }
    selectClip(clip.id);
    $("#pub-composer").scrollIntoView({ behavior: "smooth", block: "start" });
}

export function initializePublications(helpers) {
    api = helpers;
    $("#pub-clip-select").addEventListener("change", (event) => selectClip(Number(event.target.value)));
    document.querySelectorAll('input[name="pub-platform"]').forEach((box) => box.addEventListener("change", () => {
        saveActiveDraft();
        renderTabs();
        loadActiveDraft();
    }));
    for (const id of ["#pub-title", "#pub-caption", "#pub-hashtags"]) $(id).addEventListener("input", renderCounter);
    $("#pub-adapt").addEventListener("click", (event) => void guarded(event.currentTarget, adaptCopy));
    $("#pub-publish-now").addEventListener("click", (event) => void guarded(event.currentTarget, publishNow));
    $("#pub-schedule-btn").addEventListener("click", (event) => void guarded(event.currentTarget, schedule));
    $("#pub-assisted").addEventListener("click", (event) => void guarded(event.currentTarget, copyAndOpenFolder));
    $("#pub-filter-platform").addEventListener("change", () => void loadQueue());
    $("#pub-filter-status").addEventListener("change", () => void loadQueue());
    $("#pub-composer-form").addEventListener("submit", (event) => event.preventDefault());
}
