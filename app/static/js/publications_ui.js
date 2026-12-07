const PLATFORMS = {
    youtube: { label: "YouTube Shorts", icon: "fa-brands fa-youtube", captionLabel: "Descrição" },
    tiktok: { label: "TikTok", icon: "fa-brands fa-tiktok", captionLabel: "Descrição (não usada no TikTok)" },
    instagram: { label: "Instagram Reels", icon: "fa-brands fa-instagram", captionLabel: "Legenda" },
};
const STATUS_LABELS = {
    draft: "Rascunho",
    scheduled: "Agendado",
    publishing: "Publicando",
    published: "Publicado",
    failed: "Falha",
};
function brandIcon(platform) {
    const icon = document.createElement("i");
    icon.className = `${PLATFORMS[platform].icon} pf-${platform}`;
    icon.setAttribute("aria-hidden", "true");
    return icon;
}

const SHORTS_TAG = "#Shorts";

const ui = { accounts: {}, connectedAccounts: [], selectedAccounts: {}, clips: [], drafts: {}, activeTab: "youtube", clipId: null };
let api = { requestJson: null, showToast: null, setView: null };
const ACCOUNT_STORAGE_KEY = "cube_cortex_active_accounts";

const $ = (selector) => document.querySelector(selector);

export function readAccountSelection(storage) {
    const stored = JSON.parse(storage.getItem(ACCOUNT_STORAGE_KEY) || "{}");
    if (!stored || typeof stored !== "object" || Array.isArray(stored)) throw new Error("Formato inválido.");
    return Object.fromEntries(Object.entries(stored)
        .filter(([platform, value]) => Object.hasOwn(PLATFORMS, platform) && typeof value === "string" && value));
}

function parseTags(text) {
    const seen = new Set();
    return text.split(/[\s,]+/).filter(Boolean).map((tag) => `#${tag.replace(/^#+/, "")}`)
        .filter((tag) => tag.length > 1 && !seen.has(tag.toLowerCase()) && seen.add(tag.toLowerCase()));
}

function selectedPlatforms() {
    return [...document.querySelectorAll(".pub-pill.is-active")].map((pill) => pill.dataset.pillPlatform);
}

const PAGE_SIZE = 25;
const picker = { shown: PAGE_SIZE };

function filteredClips() {
    const query = $("#pub-clip-search").value.trim().toLowerCase();
    const source = $("#pub-clip-source").value;
    const list = ui.clips.filter((clip) => {
        if (source && clip.platform !== source) return false;
        const haystack = `${clip.title || ""} ${clip.channel_name || ""}`.toLowerCase();
        return !query || haystack.includes(query);
    });
    if ($("#pub-clip-sort").value === "score") {
        list.sort((a, b) => (b.viral_score || 0) - (a.viral_score || 0) || b.id - a.id);
    } else {
        list.sort((a, b) => String(b.created_at || "").localeCompare(String(a.created_at || "")) || b.id - a.id);
    }
    return list;
}

function clipItem(clip) {
    const item = document.createElement("button");
    item.type = "button";
    item.role = "option";
    item.className = "pub-clip-item";
    item.setAttribute("aria-selected", String(clip.id === ui.clipId));
    item.classList.toggle("is-selected", clip.id === ui.clipId);
    const thumb = document.createElement("img");
    thumb.className = "pub-clip-thumb";
    thumb.alt = "";
    thumb.loading = "lazy";
    thumb.src = clip.thumbnail_url || "";
    thumb.hidden = !clip.thumbnail_url;
    const text = document.createElement("span");
    text.className = "pub-clip-item-text";
    const title = document.createElement("strong");
    title.textContent = clip.title || "Sem título";
    const channel = document.createElement("small");
    const created = new Date(clip.created_at);
    const date = Number.isNaN(created.getTime()) ? "" : ` · ${created.toLocaleDateString("pt-BR")}`;
    channel.textContent = `${clip.channel_name || "Canal"}${date}`;
    text.append(title, channel);
    const score = document.createElement("span");
    score.className = "pub-score";
    score.textContent = `Score ${Number(clip.viral_score || 0).toFixed(1)}`;
    item.append(thumb, text, score);
    item.addEventListener("click", () => {
        selectClip(clip.id);
        togglePicker(false);
    });
    return item;
}

function renderClipList(reset = false) {
    const list = $("#pub-clip-list");
    if (reset) {
        picker.shown = PAGE_SIZE;
        list.scrollTop = 0;
    }
    const clips = filteredClips();
    list.replaceChildren(...clips.slice(0, picker.shown).map(clipItem));
    if (!clips.length) {
        const empty = document.createElement("p");
        empty.className = "pub-empty";
        empty.textContent = "Nenhum clipe encontrado.";
        list.append(empty);
    }
}

function loadMoreClips() {
    const list = $("#pub-clip-list");
    if (list.scrollTop + list.clientHeight < list.scrollHeight - 20) return;
    if (picker.shown >= filteredClips().length) return;
    picker.shown += PAGE_SIZE;
    const top = list.scrollTop;
    renderClipList();
    list.scrollTop = top;
}

function togglePicker(open) {
    $("#pub-clip-panel").hidden = !open;
    $("#pub-clip-trigger").setAttribute("aria-expanded", String(open));
    $("#pub-clip-picker").classList.toggle("is-open", open);
    if (open) renderClipList(true);
}

function showPreview(mode) {
    const cover = mode === "cover" && currentClip()?.thumbnail_url;
    $("#pub-clip-preview").hidden = Boolean(cover);
    $("#pub-clip-cover").hidden = !cover;
    if (cover) $("#pub-clip-preview").pause();
    const toggle = $("#pub-preview-toggle");
    toggle.dataset.mode = cover ? "cover" : "video";
    toggle.replaceChildren();
    const icon = document.createElement("i");
    icon.className = cover ? "fa-solid fa-film" : "fa-regular fa-image";
    icon.setAttribute("aria-hidden", "true");
    toggle.append(icon, document.createTextNode(cover ? " Ver vídeo editado" : " Ver capa"));
    toggle.disabled = !currentClip()?.thumbnail_url;
}

function currentClip() {
    return ui.clips.find((clip) => clip.id === ui.clipId) || null;
}

function ensureDraft(platform) {
    if (!ui.drafts[platform]) {
        const clip = currentClip();
        ui.drafts[platform] = {
            title: clip?.suggested_title || clip?.title || "",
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

function setFeedback(inputId, message, invalid) {
    const input = $(`#${inputId}`);
    const help = $(`#${inputId}-help`);
    input.classList.toggle("is-invalid", invalid);
    input.setAttribute("aria-invalid", String(invalid));
    help.className = invalid ? "invalid-feedback d-block" : "form-text";
    help.textContent = message;
}

const VALID_TAG = /^#[\p{L}\p{N}_]+$/u;

function renderCounter() {
    const platform = ui.activeTab;
    if (!platform) return;
    const title = $("#pub-title").value.trim();
    const tags = parseTags($("#pub-hashtags").value);
    const caption = $("#pub-caption").value;
    const badTags = tags.filter((tag) => !VALID_TAG.test(tag));

    let titleUsed;
    let titleLimit;
    let captionMessage;
    let captionInvalid = false;
    if (platform === "instagram") {
        titleLimit = 2200;
        titleUsed = [title, caption.trim(), tags.join(" ")].filter(Boolean).join("\n\n").length;
        captionMessage = `${titleUsed}/${titleLimit} caracteres (legenda completa)`;
        captionInvalid = titleUsed > titleLimit;
        if (captionInvalid) captionMessage += " — acima do limite do Instagram; o texto será cortado ao publicar.";
    } else {
        titleLimit = 100;
        const hasShorts = tags.some((tag) => tag.toLowerCase() === SHORTS_TAG.toLowerCase());
        const published = platform === "tiktok" ? tags.slice(0, 5) : [...tags, ...(hasShorts ? [] : [SHORTS_TAG])];
        titleUsed = [title, ...published].filter(Boolean).join(" ").length;
        if (platform === "youtube") {
            captionMessage = `${caption.length}/5000 caracteres`;
            captionInvalid = caption.length > 5000;
            if (captionInvalid) captionMessage += " — acima do limite da descrição do YouTube.";
        } else {
            captionMessage = "O TikTok usa apenas a legenda curta; este campo não é enviado.";
        }
    }

    const titleInvalid = platform !== "instagram" && titleUsed > titleLimit;
    let titleMessage = platform === "instagram"
        ? `${title.length} caracteres no título`
        : `${titleUsed}/${titleLimit} caracteres (título + hashtags${platform === "youtube" ? " + #Shorts" : ""})`;
    if (titleInvalid) titleMessage += " — acima de 100 caracteres; o texto será cortado ao publicar.";
    setFeedback("pub-title", titleMessage, titleInvalid);
    setFeedback("pub-caption", captionMessage, captionInvalid);

    const overTikTok = platform === "tiktok" && tags.length > 5;
    let tagsMessage = platform === "tiktok" ? `${tags.length}/5 hashtags` : `${tags.length} hashtag(s)`;
    if (overTikTok) tagsMessage += " — o TikTok aceita no máximo 5; o excedente será removido.";
    if (badTags.length) tagsMessage += ` — formato inválido: ${badTags.slice(0, 3).join(", ")}. Use apenas letras, números e _.`;
    setFeedback("pub-hashtags", tagsMessage, overTikTok || badTags.length > 0);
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
    if (ui.clipId === clipId && currentClip()) return;
    ui.clipId = clipId;
    ui.drafts = {};
    const clip = currentClip();
    $("#pub-composer-empty").hidden = Boolean(clip);
    $("#pub-composer-form").hidden = !clip;
    if (!clip) return;
    const triggerThumb = $("#pub-clip-trigger-thumb");
    triggerThumb.src = clip.thumbnail_url || "";
    triggerThumb.hidden = !clip.thumbnail_url;
    $("#pub-clip-trigger-title").textContent = clip.title || "Sem título";
    const video = $("#pub-clip-preview");
    video.src = clip.file_url || "";
    video.poster = clip.thumbnail_url || "";
    $("#pub-clip-cover").src = clip.thumbnail_url || "";
    showPreview("video");
    renderTabs();
    loadActiveDraft();
}

async function loadClips() {
    const data = await api.requestJson("/api/clips");
    ui.clips = data.clips.filter((clip) => clip.file_url);
    renderClipList(true);
    if (ui.clipId && !currentClip()) ui.clipId = null;
    if (ui.clips.length && !ui.clipId) selectClip(ui.clips[0].id);
}

async function loadAccounts() {
    const data = await api.requestJson("/api/publications/accounts");
    const connected = await api.requestJson("/api/publishers/accounts");
    ui.connectedAccounts = connected.accounts;
    renderAccountSelectors();
    ui.accounts = Object.fromEntries(data.accounts.map((account) => [account.platform, account]));
    for (const account of data.accounts) {
        const card = document.querySelector(`[data-connection-platform="${account.platform}"]`);
        if (!card) continue;
        const state = card.querySelector("[data-connection-state]");
        state.textContent = account.connected ? "Conectado" : "Modo Assistido";
        state.classList.toggle("is-connected", account.connected);
        const handle = account.handle || account.account_name || "";
        card.querySelector("[data-connection-account]").textContent = handle;
        card.querySelector("[data-manage-platform]").textContent =
            account.connected || handle ? "Gerenciar" : "Conectar";
    }
}

function renderAccountSelectors() {
    document.querySelectorAll("[data-account-select]").forEach((select) => {
        const platform = select.dataset.accountSelect;
        const empty = document.createElement("option");
        empty.value = "";
        empty.textContent = "Nenhuma conta selecionada neste navegador";
        const options = ui.connectedAccounts.filter((account) => account.platform === platform).map((account) => {
            const option = document.createElement("option");
            option.value = account.account_id;
            option.textContent = account.display_name || account.handle || `Conta ${account.account_id.slice(0, 8)}`;
            return option;
        });
        select.replaceChildren(empty, ...options);
        const selected = ui.selectedAccounts[platform];
        select.value = options.some((option) => option.value === selected) ? selected : "";
    });
}

function saveAccountSelection(platform, accountId) {
    const updated = readAccountSelection(localStorage);
    if (accountId) updated[platform] = accountId;
    else delete updated[platform];
    localStorage.setItem(ACCOUNT_STORAGE_KEY, JSON.stringify(updated));
    ui.selectedAccounts = updated;
    renderAccountSelectors();
}

async function importAccount(platform) {
    const input = document.querySelector(`[data-account-file="${platform}"]`);
    const file = input.files[0];
    if (!file) throw new Error("Selecione o arquivo JSON do token.");
    let token;
    try {
        token = JSON.parse(await file.text());
    } catch (error) {
        throw new Error(`Não foi possível ler o token JSON: ${error.message}`);
    }
    const name = document.querySelector(`[data-account-name="${platform}"]`).value.trim();
    const result = await api.requestJson("/api/publishers/accounts", {
        method: "POST", body: JSON.stringify({ platform, token, display_name: name || file.name }),
    });
    await loadAccounts();
    saveAccountSelection(platform, result.account_id);
    input.value = "";
    api.showToast("Conta importada e selecionada neste navegador.");
}

async function removeSelectedAccount(platform) {
    const accountId = ui.selectedAccounts[platform];
    if (!accountId) throw new Error("Selecione a conta que deseja desconectar.");
    await api.requestJson(`/api/publishers/accounts/${encodeURIComponent(platform)}/${encodeURIComponent(accountId)}`,
        { method: "DELETE" });
    saveAccountSelection(platform, "");
    await loadAccounts();
    api.showToast("Conta desconectada.");
}

const AUTH_GUIDES = {
    youtube: {
        title: "YouTube Data API v3",
        steps: [
            "No Google Cloud Console, ative a YouTube Data API v3 e crie uma credencial OAuth (aplicativo para computador).",
            "Cole abaixo o JSON do client_secret ou do token OAuth2 gerado após autorizar a conta.",
        ],
        links: [
            ["Google Cloud Console", "https://console.cloud.google.com/apis/library/youtube.googleapis.com"],
            ["Documentação OAuth", "https://developers.google.com/youtube/v3/getting-started"],
        ],
        fields: [{ key: "credentials_json", label: "JSON do client_secret ou token OAuth2", textarea: true }],
    },
    tiktok: {
        title: "TikTok Content Posting API",
        steps: [
            "No TikTok for Developers, crie o app, habilite o produto Content Posting API (escopos video.upload e video.publish) e cadastre como Redirect URI: https://cubecortex.local:5000/api/publications/accounts/tiktok/callback (adicione 127.0.0.1 cubecortex.local ao arquivo hosts do Windows e abra o estúdio em https://cubecortex.local:5000, aceitando o certificado local)",
            "Cole o Client Key e o Client Secret. Ao salvar, abriremos a janela de autorização do TikTok para gerar o access_token automaticamente.",
        ],
        links: [
            ["Portal TikTok Developers", "https://developers.tiktok.com/"],
            ["Guia da API", "https://developers.tiktok.com/doc/content-posting-api-get-started"],
        ],
        fields: [
            { key: "client_key", label: "Client Key" },
            { key: "client_secret", label: "Client Secret", secret: true },
        ],
    },
    instagram: {
        title: "Instagram Graph API (Reels)",
        steps: [
            "No Meta for Developers, conecte uma conta Criador/Business e copie o IG User ID da conta.",
            "Gere um Access Token de longa duração com permissão de publicação e cole abaixo.",
            "Opcionalmente, cole cookies Netscape do Instagram para captura; sem token, a publicação é manual.",
        ],
        links: [
            ["Portal Meta Developers", "https://developers.facebook.com/"],
            ["Documentação de Reels", "https://developers.facebook.com/docs/instagram-platform/content-publishing"],
        ],
        fields: [
            { key: "ig_user_id", label: "IG User ID" },
            { key: "access_token", label: "Access Token de longa duração", secret: true },
            { key: "cookies_txt", label: "Cookies Netscape (opcional)", textarea: true },
        ],
    },
};

const authState = { platform: null, inputs: {}, account: null };

function closeAuthModal() {
    $("#social-auth-modal").hidden = true;
    authState.platform = null;
}

function secretField(field, input) {
    const wrapper = document.createElement("div");
    wrapper.className = "social-auth-secret";
    const toggle = document.createElement("button");
    toggle.type = "button";
    toggle.className = "btn-icon-close";
    toggle.title = "Mostrar ou ocultar";
    toggle.setAttribute("aria-label", "Mostrar ou ocultar");
    toggle.innerHTML = '<i class="fa-solid fa-eye" aria-hidden="true"></i>';
    toggle.addEventListener("click", () => {
        const hidden = input.type === "password";
        input.type = hidden ? "text" : "password";
        toggle.firstElementChild.className = `fa-solid ${hidden ? "fa-eye-slash" : "fa-eye"}`;
    });
    wrapper.append(input, toggle);
    return wrapper;
}

function openAuthModal(account) {
    if (!openAuthModal.copyBound) {
        openAuthModal.copyBound = true;
        $("#social-auth-legal").addEventListener("click", async (event) => {
            const button = event.target.closest("[data-copy-url]");
            if (!button) return;
            try {
                await navigator.clipboard.writeText(button.dataset.copyUrl);
                api.showToast("URL copiada.");
            } catch {
                api.showToast("Não foi possível copiar a URL.", "error");
            }
        });
    }
    const guide = AUTH_GUIDES[account.platform];
    authState.platform = account.platform;
    authState.account = account;
    authState.inputs = {};
    $("#social-auth-title").textContent = guide.title;
    const icon = $("#social-auth-icon");
    icon.replaceChildren(brandIcon(account.platform));
    icon.className = `social-auth-icon pf-bg-${account.platform}`;
    $("#social-auth-steps").replaceChildren(...guide.steps.map((step) => {
        const item = document.createElement("li");
        item.textContent = step;
        return item;
    }));
    $("#social-auth-links").replaceChildren(...guide.links.map(([label, url]) => {
        const link = document.createElement("a");
        link.href = url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.innerHTML = '<i class="fa-solid fa-arrow-up-right-from-square" aria-hidden="true"></i> ';
        link.append(label);
        return link;
    }));
    $("#social-auth-handle").value = account.handle || account.account_name || "";
    const fields = $("#social-auth-fields");
    fields.replaceChildren();
    for (const field of guide.fields) {
        const label = document.createElement("label");
        label.className = "field-label";
        label.append(field.label);
        const input = document.createElement(field.textarea ? "textarea" : "input");
        if (field.textarea) input.rows = 5;
        else input.type = field.secret ? "password" : "text";
        input.autocomplete = "off";
        input.spellcheck = false;
        input.placeholder = account.connected ? "Já salvo — deixe vazio para manter" : "";
        authState.inputs[field.key] = input;
        label.append(field.secret ? secretField(field, input) : input);
        fields.append(label);
    }
    $("#social-auth-legal").hidden = account.platform !== "tiktok";
    $("#social-auth-disconnect").hidden = !account.connected && account.status !== "connected";
    $("#social-auth-modal").hidden = false;
    $("#social-auth-handle").focus();
}

function collectCredentials() {
    const credentials = {};
    for (const [key, input] of Object.entries(authState.inputs)) {
        const value = input.value.trim();
        if (!value) continue;
        if (key !== "credentials_json") {
            credentials[key] = value;
            continue;
        }
        const parsed = JSON.parse(value);
        const app = parsed.installed || parsed.web;
        if (app) {
            credentials.client_secret_json = parsed;
            credentials.client_id = app.client_id;
            credentials.client_secret = app.client_secret;
        } else {
            credentials.token_json = parsed;
            credentials.client_id = parsed.client_id;
            credentials.client_secret = parsed.client_secret;
        }
    }
    return credentials;
}

async function startYouTubeAuthorization() {
    const url = "/api/publications/accounts/youtube/authorize";
    await api.requestJson(url, { method: "POST" });
    api.showToast("Abrindo a janela de autorização do Google. Conclua o consentimento no navegador.", "info");
    const deadline = Date.now() + 5 * 60 * 1000;
    while (Date.now() < deadline) {
        await new Promise((resolve) => setTimeout(resolve, 2000));
        const state = await api.requestJson(url);
        if (state.status === "done") {
            api.showToast(state.message);
            await loadAccounts();
            return;
        }
        if (state.status === "error") {
            api.showToast(state.message, "error");
            return;
        }
    }
    api.showToast("Tempo esgotado aguardando a autorização do Google.", "error");
}

async function waitForTikTokAuthorization(url) {
    window.open(url, "_blank", "noopener,noreferrer");
    api.showToast("Autorize o Cube Cortex na janela do TikTok que foi aberta.", "info");
    const deadline = Date.now() + 3 * 60 * 1000;
    while (Date.now() < deadline) {
        await new Promise((resolve) => setTimeout(resolve, 2000));
        await loadAccounts();
        if (ui.accounts.tiktok?.connected) {
            api.showToast("TikTok conectado com sucesso.");
            return;
        }
    }
    api.showToast("Tempo esgotado aguardando a autorização do TikTok.", "error");
}

async function submitAuthModal(event) {
    event.preventDefault();
    const platform = authState.platform;
    const save = $("#social-auth-save");
    let credentials;
    try {
        credentials = collectCredentials();
    } catch {
        api.showToast("O JSON informado é inválido.", "error");
        return;
    }
    const handle = $("#social-auth-handle").value.trim();
    const body = { account_name: handle, handle, credentials };
    save.disabled = true;
    try {
        const url = `/api/publications/accounts/${platform}`;
        const test = await api.requestJson(url, { method: "POST", body: JSON.stringify({ ...body, action: "test" }) });
        if (!test.valid) {
            api.showToast(test.message, "error");
            return;
        }
        const saved = await api.requestJson(url, { method: "POST", body: JSON.stringify({ ...body, action: "connect" }) });
        if (platform === "tiktok" && saved.authorization_url) {
            closeAuthModal();
            await loadAccounts();
            await waitForTikTokAuthorization(saved.authorization_url);
            return;
        }
        if (platform === "youtube" && saved.authorization_required) {
            closeAuthModal();
            await loadAccounts();
            await startYouTubeAuthorization();
            return;
        }
        api.showToast(
            saved.status === "connected" ? "Conexão testada e salva." : `Salvo em modo assistido: ${saved.message}`,
            saved.status === "connected" ? "success" : "info",
        );
        closeAuthModal();
        await loadAccounts();
    } catch (error) {
        api.showToast(error.message, "error");
    } finally {
        save.disabled = false;
    }
}

async function disconnectAuthAccount() {
    const platform = authState.platform;
    try {
        await api.requestJson(`/api/publications/accounts/${platform}`, {
            method: "POST",
            body: JSON.stringify({ action: "disconnect" }),
        });
        api.showToast("Conta desconectada.");
        closeAuthModal();
        await loadAccounts();
    } catch (error) {
        api.showToast(error.message, "error");
    }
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
        account_ids: Object.fromEntries(platforms.filter((platform) => ui.selectedAccounts[platform])
            .map((platform) => [platform, ui.selectedAccounts[platform]])),
        privacy: $("#pub-privacy").value,
        scheduled_at: scheduledAt || null,
        cover_image: clip?.thumbnail_url || null,
        thumb_offset: $("#pub-instagram-cover").value === "" ? null : Math.round(Number($("#pub-instagram-cover").value) * 1000),
    };
}

async function createPublications(scheduledAt, requireAccounts = true) {
    if (!ui.clipId || !selectedPlatforms().length) {
        api.showToast("Selecione um clipe e ao menos uma plataforma.", "error");
        return [];
    }
    if (requireAccounts && selectedPlatforms().some((platform) => !ui.connectedAccounts.some(
        (account) => account.platform === platform && account.account_id === ui.selectedAccounts[platform]
    ))) {
        api.showToast("Selecione uma conta neste navegador para cada plataforma.", "error");
        return [];
    }
    const payload = buildPayload(scheduledAt);
    if (!requireAccounts) payload.account_ids = {};
    const data = await api.requestJson("/api/publications", {
        method: "POST",
        body: JSON.stringify(payload),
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
    if (!created.length) return;
    for (const item of created) {
        const { publication } = await api.requestJson(`/api/publications/${item.id}/publish-now`, {
            method: "POST", body: JSON.stringify({ account_id: ui.selectedAccounts[item.platform] }),
        });
        const label = PLATFORMS[publication.platform].label;
        if (publication.status === "published") api.showToast(`${label}: publicado.`);
        else api.showToast(`${label}: ${publication.error_message}`, "info");
    }
}

function downloadInstagramPackage(id) {
    const link = document.createElement("a");
    link.href = `/api/publications/${id}/manual-package`;
    link.download = "";
    link.click();
}

function setScheduleFeedback(message) {
    setFeedback("pub-schedule", message, Boolean(message));
}

async function schedule() {
    const value = $("#pub-schedule").value;
    if (!value || new Date(value) <= new Date()) {
        setScheduleFeedback(value ? "O agendamento deve estar no futuro." : "Informe a data e hora do agendamento.");
        $("#pub-schedule").focus();
        return;
    }
    setScheduleFeedback("");
    const created = await createPublications(value);
    if (!created.length) return;
    api.showToast(`${created.length} publicação(ões) agendada(s).`);
}

async function copyAndOpenFolder() {
    saveActiveDraft();
    const draft = ensureDraft(ui.activeTab);
    const tags = parseTags(draft.hashtags);
    const text = [draft.title.trim(), ui.activeTab === "tiktok" ? "" : draft.caption.trim(), tags.join(" ")]
        .filter(Boolean).join("\n\n");
    await navigator.clipboard.writeText(text);
    const created = await createPublications(null, false);
    if (!created.length) return;
    const instagram = created.find((item) => item.platform === "instagram");
    if (instagram) downloadInstagramPackage(instagram.id);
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
    head.append(brandIcon(item.platform), ` ${PLATFORMS[item.platform].label} — ${item.clip_title || `Clipe #${item.clip_id}`}`);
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
            const accountId = ui.selectedAccounts[item.platform];
            if (!accountId) throw new Error("Selecione uma conta neste navegador.");
            const { publication } = await api.requestJson(`/api/publications/${item.id}/publish-now`, {
                method: "POST", body: JSON.stringify({ account_id: accountId }),
            });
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
    const activePlatform = $("#pub-filter-platform .is-active")?.dataset.pubPlatform;
    if (activePlatform) params.set("platform", activePlatform);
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
    try {
        ui.selectedAccounts = readAccountSelection(localStorage);
    } catch (error) {
        api.showToast(`Não foi possível carregar as contas deste navegador: ${error.message}`, "error");
    }
    window.addEventListener("storage", (event) => {
        if (event.key !== ACCOUNT_STORAGE_KEY && event.key !== null) return;
        try {
            ui.selectedAccounts = readAccountSelection(localStorage);
            renderAccountSelectors();
        } catch (error) {
            ui.selectedAccounts = {};
            renderAccountSelectors();
            api.showToast(`Não foi possível carregar as contas deste navegador: ${error.message}`, "error");
        }
    });
    document.querySelectorAll("[data-account-select]").forEach((select) => select.addEventListener("change", () => {
        try {
            saveAccountSelection(select.dataset.accountSelect, select.value);
        } catch (error) {
            renderAccountSelectors();
            api.showToast(`Não foi possível salvar a seleção: ${error.message}`, "error");
        }
    }));
    document.querySelectorAll("[data-account-import]").forEach((button) => button.addEventListener("click",
        () => void guarded(button, () => importAccount(button.dataset.accountImport))));
    document.querySelectorAll("[data-account-remove]").forEach((button) => button.addEventListener("click",
        () => void guarded(button, () => removeSelectedAccount(button.dataset.accountRemove))));
    $("#pub-clip-trigger").addEventListener("click", () => togglePicker($("#pub-clip-panel").hidden));
    $("#pub-clip-list").addEventListener("scroll", loadMoreClips);
    for (const id of ["#pub-clip-search", "#pub-clip-source", "#pub-clip-sort"]) {
        $(id).addEventListener("input", () => renderClipList(true));
    }
    document.addEventListener("click", (event) => {
        if (!$("#pub-clip-panel").hidden && !event.target.closest("#pub-clip-picker")) togglePicker(false);
    });
    $("#pub-preview-toggle").addEventListener("click", (event) => {
        showPreview(event.currentTarget.dataset.mode === "cover" ? "video" : "cover");
    });
    document.querySelectorAll(".pub-pill").forEach((pill) => pill.addEventListener("click", () => {
        saveActiveDraft();
        const active = !pill.classList.contains("is-active");
        pill.classList.toggle("is-active", active);
        pill.setAttribute("aria-pressed", String(active));
        renderTabs();
        loadActiveDraft();
    }));
    $("#pub-schedule").addEventListener("input", () => setScheduleFeedback(""));
    for (const id of ["#pub-title", "#pub-caption", "#pub-hashtags"]) $(id).addEventListener("input", renderCounter);
    $("#pub-adapt").addEventListener("click", (event) => void guarded(event.currentTarget, adaptCopy));
    $("#pub-publish-now").addEventListener("click", (event) => void guarded(event.currentTarget, publishNow));
    $("#pub-schedule-btn").addEventListener("click", (event) => void guarded(event.currentTarget, schedule));
    $("#pub-assisted").addEventListener("click", (event) => void guarded(event.currentTarget, copyAndOpenFolder));
    $("#pub-filter-platform").addEventListener("click", (event) => {
        const chip = event.target.closest("[data-pub-platform]");
        if (!chip) return;
        document.querySelectorAll("#pub-filter-platform button").forEach((button) => {
            button.classList.toggle("is-active", button === chip);
            button.setAttribute("aria-pressed", String(button === chip));
        });
        void loadQueue();
    });
    $("#pub-filter-status").addEventListener("change", () => void loadQueue());
    document.querySelectorAll("[data-manage-platform]").forEach((button) => {
        button.addEventListener("click", () => {
            const platform = button.dataset.managePlatform;
            openAuthModal(ui.accounts[platform] || { platform, connected: false });
        });
    });
    $("#social-auth-close").addEventListener("click", closeAuthModal);
    $("#social-auth-form").addEventListener("submit", (event) => void submitAuthModal(event));
    $("#social-auth-disconnect").addEventListener("click", () => void disconnectAuthAccount());
    $("#social-auth-modal").addEventListener("click", (event) => {
        if (event.target.id === "social-auth-modal") closeAuthModal();
    });
    document.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && !$("#social-auth-modal").hidden) closeAuthModal();
    });
    $("#pub-composer-form").addEventListener("submit", (event) => event.preventDefault());
}
