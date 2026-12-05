import { drawGameplay, gameplayPreEditor } from "./gameplay_preeditor.js";
import { mountOfficialEditor } from "./official_editor_modal.js";

const OPENREEL_URL = "/static/vendor/openreel/index.html";

async function uploadEditedVideo(clipId, blob) {
    const formData = new FormData();
    const extension = blob.type.includes("mp4") ? "mp4" : "webm";
    formData.append("video", blob, `edited_${clipId}.${extension}`);
    const response = await fetch(`/api/clips/${encodeURIComponent(clipId)}/save-edited`, {
        method: "POST", body: formData,
    });
    const result = await response.json();
    if (!response.ok || result.status !== "ok") {
        throw new Error(result.error?.message || "Não foi possível salvar o vídeo editado.");
    }
    return result.data;
}

async function openEmbeddedEditor(payload) {
    const container = document.createElement("div");
    container.className = "openreel-embedded";
    const iframe = document.createElement("iframe");
    iframe.title = "OpenReel Video";
    iframe.src = `${OPENREEL_URL}#/editor`;
    const status = document.createElement("p");
    status.className = "openreel-embedded-status";
    status.setAttribute("role", "status");
    status.textContent = "Carregando OpenReel…";
    if (payload.analysisPanel?.children.length) {
        const analysis = document.createElement("details");
        analysis.className = "openreel-analysis";
        const label = document.createElement("summary");
        label.textContent = "Informações da análise";
        analysis.append(label, payload.analysisPanel);
        container.append(analysis);
    }
    container.append(iframe, status);
    const controller = new AbortController();
    let closed = false;
    let busy = false;
    let observer = null;
    let timer = null;
    let frameDocument = null;
    let pendingExport = null;
    let importStarted = false;

    const setStatus = (message) => { if (!closed) status.textContent = message; };
    const currentDocument = () => {
        const frameWindow = iframe.contentWindow;
        if (!frameWindow || frameWindow.location.origin !== location.origin
            || frameWindow.location.pathname !== OPENREEL_URL) {
            throw new Error("O OpenReel saiu do endereço local esperado.");
        }
        return frameWindow.document;
    };
    const close = () => {
        if (closed || busy) return;
        closed = true;
        controller.abort();
        observer?.disconnect();
        clearTimeout(timer);
        frameDocument?.removeEventListener("click", captureExport, true);
        document.removeEventListener("keydown", onKeyDown);
        unmount();
    };
    const onKeyDown = (event) => {
        if (event.key === "Escape" && !document.querySelector("#editor-modal-root .editor-overlay")) close();
    };
    const saveExport = async () => {
        if (!pendingExport || busy) return;
        busy = true;
        setStatus("Salvando vídeo editado no clipe…");
        try {
            const saved = await uploadEditedVideo(payload.clipId, pendingExport);
            payload.onSaved?.(saved);
            pendingExport = null;
            setStatus("Vídeo editado salvo no clipe.");
        } catch (error) {
            setStatus(`${error.message || "Falha ao salvar o vídeo."} Clique em Salvar no Clipe para tentar novamente.`);
        } finally {
            busy = false;
        }
    };
    const captureExport = (event) => {
        const anchor = event.target.closest?.("a[download]");
        if (!anchor || !anchor.href.startsWith("blob:")
            || !/\.(mp4|webm)$/i.test(anchor.download)) return;
        event.preventDefault();
        event.stopImmediatePropagation();
        if (busy) {
            setStatus("Aguarde o salvamento da exportação anterior.");
            return;
        }
        busy = true;
        const type = anchor.download.toLowerCase().endsWith(".webm") ? "video/webm" : "video/mp4";
        setStatus("Recebendo vídeo exportado…");
        void fetch(anchor.href).then((response) => {
            if (!response.ok) throw new Error("Não foi possível ler o vídeo exportado.");
            return response.blob();
        }).then((blob) => {
            if (!blob.size) throw new Error("O vídeo exportado está vazio.");
            pendingExport = new Blob([blob], { type });
            busy = false;
            return saveExport();
        }).catch((error) => {
            busy = false;
            setStatus(error.message || "Não foi possível receber o vídeo exportado.");
        });
    };
    const openExport = () => {
        if (busy) return;
        if (pendingExport) {
            void saveExport();
            return;
        }
        try {
            const button = currentDocument().querySelector("[data-editor-export-control]");
            if (!button || button.disabled || button.dataset.exportState !== "idle") {
                throw new Error("O controle de exportação ainda não está disponível.");
            }
            button.click();
            setStatus("Exporte em MP4 ou WebM usando a opção de download do OpenReel.");
        } catch (error) {
            setStatus(error.message || "Não foi possível abrir a exportação.");
        }
    };
    const unmount = mountOfficialEditor(container, {
        name: "OpenReel Video", title: payload.title, onSave: openExport, onClose: close,
    });
    document.addEventListener("keydown", onKeyDown);

    iframe.addEventListener("load", () => {
        if (closed) return;
        observer?.disconnect();
        clearTimeout(timer);
        frameDocument?.removeEventListener("click", captureExport, true);
        try {
            frameDocument = currentDocument();
            frameDocument.addEventListener("click", captureExport, true);
            if (importStarted) {
                setStatus("O OpenReel foi recarregado. Confira o vídeo no projeto antes de exportar.");
                return;
            }
            const tryImport = () => {
                const timeline = frameDocument.querySelector('[data-testid="timeline-tracks-scroll"]');
                if (!timeline || importStarted) return;
                importStarted = true;
                const importDocument = frameDocument;
                observer?.disconnect();
                clearTimeout(timer);
                void (async () => {
                    try {
                        setStatus(payload.gameplayLayout ? "Preparando composição Gameplay…" : "Carregando vídeo do clipe…");
                        const url = payload.originalMediaUrl || payload.mediaUrl;
                        if (new URL(url, location.href).origin !== location.origin) {
                            throw new Error("O vídeo de origem deve ser local.");
                        }
                        const response = payload.gameplayLayout
                            ? await fetch(`/api/clips/${encodeURIComponent(payload.clipId)}/gameplay-preview`, {
                                method: "POST", headers: { "Content-Type": "application/json" },
                                body: JSON.stringify(payload.gameplayLayout), signal: controller.signal,
                            })
                            : await fetch(url, { signal: controller.signal });
                        if (!response.ok) {
                            const result = await response.json().catch(() => null);
                            throw new Error(result?.error?.message || `Falha ao carregar o vídeo (${response.status}).`);
                        }
                        const blob = await response.blob();
                        if (!blob.size) throw new Error("O vídeo de origem está vazio.");
                        if (closed) return;
                        if (currentDocument() !== importDocument || !timeline.isConnected) {
                            throw new Error("O OpenReel foi recarregado durante a importação.");
                        }
                        const frameWindow = iframe.contentWindow;
                        const extension = payload.gameplayLayout ? "mp4"
                            : new URL(url, location.href).pathname.split(".").pop().toLowerCase();
                        if (!["mp4", "m4v", "mov", "webm"].includes(extension)) {
                            throw new Error("Formato de vídeo não suportado para importação.");
                        }
                        const file = new frameWindow.File([blob], `clip_${payload.clipId}.${extension}`, {
                            type: blob.type || (extension === "webm" ? "video/webm" : "video/mp4"),
                        });
                        const transfer = new frameWindow.DataTransfer();
                        transfer.items.add(file);
                        const rect = timeline.getBoundingClientRect();
                        timeline.dispatchEvent(new frameWindow.DragEvent("drop", {
                            bubbles: true, cancelable: true, dataTransfer: transfer,
                            clientX: rect.left, clientY: rect.top,
                        }));
                        setStatus("Vídeo enviado à timeline. Confirme a importação no OpenReel.");
                    } catch (error) {
                        if (!closed) setStatus(error.message || "Não foi possível importar o vídeo.");
                    }
                })();
            };
            observer = new MutationObserver(tryImport);
            observer.observe(frameDocument.documentElement, { childList: true, subtree: true });
            timer = setTimeout(() => {
                observer.disconnect();
                setStatus("A timeline não ficou disponível. Importe o vídeo manualmente no OpenReel.");
            }, 30000);
            tryImport();
        } catch (error) {
            setStatus(error.message || "Não foi possível acessar o OpenReel local.");
        }
    });
    return container;
}

function drawVideoFrame(context, video, canvas, options) {
    const { width, height } = canvas;
    context.fillStyle = "#05070b";
    context.fillRect(0, 0, width, height);
    if (options.layout && options.vertical) {
        drawGameplay(context, video, width, height, options.layout);
    } else {
        const sourceRatio = video.videoWidth / video.videoHeight;
        const targetRatio = width / height;
        let drawWidth = width;
        let drawHeight = height;
        if (options.vertical ? sourceRatio > targetRatio : sourceRatio <= targetRatio) {
            drawWidth = height * sourceRatio;
        } else {
            drawHeight = width / sourceRatio;
        }
        context.drawImage(video, (width - drawWidth) / 2, (height - drawHeight) / 2, drawWidth, drawHeight);
    }
    if (options.caption) {
        context.font = `700 ${Math.round(width * 0.045)}px system-ui, sans-serif`;
        context.textAlign = "center";
        context.textBaseline = "bottom";
        context.lineWidth = Math.max(3, Math.round(width * 0.008));
        context.strokeStyle = "rgba(0, 0, 0, 0.9)";
        context.fillStyle = "#ffffff";
        context.strokeText(options.caption, width / 2, height * 0.92, width * 0.86);
        context.fillText(options.caption, width / 2, height * 0.92, width * 0.86);
    }
}

function buildEditorModal() {
    const overlay = document.createElement("div");
    overlay.className = "official-editor-content";
    overlay.innerHTML = `
        <section class="reel-editor-modal">
            <header class="reel-toolbar">
                <h2 id="reel-title">Editor de vídeo</h2>
                <button class="secondary-button" type="button" data-undo disabled>Desfazer</button>
                <button class="secondary-button" type="button" data-redo disabled>Refazer</button>
                <button class="secondary-button" type="button" data-zoom-out aria-label="Diminuir zoom">−</button>
                <output data-zoom>100%</output>
                <button class="secondary-button" type="button" data-zoom-in aria-label="Aumentar zoom">+</button>
                <button class="primary-button" type="submit" form="reel-edit-form" data-export>Exportar Vídeo Editado</button>
                <button class="btn-icon-close" type="button" data-close-editor title="Fechar" aria-label="Fechar"><i class="fa-solid fa-xmark" aria-hidden="true"></i></button>
            </header>
            <div class="reel-workspace">
                <nav class="reel-sidebar" aria-label="Ferramentas de vídeo">
                    <button type="button" data-tab="trim" aria-pressed="true">Corte / Trim</button>
                    <button type="button" data-tab="layout" aria-pressed="false">Layout Gameplay</button>
                    <button type="button" data-tab="text" aria-pressed="false">Textos / Legendas</button>
                    <button type="button" data-tab="audio" aria-pressed="false">Áudio</button>
                    <button type="button" data-tab="ratio" aria-pressed="false">Proporção</button>
                </nav>
                <form id="reel-edit-form" class="reel-controls">
                    <section data-panel="trim">
                        <h3>Corte / Trim</h3>
                        <label class="field-label">Início (s)<input name="start" type="number" min="0" step="0.1"></label>
                        <label class="field-label">Fim (s)<input name="end" type="number" min="0" step="0.1"></label>
                    </section>
                    <section data-panel="layout" hidden>
                        <h3>Layout Gameplay</h3>
                        <p data-layout-status></p>
                        <button class="secondary-button" type="button" data-edit-layout>Selecionar áreas</button>
                    </section>
                    <section data-panel="text" hidden>
                        <h3>Texto / Legenda</h3>
                        <label class="field-label">Texto sobre todo o vídeo<input name="caption" type="text" maxlength="120"></label>
                    </section>
                    <section data-panel="audio" hidden>
                        <h3>Áudio</h3>
                        <label class="field-label">Volume <input name="volume" type="range" min="0" max="100" value="100"></label>
                    </section>
                    <section data-panel="ratio" hidden>
                        <h3>Proporção</h3>
                        <label class="field-label">Formato
                            <select name="ratio"><option value="vertical">9:16 Vertical</option><option value="horizontal">16:9 Horizontal</option></select>
                        </label>
                        <p>O layout Gameplay é aplicado ao formato vertical.</p>
                    </section>
                </form>
                <div class="reel-preview">
                    <div class="reel-source"><p>Vídeo de origem</p><video controls playsinline preload="metadata"></video></div>
                    <div class="reel-output"><p>Prévia da exportação</p><canvas aria-label="Prévia do vídeo editado"></canvas></div>
                </div>
            </div>
            <footer class="reel-footer"><p class="editor-status" role="status" aria-live="polite">Carregando vídeo…</p><progress data-progress aria-label="Renderização em andamento" hidden></progress></footer>
        </section>`;
    return overlay;
}

export class OpenReelAdapter {
    async open(payload) {
        if (!payload?.clipId || !payload?.mediaUrl) {
            throw new TypeError("O editor de vídeo precisa de clipId e mediaUrl.");
        }
        if (!payload.useTrimEditor) {
            const build = await fetch(OPENREEL_URL, { method: "HEAD", cache: "no-store" });
            if (build.ok) {
                if (!build.headers.get("content-type")?.includes("text/html")) {
                    throw new Error("O build local do OpenReel não contém um HTML válido.");
                }
                return openEmbeddedEditor(payload);
            }
            if (build.status !== 404) {
                throw new Error(`Não foi possível verificar o build do OpenReel (${build.status}).`);
            }
        }

        const overlay = buildEditorModal();
        const find = (selector) => overlay.querySelector(selector);
        const unmount = mountOfficialEditor(overlay, {
            name: "Editor de vídeo (FFmpeg)", title: payload.title,
            onSave: () => find("[data-export]").click(),
            onClose: () => close(),
        });
        const video = find("video");
        const form = find("form");
        if (payload.analysisPanel) form.append(payload.analysisPanel);
        const status = find(".editor-status");
        const canvas = find("canvas");
        const context = canvas.getContext("2d");
        let layout = payload.gameplayLayout || null;
        let zoom = 1;
        let frame = 0;
        let busy = false;
        let closed = false;
        let history = [];
        let historyIndex = -1;
        const fields = ["start", "end", "caption", "volume", "ratio"];
        form.elements.start.value = String(payload.startSec ?? 0);
        form.elements.ratio.value = layout ? "vertical" : "horizontal";
        video.src = payload.mediaUrl;
        if (payload.thumbnailUrl) video.poster = payload.thumbnailUrl;

        const snapshot = () => ({
            fields: Object.fromEntries(fields.map((name) => [name, form.elements[name].value])),
            layout: layout ? structuredClone(layout) : null,
        });
        const updateControls = () => {
            find("[data-undo]").disabled = historyIndex <= 0;
            find("[data-redo]").disabled = historyIndex >= history.length - 1;
            find("[data-layout-status]").textContent = layout
                ? "Áreas selecionadas. O layout aparece na exportação 9:16."
                : "Nenhum layout selecionado. Selecione as áreas para ativá-lo.";
            video.volume = Number(form.elements.volume.value) / 100;
        };
        const record = () => {
            const value = snapshot();
            if (historyIndex >= 0 && JSON.stringify(history[historyIndex]) === JSON.stringify(value)) return;
            history = history.slice(0, historyIndex + 1);
            history.push(value);
            if (history.length > 50) history.shift();
            historyIndex = history.length - 1;
            updateControls();
        };
        const restore = (index) => {
            historyIndex = index;
            const saved = history[index];
            fields.forEach((name) => { form.elements[name].value = saved.fields[name]; });
            layout = saved.layout ? structuredClone(saved.layout) : null;
            updateControls();
        };
        const close = () => {
            if (busy || closed) return;
            closed = true;
            cancelAnimationFrame(frame);
            video.pause();
            video.removeAttribute("src");
            video.load();
            document.removeEventListener("keydown", onKeyDown);
            unmount();
        };
        const onKeyDown = (event) => {
            if (event.key === "Escape" && !document.querySelector("#editor-modal-root .editor-overlay")) close();
        };
        document.addEventListener("keydown", onKeyDown);
        find("[data-close-editor]").addEventListener("click", close);
        overlay.addEventListener("click", (event) => { if (event.target === overlay) close(); });
        overlay.querySelectorAll("[data-tab]").forEach((button) => button.addEventListener("click", () => {
            overlay.querySelectorAll("[data-tab]").forEach((tab) => tab.setAttribute("aria-pressed", String(tab === button)));
            overlay.querySelectorAll("[data-panel]").forEach((panel) => { panel.hidden = panel.dataset.panel !== button.dataset.tab; });
        }));
        find("[data-undo]").addEventListener("click", () => { if (historyIndex > 0) restore(historyIndex - 1); });
        find("[data-redo]").addEventListener("click", () => { if (historyIndex < history.length - 1) restore(historyIndex + 1); });
        const updateZoom = () => {
            find("[data-zoom]").textContent = `${Math.round(zoom * 100)}%`;
            canvas.style.width = `${zoom * 100}%`;
        };
        find("[data-zoom-out]").addEventListener("click", () => { zoom = Math.max(0.5, zoom - 0.25); updateZoom(); });
        find("[data-zoom-in]").addEventListener("click", () => { zoom = Math.min(2, zoom + 0.25); updateZoom(); });
        fields.forEach((name) => form.elements[name].addEventListener("change", record));
        form.elements.volume.addEventListener("input", updateControls);
        video.addEventListener("loadedmetadata", () => {
            form.elements.end.value = String(payload.endSec ?? video.duration);
            if (payload.useTrimEditor && Number(payload.startSec) < video.duration) {
                video.currentTime = Number(payload.startSec);
            }
            status.textContent = "Ajuste o intervalo e exporte o trecho.";
            record();
        }, { once: true });
        video.addEventListener("loadedmetadata", () => {
            if (Number(form.elements.end.value) > video.duration) {
                form.elements.end.value = String(video.duration);
            }
        });
        video.addEventListener("error", () => { if (!closed) status.textContent = "Não foi possível carregar o vídeo."; });
        video.addEventListener("timeupdate", () => {
            if (Number(form.elements.end.value) > 0 && video.currentTime >= Number(form.elements.end.value) && !video.paused && !busy) video.pause();
        });
        find("[data-edit-layout]").addEventListener("click", () => {
            try {
                gameplayPreEditor.open({
                    clipId: payload.clipId, mediaUrl: payload.originalMediaUrl || payload.mediaUrl,
                    gameplayCrop: layout?.gameplay_crop, facecamCrop: layout?.facecam_crop,
                    splitRatio: layout?.split_ratio ?? payload.gameplaySplitRatio ?? 1 / 3,
                    onConfirm: (saved) => {
                        if (payload.originalMediaUrl && video.src !== new URL(payload.originalMediaUrl, location.href).href) {
                            video.src = payload.originalMediaUrl;
                            payload.mediaUrl = payload.originalMediaUrl;
                        }
                        layout = saved;
                        payload.onLayoutSaved?.(saved);
                        form.elements.ratio.value = "vertical";
                        record();
                    },
                });
            } catch (error) {
                status.textContent = error.message;
            }
        });
        const paint = () => {
            if (closed) return;
            if (context && video.readyState >= 2 && video.videoWidth && video.videoHeight) {
                const vertical = form.elements.ratio.value === "vertical";
                const width = vertical ? 270 : 480;
                const height = vertical ? 480 : 270;
                if (canvas.width !== width || canvas.height !== height) {
                    canvas.width = width;
                    canvas.height = height;
                }
                drawVideoFrame(context, video, canvas, {
                    vertical, layout, caption: form.elements.caption.value.trim(),
                });
            }
            frame = requestAnimationFrame(paint);
        };
        paint();
        form.addEventListener("submit", async (event) => {
            event.preventDefault();
            const start = Number(form.elements.start.value);
            const end = Number(form.elements.end.value);
            if (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || end <= start
                || !Number.isFinite(video.duration) || end > video.duration) {
                status.textContent = "Informe um intervalo válido dentro da duração do vídeo.";
                return;
            }
            busy = true;
            const controls = [...overlay.querySelectorAll("button, input, select")];
            const disabledStates = controls.map((control) => control.disabled);
            controls.forEach((control) => { control.disabled = true; });
            video.controls = false;
            video.pause();
            find("[data-progress]").hidden = false;
            try {
                status.textContent = "Renderizando MP4 com FFmpeg; aguarde…";
                const vertical = form.elements.ratio.value === "vertical";
                const response = await fetch(`/api/clips/${encodeURIComponent(payload.clipId)}/render-composition`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({
                        gameplay_crop: vertical ? layout?.gameplay_crop ?? null : null,
                        facecam_crop: vertical ? layout?.facecam_crop ?? null : null,
                        split_ratio: vertical && layout ? layout.split_ratio ?? 1 / 3 : null,
                        trim_start: start, trim_end: end,
                        overlay_text: form.elements.caption.value.trim(),
                        vertical, volume: Number(form.elements.volume.value) / 100,
                        source: !payload.originalMediaUrl || payload.mediaUrl === payload.originalMediaUrl
                            ? "original" : "edited",
                    }),
                });
                const result = await response.json();
                if (!response.ok || result.status !== "ok") {
                    throw new Error(result.error?.message || "Falha ao renderizar o vídeo.");
                }
                const clip = result.data.clip;
                if (layout && vertical) {
                    payload.onLayoutSaved?.({
                        gameplay_crop: clip.media.gameplay_crop,
                        facecam_crop: clip.media.facecam_crop,
                    });
                }
                status.textContent = "Vídeo editado salvo com sucesso.";
                payload.onSaved?.({ clip, media_url: clip.media.edited_video });
                busy = false;
                close();
            } catch (error) {
                status.textContent = error.message || "Falha ao exportar o vídeo.";
                busy = false;
                controls.forEach((control, index) => { control.disabled = disabledStates[index]; });
                video.controls = true;
                find("[data-progress]").hidden = true;
            }
        });
        updateZoom();
        updateControls();
        video.load();
        return overlay;
    }
}

export const openReelAdapter = new OpenReelAdapter();
