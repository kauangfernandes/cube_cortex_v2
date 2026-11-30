import { mountOfficialEditor } from "./official_editor_modal.js";

const PRESET_PREFIX = "cube-konva-preset:";
const SIZES = {
    vertical: { width: 360, height: 640 },
    horizontal: { width: 640, height: 360 },
    square: { width: 360, height: 360 },
};

async function requestJson(url, options = {}) {
    const response = await fetch(url, options);
    const result = await response.json();
    if (!response.ok || result.status !== "ok") {
        throw new Error(result.error?.message || "A operação do editor falhou.");
    }
    return result.data;
}

function loadImage(url) {
    return new Promise((resolve, reject) => {
        const image = new Image();
        image.crossOrigin = "anonymous";
        image.onload = () => resolve(image);
        image.onerror = () => reject(new Error("Não foi possível carregar a imagem de fundo."));
        image.src = url;
    });
}

async function loadKonva() {
    if (globalThis.Konva) return globalThis.Konva;
    await new Promise((resolve, reject) => {
        const script = document.createElement("script");
        script.src = "/static/vendor/konva/konva.min.js";
        script.onload = resolve;
        script.onerror = () => {
            script.remove();
            reject(new Error("Não foi possível carregar o Konva.js local."));
        };
        document.head.append(script);
    });
    if (!globalThis.Konva) throw new Error("O bundle local do Konva.js é inválido.");
    return globalThis.Konva;
}

export class KonvaAdapter {
    constructor() {
        this.closeEditor = null;
    }

    abrir(corte, opcoes = {}) {
        return this.open({
            ...opcoes,
            clipId: corte.id,
            imageUrl: corte.thumbnail_url,
            mediaUrl: corte.file_url,
            channelId: corte.channel_id,
            title: corte.title,
            platform: corte.platform,
        });
    }

    fechar() {
        this.closeEditor?.();
    }

    async open(payload) {
        if (!payload?.clipId) throw new TypeError("O editor precisa do ID do clipe.");
        const Konva = await loadKonva();
        this.fechar();

        const overlay = document.createElement("div");
        overlay.className = "official-editor-content";
        overlay.innerHTML = `
            <section class="konva-modal" id="modalKonvaEditor">
                <header class="konva-toolbar">
                    <h2 id="konva-title">Estúdio de capa</h2>
                    <div class="konva-toolbar-actions">
                        <button class="secondary-button" type="button" data-undo disabled title="Desfazer">↶ Desfazer</button>
                        <button class="secondary-button" type="button" data-redo disabled title="Refazer">↷ Refazer</button>
                        <label class="konva-toolbar-label">Posição
                            <select data-align aria-label="Alinhar ou posicionar camada">
                                <option value="">Alinhar</option><option value="left">Esquerda</option><option value="center">Centro horizontal</option><option value="right">Direita</option>
                                <option value="top">Topo</option><option value="middle">Centro vertical</option><option value="bottom">Base</option>
                            </select>
                        </label>
                        <button class="secondary-button" type="button" data-flip>Espelhar</button>
                        <button class="secondary-button" type="button" data-effects>Filtros / Efeitos</button>
                        <label class="konva-toolbar-label">Tamanho
                            <select data-ratio aria-label="Tamanho da capa">
                                <option value="vertical">1080×1920 Shorts / Reels</option>
                                <option value="horizontal">1920×1080 YouTube</option>
                                <option value="square">1080×1080 Square</option>
                            </select>
                        </label>
                        <button class="primary-button" type="button" data-save>Salvar Capa</button>
                    </div>
                    <button class="icon-button" type="button" data-close-editor aria-label="Fechar editor">×</button>
                </header>
                <div class="konva-editor-content">
                    <nav class="konva-sidebar" aria-label="Ferramentas da capa">
                        <button type="button" data-tab="templates" class="is-active" aria-pressed="true"><i class="fa-solid fa-table-cells-large" aria-hidden="true"></i><span>Templates</span></button>
                        <button type="button" data-tab="text" aria-pressed="false"><i class="fa-solid fa-font" aria-hidden="true"></i><span>Texto</span></button>
                        <button type="button" data-tab="photos" aria-pressed="false"><i class="fa-regular fa-image" aria-hidden="true"></i><span>Fotos</span></button>
                        <button type="button" data-tab="elements" aria-pressed="false"><i class="fa-solid fa-shapes" aria-hidden="true"></i><span>Elementos</span></button>
                        <button type="button" data-tab="draw" aria-pressed="false"><i class="fa-solid fa-pen" aria-hidden="true"></i><span>Desenhar</span></button>
                        <button type="button" data-tab="upload" aria-pressed="false"><i class="fa-solid fa-upload" aria-hidden="true"></i><span>Upload</span></button>
                        <button type="button" data-tab="background" aria-pressed="false"><i class="fa-solid fa-fill-drip" aria-hidden="true"></i><span>Fundo</span></button>
                        <button type="button" data-tab="layers" aria-pressed="false"><i class="fa-solid fa-layer-group" aria-hidden="true"></i><span>Camadas</span></button>
                    </nav>
                    <aside class="konva-controls">
                        <section data-panel="templates">
                            <h3>Templates</h3><p class="muted-copy">Reutilize o layout deste canal.</p>
                            <button class="secondary-button full-width" type="button" data-template="reaction">Template Reação</button>
                            <button class="secondary-button full-width" type="button" data-template="victory">Template Vitória</button>
                            <button class="secondary-button full-width" type="button" data-template="news">Template Notícia</button>
                            <button class="secondary-button full-width" type="button" data-save-preset>Salvar Preset (JSON)</button>
                            <button class="secondary-button full-width" type="button" data-load-preset>Carregar Preset</button>
                            <label class="field-label">Plataforma para hashtags
                                <select data-platform><option value="YT">YouTube</option><option value="TTK">TikTok</option><option value="IG">Instagram</option><option value="Twitch">Twitch</option><option value="Kick">Kick</option></select>
                            </label>
                            <button class="secondary-button full-width" type="button" data-hashtags>Gerar hashtags</button>
                            <div class="konva-hashtags" data-hashtag-results aria-live="polite"></div>
                        </section>
                        <section data-panel="text" hidden>
                            <h3>Texto</h3><p class="muted-copy">Dê dois cliques no texto para editar.</p>
                            <button class="secondary-button full-width" type="button" data-add-text>+ Texto viral</button>
                        </section>
                        <section data-panel="photos" hidden>
                            <h3>Fotos / Frame do vídeo</h3>
                            <button class="secondary-button full-width" type="button" data-frames>Capturar outro frame</button>
                            <div class="konva-frames" data-frame-list aria-label="Frames do corte"></div>
                            <h4>Filtros do fundo</h4>
                            <label class="field-label">Brilho<input data-filter="brightness" type="range" min="-1" max="1" value="0" step="0.05"></label>
                            <label class="field-label">Contraste<input data-filter="contrast" type="range" min="-100" max="100" value="0" step="1"></label>
                            <label class="field-label">Saturação<input data-filter="saturation" type="range" min="-2" max="2" value="0" step="0.05"></label>
                            <label class="field-label">Desfoque<input data-filter="blur" type="range" min="0" max="20" value="0" step="1"></label>
                        </section>
                        <section data-panel="elements" hidden>
                            <h3>Elementos</h3>
                            <div class="konva-control-group"><button class="secondary-button" type="button" data-add-arrow>+ Seta</button><button class="secondary-button" type="button" data-add-circle>+ Círculo</button></div>
                            <label class="field-label">Selo<select data-badge><option>AO VIVO</option><option>CLIPADO</option><option>INSANO</option><option>NOVO</option></select></label>
                            <button class="secondary-button full-width" type="button" data-add-badge>+ Selo / Badge</button>
                            <label class="field-label">Reação<select data-emoji><option>😱</option><option>🔥</option><option>💀</option><option>😂</option><option>🚨</option></select></label>
                            <button class="secondary-button full-width" type="button" data-add-emoji>+ Emoji / Reação</button>
                        </section>
                        <section data-panel="draw" hidden>
                            <h3>Desenhar</h3><p class="muted-copy">Ative o pincel e arraste sobre a capa.</p>
                            <label class="field-label">Cor<input data-draw-color type="color" value="#00e5ff"></label>
                            <label class="field-label">Espessura<input data-draw-width type="range" min="2" max="30" value="6"></label>
                            <button class="secondary-button full-width" type="button" data-draw-toggle aria-pressed="false">Ativar pincel</button>
                        </section>
                        <section data-panel="upload" hidden>
                            <h3>Upload</h3><label class="field-label">Imagem local<input data-upload type="file" accept="image/*"></label>
                        </section>
                        <section data-panel="background" hidden>
                            <h3>Fundo</h3>
                            <label class="field-label">Cor sólida<input data-background-color type="color" value="#10141d"></label>
                            <button class="secondary-button full-width" type="button" data-solid>Aplicar cor sólida</button>
                            <button class="secondary-button full-width" type="button" data-gradient>Gradiente ciano / roxo</button>
                            <button class="secondary-button full-width" type="button" data-remove-photo>Remover imagem de fundo</button>
                        </section>
                        <section data-panel="layers" hidden>
                            <h3>Camadas</h3><div class="konva-layer-list" data-layer-list></div>
                            <button class="secondary-button full-width" type="button" data-delete>Excluir seleção</button>
                        </section>
                    </aside>
                    <div class="konva-preview" data-preview>
                        <div class="konva-stage-frame" data-stage-frame><div class="konva-stage-mount" data-stage></div><div class="konva-guide konva-guide-vertical" data-guide-x hidden></div><div class="konva-guide konva-guide-horizontal" data-guide-y hidden></div></div>
                    </div>
                </div>
                <footer class="konva-footer">
                    <p class="editor-status" data-status role="status" aria-live="polite">Capa pronta para edição.</p>
                    <button class="secondary-button" type="button" data-download>Baixar PNG</button>
                    <div class="konva-zoom"><button type="button" data-zoom-out aria-label="Diminuir zoom">−</button><output data-zoom-value>100%</output><button type="button" data-zoom-in aria-label="Aumentar zoom">+</button></div>
                </footer>
            </section>`;
        const find = (selector) => overlay.querySelector(selector);
        const unmount = mountOfficialEditor(overlay, {
            name: "Konva Studio", title: payload.title,
            onSave: () => find("[data-save]").click(),
            onClose: () => close(),
        });
        const mount = find("[data-stage]");
        const frame = find("[data-stage-frame]");
        const preview = find("[data-preview]");
        const status = find("[data-status]");
        const ratio = find("[data-ratio]");
        const sliders = [...overlay.querySelectorAll("[data-filter]")];
        const presetKey = `${PRESET_PREFIX}${payload.channelId ?? "sem-canal"}`;
        const platform = { youtube: "YT", tiktok: "TTK", instagram: "IG", twitch: "Twitch", kick: "Kick" }[payload.platform];
        if (platform) find("[data-platform]").value = platform;
        let closed = false;
        let imageVersion = 0;
        let currentImage = null;
        let zoom = 1;
        let drawing = false;
        let activeLine = null;
        let drawLayer = null;
        const history = [];
        let historyIndex = -1;
        let stage = new Konva.Stage({ container: mount, ...SIZES.vertical });
        const backgroundLayer = new Konva.Layer({ name: "editor-background" });
        const elements = new Konva.Layer({ name: "editor-elements" });
        backgroundLayer.add(new Konva.Rect({ name: "backdrop", ...SIZES.vertical, fill: "#10141d", listening: false }));
        backgroundLayer.add(new Konva.Image({ name: "background editable", draggable: true, visible: false }));
        stage.add(backgroundLayer, elements);
        let background;
        let itemLayer;
        let transformer;

        function setStatus(message, isError = false) {
            status.textContent = message;
            status.classList.toggle("is-error", isError);
        }

        function fitPreview() {
            if (closed) return;
            const width = Math.max(1, preview.clientWidth - 32);
            const height = Math.max(1, preview.clientHeight - 32);
            const scale = Math.min(1, width / stage.width(), height / stage.height()) * zoom;
            frame.style.width = `${stage.width() * scale}px`;
            frame.style.height = `${stage.height() * scale}px`;
            mount.style.transform = `scale(${scale})`;
        }

        function applyFilters() {
            if (!currentImage) return;
            background.clearCache();
            const values = Object.fromEntries(sliders.map((slider) => [slider.dataset.filter, Number(slider.value)]));
            background.brightness(values.brightness);
            background.contrast(values.contrast);
            background.saturation(values.saturation);
            background.blurRadius(values.blur);
            if (values.brightness || values.contrast || values.saturation || values.blur) {
                background.cache({ pixelRatio: 3 });
                background.filters([Konva.Filters.Brighten, Konva.Filters.Contrast, Konva.Filters.HSL, Konva.Filters.Blur]);
            } else {
                background.filters([]);
            }
            background.getLayer().batchDraw();
        }

        function fitBackground(visible = true) {
            const backdrop = stage.findOne(".backdrop");
            backdrop.size({ width: stage.width(), height: stage.height() });
            if (backdrop.fillLinearGradientColorStops()?.length) {
                backdrop.fillLinearGradientEndPoint({ x: stage.width(), y: stage.height() });
            }
            if (!currentImage) return;
            const scale = Math.max(stage.width() / currentImage.width, stage.height() / currentImage.height);
            const width = currentImage.width * scale;
            const height = currentImage.height * scale;
            background.setAttrs({
                image: currentImage, x: (stage.width() - width) / 2, y: (stage.height() - height) / 2,
                width, height, scaleX: 1, scaleY: 1, rotation: 0, visible,
            });
            applyFilters();
        }

        function bindStage() {
            background = stage.findOne(".background");
            itemLayer = stage.findOne(".editor-elements");
            transformer = new Konva.Transformer({
                borderStroke: "#00e5ff", anchorStroke: "#b47cff", anchorFill: "#111621",
                anchorSize: 9, rotateEnabled: true,
            });
            itemLayer.add(transformer);
            stage.on("click tap", (event) => {
                if (drawing) return;
                let selected = event.target;
                while (selected && selected !== stage && !selected.hasName("editable")) selected = selected.getParent();
                transformer.nodes(selected && selected !== stage ? [selected] : []);
                itemLayer.batchDraw();
                renderLayers();
            });
            stage.on("dblclick dbltap", (event) => {
                const node = event.target;
                if (node.getClassName() !== "Text" || !node.hasName("viral-text")) return;
                const value = window.prompt("Editar texto:", node.text());
                if (value !== null && value.trim() && value.trim() !== node.text()) {
                    node.text(value.trim());
                    recordHistory();
                }
                itemLayer.batchDraw();
            });
            stage.on("dragmove", (event) => {
                const node = event.target;
                if (!node.hasName("editable")) return;
                const bounds = node.getClientRect({ relativeTo: stage });
                const dx = stage.width() / 2 - (bounds.x + bounds.width / 2);
                const dy = stage.height() / 2 - (bounds.y + bounds.height / 2);
                find("[data-guide-x]").hidden = Math.abs(dx) > 5;
                find("[data-guide-y]").hidden = Math.abs(dy) > 5;
                if (Math.abs(dx) <= 5) node.x(node.x() + dx);
                if (Math.abs(dy) <= 5) node.y(node.y() + dy);
            });
            stage.on("dragend transformend", () => {
                find("[data-guide-x]").hidden = true;
                find("[data-guide-y]").hidden = true;
                recordHistory();
            });
            stage.on("mousedown touchstart", (event) => {
                if (!drawing) return;
                event.evt.preventDefault();
                const point = stage.getPointerPosition();
                if (!point) return;
                activeLine = new Konva.Line({
                    name: "editable drawing", points: [point.x, point.y], stroke: find("[data-draw-color]").value,
                    strokeWidth: Number(find("[data-draw-width]").value), lineCap: "round", lineJoin: "round",
                    draggable: false,
                });
                itemLayer.add(activeLine);
                transformer.nodes([]);
                transformer.moveToTop();
            });
            stage.on("mousemove touchmove", (event) => {
                if (!drawing || !activeLine) return;
                event.evt.preventDefault();
                const point = stage.getPointerPosition();
                if (!point) return;
                activeLine.points([...activeLine.points(), point.x, point.y]);
                itemLayer.batchDraw();
            });
            stage.on("mouseup touchend", () => {
                if (!activeLine) return;
                activeLine.draggable(true);
                activeLine = null;
                recordHistory();
            });
        }

        bindStage();
        function updateDrawingOverlay() {
            if (drawLayer) drawLayer.destroy();
            drawLayer = null;
            if (!drawing) return;
            drawLayer = new Konva.Layer();
            drawLayer.add(new Konva.Rect({
                width: stage.width(), height: stage.height(), fill: "rgba(0,0,0,0)",
            }));
            stage.add(drawLayer);
        }

        function snapshot() {
            transformer.remove();
            drawLayer?.remove();
            try {
                return {
                    stage: stage.toJSON(), image: currentImage, ratio: ratio.value,
                    filters: Object.fromEntries(sliders.map((slider) => [slider.dataset.filter, slider.value])),
                };
            } finally {
                itemLayer.add(transformer);
                if (drawLayer) stage.add(drawLayer);
                itemLayer.batchDraw();
            }
        }

        function recordHistory() {
            if (closed) return;
            const next = snapshot();
            const previous = history[historyIndex];
            if (previous && previous.stage === next.stage && previous.image === next.image
                && JSON.stringify(previous.filters) === JSON.stringify(next.filters)
                && previous.ratio === next.ratio) return;
            history.splice(historyIndex + 1);
            history.push(next);
            if (history.length > 50) history.shift();
            historyIndex = history.length - 1;
            find("[data-undo]").disabled = historyIndex <= 0;
            find("[data-redo]").disabled = true;
            renderLayers();
        }

        function restoreSnapshot(saved) {
            const restored = Konva.Node.create(saved.stage, document.createElement("div"));
            if (restored.getClassName() !== "Stage" || !restored.findOne(".background")
                || !restored.findOne(".backdrop") || !restored.findOne(".editor-elements")) {
                restored.destroy();
                throw new Error("O layout salvo não é compatível.");
            }
            imageVersion += 1;
            activeLine = null;
            stage.destroy();
            stage = restored;
            drawLayer = null;
            stage.container(mount);
            ratio.value = saved.ratio;
            sliders.forEach((slider) => { slider.value = saved.filters[slider.dataset.filter] ?? "0"; });
            currentImage = saved.image;
            bindStage();
            updateDrawingOverlay();
            background.image(currentImage);
            if (currentImage) applyFilters();
            fitPreview();
            stage.batchDraw();
            renderLayers();
        }

        function renderLayers() {
            const list = find("[data-layer-list]");
            list.replaceChildren();
            const nodes = itemLayer.getChildren().filter((node) => node !== transformer).slice().reverse();
            if (currentImage) nodes.push(background);
            if (!nodes.length) {
                const empty = document.createElement("p");
                empty.className = "muted-copy";
                empty.textContent = "Nenhuma camada adicionada.";
                list.append(empty);
                return;
            }
            nodes.forEach((node) => {
                const row = document.createElement("div");
                row.className = "konva-layer-row";
                row.classList.toggle("is-selected", transformer.nodes().includes(node));
                const name = document.createElement("button");
                name.type = "button";
                name.className = "konva-layer-name";
                name.textContent = node === background ? "Imagem de fundo"
                    : node.hasName("viral-text") ? node.text()
                    : node.hasName("template") ? "Template"
                    : node.hasName("badge") ? "Selo"
                    : node.hasName("emoji") ? "Emoji"
                    : node.hasName("drawing") ? "Desenho"
                    : node.getClassName() === "Arrow" ? "Seta" : "Círculo";
                name.addEventListener("click", () => {
                    transformer.nodes(node.visible() ? [node] : []);
                    itemLayer.batchDraw();
                    renderLayers();
                });
                row.append(name);
                const action = (label, text, callback) => {
                    const button = document.createElement("button");
                    button.type = "button";
                    button.setAttribute("aria-label", `${label}: ${name.textContent}`);
                    button.textContent = text;
                    button.addEventListener("click", callback);
                    row.append(button);
                };
                if (node !== background) {
                    action("Subir camada", "↑", () => { node.moveUp(); transformer.moveToTop(); recordHistory(); });
                    action("Descer camada", "↓", () => { node.moveDown(); transformer.moveToTop(); recordHistory(); });
                }
                action(node.visible() ? "Ocultar camada" : "Mostrar camada", node.visible() ? "◉" : "○", () => {
                    node.visible(!node.visible());
                    if (!node.visible() && transformer.nodes().includes(node)) transformer.nodes([]);
                    stage.batchDraw();
                    recordHistory();
                });
                action("Excluir camada", "×", () => {
                    transformer.nodes([node]);
                    deleteSelection();
                });
                list.append(row);
            });
        }

        const observer = new ResizeObserver(fitPreview);
        observer.observe(preview);
        fitPreview();

        function close() {
            if (closed) return;
            closed = true;
            imageVersion += 1;
            observer.disconnect();
            document.removeEventListener("keydown", onKeyDown);
            stage.destroy();
            unmount();
            if (thisAdapter.closeEditor === close) thisAdapter.closeEditor = null;
        }
        const thisAdapter = this;
        this.closeEditor = close;
        function deleteSelection() {
            const selected = transformer.nodes();
            if (!selected.length) return;
            if (selected.includes(background)) {
                imageVersion += 1;
                currentImage = null;
                background.image(null);
                background.clearCache();
                background.hide();
            } else {
                selected.forEach((node) => node.destroy());
            }
            transformer.nodes([]);
            stage.batchDraw();
            recordHistory();
        }
        function onKeyDown(event) {
            if (event.key === "Escape") close();
            if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z"
                && !["INPUT", "TEXTAREA", "SELECT"].includes(event.target.tagName)) {
                event.preventDefault();
                find(event.shiftKey ? "[data-redo]" : "[data-undo]").click();
            }
            if ((event.key === "Delete" || event.key === "Backspace")
                && !["INPUT", "TEXTAREA", "SELECT"].includes(event.target.tagName)) {
                event.preventDefault();
                deleteSelection();
            }
        }
        document.addEventListener("keydown", onKeyDown);
        find("[data-close-editor]").addEventListener("click", close);
        overlay.addEventListener("click", (event) => { if (event.target === overlay) close(); });
        find("[data-delete]").addEventListener("click", deleteSelection);
        find("[data-undo]").addEventListener("click", () => {
            if (historyIndex <= 0) return;
            try {
                restoreSnapshot(history[historyIndex - 1]);
                historyIndex -= 1;
                find("[data-undo]").disabled = historyIndex <= 0;
                find("[data-redo]").disabled = false;
            } catch (error) {
                setStatus(`Não foi possível desfazer: ${error.message}`, true);
            }
        });
        find("[data-redo]").addEventListener("click", () => {
            if (historyIndex >= history.length - 1) return;
            try {
                restoreSnapshot(history[historyIndex + 1]);
                historyIndex += 1;
                find("[data-undo]").disabled = false;
                find("[data-redo]").disabled = historyIndex >= history.length - 1;
            } catch (error) {
                setStatus(`Não foi possível refazer: ${error.message}`, true);
            }
        });

        async function setBackground(url) {
            const version = ++imageVersion;
            const image = await loadImage(url);
            if (closed || version !== imageVersion) return;
            currentImage = image;
            fitBackground();
            stage.batchDraw();
            recordHistory();
            setStatus("Imagem de fundo carregada.");
        }

        find("[data-upload]").addEventListener("change", async (event) => {
            const input = event.currentTarget;
            const file = input.files[0];
            if (!file) return;
            if (!file.type.startsWith("image/")) {
                setStatus("Selecione um arquivo de imagem válido.", true);
                return;
            }
            const url = URL.createObjectURL(file);
            try {
                await setBackground(url);
            } catch (error) {
                setStatus(error.message, true);
            } finally {
                URL.revokeObjectURL(url);
                input.value = "";
            }
        });

        async function loadFrames(selectFirst = false) {
            if (!payload.mediaUrl) {
                setStatus("Este clipe não possui vídeo para extrair frames.", true);
                return;
            }
            const button = find("[data-frames]");
            button.disabled = true;
            setStatus("Extraindo frames do clipe…");
            try {
                const data = await requestJson(`/api/editor/frames/${encodeURIComponent(payload.clipId)}`);
                if (closed) return;
                const list = find("[data-frame-list]");
                list.replaceChildren();
                data.frames.forEach((imageFrame) => {
                    const button = document.createElement("button");
                    button.type = "button";
                    button.setAttribute("aria-label", `Usar frame em ${imageFrame.time} segundos`);
                    const image = document.createElement("img");
                    image.src = imageFrame.data_url;
                    image.alt = "";
                    button.append(image, document.createTextNode(`${imageFrame.time}s`));
                    button.addEventListener("click", () => {
                        void setBackground(imageFrame.data_url).catch((error) => setStatus(error.message, true));
                    });
                    list.append(button);
                });
                if (selectFirst && !currentImage && imageVersion === 0 && data.frames.length) {
                    await setBackground(data.frames[0].data_url);
                } else {
                    setStatus("Frames disponíveis para seleção.");
                }
            } catch (error) {
                if (!closed) setStatus(error.message, true);
            } finally {
                button.disabled = false;
            }
        }
        find("[data-frames]").disabled = !payload.mediaUrl;
        find("[data-frames]").addEventListener("click", () => void loadFrames());
        sliders.forEach((slider) => {
            slider.addEventListener("input", applyFilters);
            slider.addEventListener("change", recordHistory);
        });
        ratio.addEventListener("change", () => {
            const size = SIZES[ratio.value];
            const oldWidth = stage.width();
            const oldHeight = stage.height();
            transformer.nodes([]);
            const elementScale = Math.min(size.width / oldWidth, size.height / oldHeight);
            itemLayer.getChildren().filter((node) => node !== transformer).forEach((node) => {
                node.position({ x: node.x() * size.width / oldWidth, y: node.y() * size.height / oldHeight });
                node.scale({ x: node.scaleX() * elementScale, y: node.scaleY() * elementScale });
            });
            stage.size(size);
            fitBackground(background.visible());
            updateDrawingOverlay();
            fitPreview();
            stage.batchDraw();
            recordHistory();
        });

        function addItem(node) {
            itemLayer.add(node);
            transformer.nodes([node]);
            transformer.moveToTop();
            itemLayer.batchDraw();
            recordHistory();
        }
        function selectTab(name) {
            overlay.querySelectorAll("[data-tab]").forEach((button) => {
                const active = button.dataset.tab === name;
                button.classList.toggle("is-active", active);
                button.setAttribute("aria-pressed", String(active));
            });
            overlay.querySelectorAll("[data-panel]").forEach((panel) => {
                panel.hidden = panel.dataset.panel !== name;
            });
        }
        overlay.querySelectorAll("[data-tab]").forEach((button) => {
            button.addEventListener("click", () => selectTab(button.dataset.tab));
        });
        find("[data-effects]").addEventListener("click", () => selectTab("photos"));
        overlay.querySelectorAll("[data-template]").forEach((button) => {
            button.addEventListener("click", () => {
                const templates = {
                    reaction: { text: "QUE MOMENTO!", color: "#7b2cff" },
                    victory: { text: "VITÓRIA!", color: "#008da0" },
                    news: { text: "ACONTECEU AGORA", color: "#d42348" },
                };
                const template = templates[button.dataset.template];
                const width = stage.width() * 0.86;
                const label = new Konva.Text({
                    name: "viral-text", text: template.text, x: 10, y: 10, width: width - 20,
                    fontSize: Math.min(34, width / 10), fontStyle: "bold", fontFamily: "Arial",
                    fill: "#ffffff", align: "center", wrap: "word",
                });
                const group = new Konva.Group({
                    name: "editable template", x: stage.width() * 0.07,
                    y: stage.height() * 0.72, draggable: true,
                });
                group.add(new Konva.Rect({
                    width, height: label.height() + 20, fill: template.color, cornerRadius: 8,
                }), label);
                addItem(group);
            });
        });
        find("[data-add-arrow]").addEventListener("click", () => {
            addItem(new Konva.Arrow({
                name: "editable", x: 40, y: 120, points: [0, 0, 140, 70],
                pointerLength: 18, pointerWidth: 18, fill: "#ffea00", stroke: "#ffea00",
                strokeWidth: 8, draggable: true,
            }));
        });
        find("[data-add-circle]").addEventListener("click", () => {
            addItem(new Konva.Circle({
                name: "editable", x: stage.width() / 2, y: stage.height() / 2,
                radius: 65, stroke: "#ffea00", strokeWidth: 8, draggable: true,
            }));
        });
        find("[data-draw-toggle]").addEventListener("click", (event) => {
            drawing = !drawing;
            event.currentTarget.setAttribute("aria-pressed", String(drawing));
            event.currentTarget.textContent = drawing ? "Desativar pincel" : "Ativar pincel";
            transformer.nodes([]);
            updateDrawingOverlay();
            preview.style.cursor = drawing ? "crosshair" : "";
            itemLayer.batchDraw();
            renderLayers();
        });
        find("[data-align]").addEventListener("change", (event) => {
            const node = transformer.nodes()[0];
            const alignment = event.currentTarget.value;
            event.currentTarget.value = "";
            if (!node || !alignment) {
                setStatus("Selecione uma camada para alinhá-la.", true);
                return;
            }
            const bounds = node.getClientRect({ relativeTo: stage });
            const offsets = {
                left: [-bounds.x, 0], center: [(stage.width() - bounds.width) / 2 - bounds.x, 0],
                right: [stage.width() - bounds.width - bounds.x, 0],
                top: [0, -bounds.y], middle: [0, (stage.height() - bounds.height) / 2 - bounds.y],
                bottom: [0, stage.height() - bounds.height - bounds.y],
            };
            const [dx, dy] = offsets[alignment];
            node.position({ x: node.x() + dx, y: node.y() + dy });
            stage.batchDraw();
            recordHistory();
        });
        find("[data-flip]").addEventListener("click", () => {
            const node = transformer.nodes()[0];
            if (!node) {
                setStatus("Selecione uma camada para espelhar.", true);
                return;
            }
            const before = node.getClientRect({ relativeTo: stage });
            node.scaleX(-node.scaleX());
            const after = node.getClientRect({ relativeTo: stage });
            node.x(node.x() + before.x - after.x);
            stage.batchDraw();
            recordHistory();
        });
        function setZoom(value) {
            zoom = Math.max(0.5, Math.min(3, value));
            find("[data-zoom-value]").textContent = `${Math.round(zoom * 100)}%`;
            fitPreview();
        }
        find("[data-zoom-out]").addEventListener("click", () => setZoom(zoom - 0.25));
        find("[data-zoom-in]").addEventListener("click", () => setZoom(zoom + 0.25));
        find("[data-solid]").addEventListener("click", () => {
            const backdrop = stage.findOne(".backdrop");
            backdrop.fillPriority("color");
            backdrop.fill(find("[data-background-color]").value);
            stage.batchDraw();
            recordHistory();
        });
        find("[data-gradient]").addEventListener("click", () => {
            const backdrop = stage.findOne(".backdrop");
            backdrop.setAttrs({
                fillPriority: "linear-gradient",
                fillLinearGradientStartPoint: { x: 0, y: 0 },
                fillLinearGradientEndPoint: { x: stage.width(), y: stage.height() },
                fillLinearGradientColorStops: [0, "#00e5ff", 1, "#7b2cff"],
            });
            stage.batchDraw();
            recordHistory();
        });
        find("[data-remove-photo]").addEventListener("click", () => {
            if (!currentImage) return;
            transformer.nodes([background]);
            deleteSelection();
        });
        find("[data-add-text]").addEventListener("click", () => {
            addItem(new Konva.Text({
                name: "editable viral-text", x: 25, y: 35, text: "TEXTO VIRAL", fontSize: 38,
                fontFamily: "Impact, Arial Black, sans-serif", fill: "#ffea00", stroke: "#000000",
                strokeWidth: 6, lineJoin: "round", shadowColor: "#000000", shadowBlur: 8,
                shadowOffset: { x: 3, y: 4 }, shadowOpacity: 0.8, draggable: true,
            }));
        });
        find("[data-add-badge]").addEventListener("click", () => {
            const text = find("[data-badge]").value;
            const colors = { "AO VIVO": "#e43253", CLIPADO: "#8a2be2", INSANO: "#ef8c20", NOVO: "#008da0" };
            const label = new Konva.Text({ text, fontSize: 22, fontStyle: "bold", fontFamily: "Arial", fill: "#ffffff", padding: 10 });
            const group = new Konva.Group({ name: "editable badge", x: 30, y: 110, draggable: true });
            group.add(new Konva.Rect({ width: label.width(), height: label.height(), fill: colors[text], cornerRadius: 8 }), label);
            addItem(group);
        });
        find("[data-add-emoji]").addEventListener("click", () => {
            addItem(new Konva.Text({
                name: "editable emoji", x: 60, y: 180, text: find("[data-emoji]").value,
                fontSize: 64, draggable: true,
            }));
        });

        find("[data-save-preset]").addEventListener("click", () => {
            try {
                const saved = snapshot();
                localStorage.setItem(presetKey, JSON.stringify({
                    stage: saved.stage, ratio: saved.ratio, filters: saved.filters,
                }));
                setStatus("Preset do canal salvo neste navegador.");
            } catch (error) {
                setStatus(`Não foi possível salvar o preset: ${error.message}`, true);
            }
        });
        find("[data-load-preset]").addEventListener("click", () => {
            let restored;
            try {
                const stored = localStorage.getItem(presetKey);
                if (!stored) throw new Error("Nenhum preset salvo para este canal.");
                const preset = JSON.parse(stored);
                if (!SIZES[preset.ratio] || typeof preset.stage !== "string" || !preset.filters) {
                    throw new Error("Formato de preset inválido.");
                }
                restored = Konva.Node.create(preset.stage, document.createElement("div"));
                const size = SIZES[preset.ratio];
                if (restored.getClassName() !== "Stage" || restored.width() !== size.width
                    || restored.height() !== size.height || !restored.findOne(".background")
                    || !restored.findOne(".backdrop") || !restored.findOne(".editor-elements")) {
                    throw new Error("O preset não contém um layout compatível.");
                }
                stage.destroy();
                imageVersion += 1;
                stage = restored;
                drawLayer = null;
                restored = null;
                stage.container(mount);
                ratio.value = preset.ratio;
                sliders.forEach((slider) => { slider.value = preset.filters[slider.dataset.filter] ?? "0"; });
                bindStage();
                updateDrawingOverlay();
                background.image(currentImage);
                if (currentImage && background.width() > 0 && background.height() > 0) {
                    background.show();
                    applyFilters();
                } else if (currentImage) {
                    fitBackground();
                } else {
                    background.hide();
                }
                fitPreview();
                stage.batchDraw();
                recordHistory();
                setStatus("Preset carregado com a imagem de fundo atual.");
            } catch (error) {
                restored?.destroy();
                setStatus(`Não foi possível carregar o preset: ${error.message}`, true);
            }
        });

        function exportImage(mimeType) {
            transformer.hide();
            const size = stage.size();
            const scale = stage.scale();
            try {
                // Preserve the advertised 1080/1920 output while exporting at pixelRatio 2.
                stage.size({ width: size.width * 1.5, height: size.height * 1.5 });
                stage.scale({ x: scale.x * 1.5, y: scale.y * 1.5 });
                return stage.toDataURL({ mimeType, quality: 0.92, pixelRatio: 2 });
            } finally {
                stage.size(size);
                stage.scale(scale);
                transformer.show();
                itemLayer.batchDraw();
            }
        }
        find("[data-save]").addEventListener("click", async (event) => {
            const button = event.currentTarget;
            button.disabled = true;
            setStatus("Salvando thumbnail…");
            try {
                const blob = await (await fetch(exportImage("image/jpeg"))).blob();
                const form = new FormData();
                form.append("thumbnail", blob, `thumbnail_${payload.clipId}.jpg`);
                const saved = await requestJson(`/api/clips/${encodeURIComponent(payload.clipId)}/save-edited`, {
                    method: "POST", body: form,
                });
                payload.onSaved?.(saved);
                if (!closed) setStatus("Thumbnail salva no corte.");
            } catch (error) {
                if (!closed) setStatus(error.message || "Não foi possível salvar a thumbnail.", true);
            } finally {
                button.disabled = false;
            }
        });
        find("[data-download]").addEventListener("click", () => {
            try {
                const link = document.createElement("a");
                link.href = exportImage("image/png");
                link.download = `thumbnail_${payload.clipId}.png`;
                link.click();
                setStatus("PNG pronto para download.");
            } catch (error) {
                setStatus(error.message || "Não foi possível exportar o PNG.", true);
            }
        });
        find("[data-hashtags]").addEventListener("click", async (event) => {
            const button = event.currentTarget;
            button.disabled = true;
            try {
                const keywords = itemLayer.find(".viral-text").map((node) => node.text()).join(" ");
                const data = await requestJson("/api/ferramentas/hashtags", {
                    method: "POST", headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({
                        ferramenta: "thumbnail_imagem", platform: find("[data-platform]").value,
                        title: payload.title || "", keywords,
                    }),
                });
                if (!closed) {
                    find("[data-hashtag-results]").textContent =
                        [...data.niche_tags, ...data.viral_tags, ...data.platform_specific_tags].join(" ");
                    setStatus("Hashtags geradas.");
                }
            } catch (error) {
                if (!closed) setStatus(error.message || "Não foi possível gerar hashtags.", true);
            } finally {
                button.disabled = false;
            }
        });
        recordHistory();
        if (!payload.blank && payload.imageUrl) {
            void setBackground(payload.imageUrl).catch((error) => {
                if (!closed) setStatus(error.message, true);
            });
        } else if (!payload.blank && payload.mediaUrl) {
            void loadFrames(true);
        }
        return overlay;
    }
}

export const konvaAdapter = new KonvaAdapter();
