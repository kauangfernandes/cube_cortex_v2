const DEFAULT_AREAS = {
    cam_rect: { x: 0.02, y: 0.68, w: 0.3, h: 0.3 },
    gameplay_rect: { x: 0, y: 0, w: 1, h: 1 },
    split_ratio: 0.35,
};

function copyAreas(value) {
    return {
        cam_rect: { ...value.cam_rect },
        gameplay_rect: { ...value.gameplay_rect },
        split_ratio: value.split_ratio,
    };
}

export function initializeGameplayCapture({ requestJson, notify }) {
    const style = document.querySelector("#capture-style");
    const select = document.querySelector("#capture-select-areas");
    const disable = document.querySelector("#capture-disable-preset");
    const status = document.querySelector("#capture-layout-status");
    const monitorControls = document.querySelector("#capture-monitor-controls");
    const monitorEdit = document.querySelector("#capture-monitor-edit");
    const monitorToggle = document.querySelector("#capture-monitor-toggle");
    let channelId = null;
    let revision = 0;
    let contextRevision = 0;
    let sourceKind = null;
    let sourceKey = null;
    let areas = copyAreas(DEFAULT_AREAS);
    let saved = null;
    let closeEditor = null;
    let saving = false;
    let loadError = null;

    function render() {
        select.hidden = style.value !== "gameplay";
        select.disabled = !channelId || !sourceKind;
        disable.hidden = !saved?.enabled;
        monitorControls.hidden = sourceKind !== "live" || !channelId;
        monitorEdit.disabled = style.disabled || saving;
        monitorToggle.disabled = style.disabled || saving;
        monitorToggle.setAttribute("aria-pressed", String(Boolean(saved?.enabled)));
        monitorToggle.textContent = saved?.enabled ? "Desativar modelo" : "Ativar modelo";
        status.textContent = loadError || (saved?.enabled
            ? "Preset Gameplay ativo para capturas automáticas deste canal."
            : "Captura automática usa tela cheia até salvar um preset do canal.");
    }

    style.addEventListener("change", render);
    async function setEnabled(enabled) {
        if (!channelId || !saved) return;
        const id = channelId;
        const current = revision;
        let failure = null;
        saving = true;
        disable.disabled = true;
        render();
        try {
            const result = await requestJson(`/api/studio/channels/${id}/gameplay-layout`, {
                method: "POST", body: JSON.stringify({ ...saved, enabled }),
            });
            if (channelId === id && revision === current) {
                saved = result.layout;
                loadError = null;
                style.value = enabled ? "gameplay" : "fullscreen";
                render();
                notify(enabled ? "Modelo de captura ativado." : "Modelo de captura desativado.");
            }
        } catch (error) {
            failure = error.message;
            notify(error.message, "error");
        } finally {
            saving = false;
            disable.disabled = false;
            render();
            if (failure && channelId === id && revision === current) status.textContent = failure;
        }
    }
    disable.addEventListener("click", () => setEnabled(false));
    monitorToggle.addEventListener("click", () => {
        if (!saved) {
            select.click();
            return;
        }
        return setEnabled(!saved.enabled);
    });
    monitorEdit.addEventListener("click", () => select.click());

    select.addEventListener("click", () => {
        if (!channelId || !sourceKind || style.disabled || closeEditor) return;
        const id = channelId;
        const kind = sourceKind;
        const key = sourceKey;
        const editorRevision = contextRevision;
        const draft = copyAreas(areas);
        const overlay = document.createElement("div");
        overlay.className = "capture-monitor-overlay";
        overlay.innerHTML = `
            <section class="capture-monitor-editor" aria-label="Editor de áreas de captura">
                <div class="capture-monitor-canvas">
                    <div class="gameplay-source capture-frame">
                        <img alt="Frame atual do conteúdo para seleção das áreas">
                        <div class="gameplay-selection game-area" data-area="gameplay_rect" tabindex="0" aria-label="Área Gameplay"><span>Área Gameplay</span><button type="button" data-resize aria-label="Redimensionar área Gameplay"></button></div>
                        <div class="gameplay-selection camera-area" data-area="cam_rect" tabindex="0" aria-label="Área Facecam"><span>Área Facecam</span><button type="button" data-resize aria-label="Redimensionar área Facecam"></button></div>
                    </div>
                </div>
                <div class="capture-monitor-toolbar">
                    <button class="secondary-button" type="button" data-preset="bottom-left">Cam inf. esq.</button>
                    <button class="secondary-button" type="button" data-preset="top-left">Cam sup. esq.</button>
                    <button class="secondary-button" type="button" data-preset="bottom-right">Cam inf. dir.</button>
                    <p class="editor-status" role="status" aria-live="polite">Carregando frame atual…</p>
                    <button class="secondary-button" type="button" data-save disabled>Salvar e ativar</button>
                    <button class="primary-button" type="button" data-use disabled>Usar nesta captura</button>
                    <button class="secondary-button" type="button" data-close>Cancelar</button>
                </div>
            </section>`;
        document.querySelector("#player-frame").append(overlay);
        const canvas = overlay.querySelector(".capture-monitor-canvas");
        const frame = overlay.querySelector(".capture-frame");
        const image = frame.querySelector("img");
        const message = overlay.querySelector(".editor-status");
        const use = overlay.querySelector("[data-use]");
        const save = overlay.querySelector("[data-save]");
        let busy = false;
        const observer = new ResizeObserver(() => fitFrame());
        const draw = () => overlay.querySelectorAll("[data-area]").forEach((box) => {
            const rect = draft[box.dataset.area];
            Object.assign(box.style, {
                left: `${rect.x * 100}%`, top: `${rect.y * 100}%`,
                width: `${rect.w * 100}%`, height: `${rect.h * 100}%`,
            });
        });
        const close = (force = false) => {
            if (busy && force !== true) return;
            document.removeEventListener("keydown", onKey);
            window.removeEventListener("resize", fitFrame);
            observer.disconnect();
            overlay.remove();
            closeEditor = null;
            if (force !== true) (sourceKind === "live" ? monitorEdit : select).focus();
        };
        closeEditor = close;
        const onKey = (event) => { if (event.key === "Escape") close(); };
        document.addEventListener("keydown", onKey);
        overlay.querySelector("[data-close]").addEventListener("click", close);
        overlay.querySelectorAll("[data-preset]").forEach((button) => {
            button.addEventListener("click", () => {
                const rect = draft.cam_rect;
                rect.x = button.dataset.preset === "bottom-right" ? 1 - rect.w - 0.02 : 0.02;
                rect.y = button.dataset.preset === "top-left" ? 0.02 : 1 - rect.h - 0.02;
                rect.x = Math.max(0, rect.x);
                rect.y = Math.max(0, rect.y);
                draw();
            });
        });
        overlay.querySelectorAll("[data-area]").forEach((box) => {
            box.addEventListener("keydown", (event) => {
                const delta = { ArrowLeft: [-0.01, 0], ArrowRight: [0.01, 0],
                    ArrowUp: [0, -0.01], ArrowDown: [0, 0.01] }[event.key];
                if (!delta) return;
                event.preventDefault();
                const rect = draft[box.dataset.area];
                if (event.target.hasAttribute("data-resize")) {
                    rect.w = Math.min(1 - rect.x, Math.max(0.03, rect.w + delta[0]));
                    rect.h = Math.min(1 - rect.y, Math.max(0.03, rect.h + delta[1]));
                } else {
                    rect.x = Math.max(0, Math.min(1 - rect.w, rect.x + delta[0]));
                    rect.y = Math.max(0, Math.min(1 - rect.h, rect.y + delta[1]));
                }
                draw();
            });
            box.addEventListener("pointerdown", (event) => {
                if (event.button !== 0) return;
                event.preventDefault();
                box.setPointerCapture(event.pointerId);
                const bounds = frame.getBoundingClientRect();
                const start = { ...draft[box.dataset.area] };
                const resize = event.target.hasAttribute("data-resize");
                const x = event.clientX;
                const y = event.clientY;
                const move = (current) => {
                    const dx = (current.clientX - x) / bounds.width;
                    const dy = (current.clientY - y) / bounds.height;
                    const rect = draft[box.dataset.area];
                    if (resize) {
                        rect.w = Math.min(1 - start.x, Math.max(0.03, start.w + dx));
                        rect.h = Math.min(1 - start.y, Math.max(0.03, start.h + dy));
                    } else {
                        rect.x = Math.max(0, Math.min(1 - start.w, start.x + dx));
                        rect.y = Math.max(0, Math.min(1 - start.h, start.y + dy));
                    }
                    draw();
                };
                const end = () => {
                    box.removeEventListener("pointermove", move);
                    box.removeEventListener("pointerup", end);
                    box.removeEventListener("pointercancel", end);
                };
                box.addEventListener("pointermove", move);
                box.addEventListener("pointerup", end);
                box.addEventListener("pointercancel", end);
            });
        });
        const fitFrame = () => {
            if (!image.naturalWidth || !image.naturalHeight) return;
            const bounds = canvas.getBoundingClientRect();
            const scale = Math.min(bounds.width / image.naturalWidth, bounds.height / image.naturalHeight);
            frame.style.width = `${image.naturalWidth * scale}px`;
            frame.style.height = `${image.naturalHeight * scale}px`;
        };
        window.addEventListener("resize", fitFrame);
        observer.observe(canvas);
        image.addEventListener("load", () => {
            fitFrame();
            use.disabled = false;
            save.disabled = false;
            message.textContent = "Arraste ou use as setas; a alça redimensiona.";
        });
        image.addEventListener("error", () => {
            message.textContent = "Não foi possível carregar o frame. Verifique a fonte e tente novamente.";
        });
        use.addEventListener("click", () => {
            if (channelId !== id || sourceKind !== kind || sourceKey !== key || contextRevision !== editorRevision) {
                message.textContent = "O canal mudou; abra o seletor novamente.";
                return;
            }
            areas = copyAreas(draft);
            style.value = "gameplay";
            render();
            close();
        });
        save.addEventListener("click", async () => {
            if (channelId !== id || sourceKind !== kind || sourceKey !== key || contextRevision !== editorRevision) {
                message.textContent = "O canal mudou; abra o seletor novamente.";
                return;
            }
            busy = true;
            save.disabled = true;
            use.disabled = true;
            try {
                const result = await requestJson(`/api/studio/channels/${id}/gameplay-layout`, {
                    method: "POST", body: JSON.stringify({ ...draft, enabled: true }),
                });
                if (channelId !== id || sourceKind !== kind || sourceKey !== key || contextRevision !== editorRevision) {
                    throw new Error("O conteúdo mudou; abra o seletor novamente.");
                }
                saved = result.layout;
                loadError = null;
                areas = copyAreas(saved);
                style.value = "gameplay";
                render();
                busy = false;
                close();
                notify("Preset do canal salvo.");
            } catch (error) {
                message.textContent = error.message;
                busy = false;
                save.disabled = false;
                use.disabled = false;
            }
        });
        image.src = `/api/studio/channels/${id}/gameplay-frame?kind=${kind}&at=${Date.now()}`;
        draw();
        overlay.querySelector("[data-close]").focus();
    });

    return {
        async activate(id, context) {
            const nextKind = context?.is_live ? "live" : context?.content_type === "vod" ? "vod" : null;
            const nextKey = context?.stream_or_video_url || null;
            if (id !== channelId || nextKind !== sourceKind || nextKey !== sourceKey) {
                contextRevision += 1;
                if (closeEditor) closeEditor(true);
            }
            sourceKind = nextKind;
            sourceKey = nextKey;
            if (channelId === id) {
                render();
                return;
            }
            const current = ++revision;
            if (closeEditor) closeEditor(true);
            channelId = id;
            saved = null;
            loadError = null;
            areas = copyAreas(DEFAULT_AREAS);
            style.value = "fullscreen";
            style.disabled = Boolean(id);
            render();
            if (!id) return;
            try {
                const result = await requestJson(`/api/studio/channels/${id}/gameplay-layout`);
                if (revision !== current) return;
                saved = result.layout;
                if (saved) {
                    areas = copyAreas(saved);
                    style.value = saved.enabled ? "gameplay" : "fullscreen";
                }
                render();
            } catch (error) {
                if (revision === current) {
                    loadError = `Não foi possível carregar o preset: ${error.message}`;
                    notify(loadError, "error");
                }
            } finally {
                if (revision === current) {
                    style.disabled = false;
                    render();
                }
            }
        },
        captureOptions() {
            if (style.disabled) throw new Error("Aguarde o carregamento do preset do canal.");
            return { capture_style: style.value, frame_areas: style.value === "gameplay" ? copyAreas(areas) : null };
        },
    };
}
