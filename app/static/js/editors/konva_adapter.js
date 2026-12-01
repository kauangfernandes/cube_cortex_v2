import { mountOfficialEditor } from "./official_editor_modal.js";

const PRESET_PREFIX = "cube-konva-preset:";
const SIZES = {
    vertical: { width: 540, height: 960 },
    horizontal: { width: 640, height: 360 },
    square: { width: 540, height: 540 },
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

export function createStudioTemplate(Konva, type, width, height) {
    const nodes = [];
    const unit = Math.min(width, height);
    const rect = (x, y, w, h, attrs = {}) => nodes.push(new Konva.Rect({
        name: "editable template", x: x * width, y: y * height,
        width: w * width, height: h * height, draggable: true, ...attrs,
    }));
    const text = (value, x, y, w, size, attrs = {}) => nodes.push(new Konva.Text({
        name: "editable viral-text", text: value, x: x * width, y: y * height, width: w * width,
        fontSize: unit * size, fontFamily: "Impact", fontStyle: "bold", fill: "#ffffff",
        stroke: "#000000", strokeWidth: unit * 0.008, lineJoin: "round", fillAfterStrokeEnabled: true,
        shadowColor: "#000000", shadowBlur: unit * 0.025, shadowOpacity: 0.9,
        draggable: true, ...attrs,
    }));
    const badge = (value, x, y, w, color) => {
        rect(x, y, w, 0.08, { name: "editable badge", fill: color, cornerRadius: unit * 0.015 });
        text(value, x + 0.01, y + 0.012, w - 0.02, 0.045, {
            name: "editable viral-text badge", align: "center",
        });
    };
    const frame = (x, y, w, h, color) => rect(x, y, w, h, {
        fill: "rgba(10,14,24,0.28)", stroke: color, strokeWidth: unit * 0.012,
        cornerRadius: unit * 0.02, shadowColor: color, shadowBlur: unit * 0.04, shadowOpacity: 0.7,
    });
    let colors;
    switch (type) {
        case "heist":
            colors = ["#091d1b", "#9d6c16"];
            frame(0.035, 0.04, 0.93, 0.91, "#f5c644");
            rect(0.04, 0.66, 0.92, 0.24, { fill: "rgba(8,15,20,0.88)", cornerRadius: unit * 0.02 });
            badge("MISSÃO", 0.07, 0.08, 0.25, "#aa7b14");
            text("CAYO PERICO", 0.08, 0.69, 0.84, 0.13, { fill: "#ffdf5a", align: "center" });
            text("O GRANDE GOLPE", 0.08, 0.82, 0.84, 0.06, { align: "center" });
            break;
        case "compare":
            colors = ["#172343", "#32134c"];
            frame(0.04, 0.12, 0.43, 0.70, "#00e5ff");
            frame(0.53, 0.12, 0.43, 0.70, "#bb67ff");
            badge("ANTES", 0.08, 0.15, 0.24, "#007e93");
            badge("DEPOIS", 0.68, 0.15, 0.24, "#792cc1");
            text("VS", 0.42, 0.42, 0.16, 0.14, { fill: "#ffdf5a", align: "center" });
            text("ANTES X DEPOIS", 0.08, 0.84, 0.84, 0.075, { align: "center" });
            break;
        case "breaking":
            colors = ["#400b14", "#111827"];
            frame(0.035, 0.04, 0.93, 0.91, "#ff3459");
            rect(0.04, 0.05, 0.92, 0.14, { fill: "#d51c36" });
            text("BREAKING NEWS", 0.07, 0.075, 0.86, 0.08, { align: "center" });
            rect(0.04, 0.68, 0.92, 0.23, { fill: "rgba(12,17,28,0.9)" });
            text("ALERTA!", 0.08, 0.71, 0.84, 0.14, { fill: "#ffdf5a", align: "center" });
            badge("URGENTE", 0.07, 0.24, 0.25, "#e82d47");
            break;
        case "rank":
            colors = ["#0a1c30", "#4d176e"];
            frame(0.04, 0.05, 0.92, 0.90, "#00e5ff");
            rect(0.04, 0.61, 0.92, 0.28, { fill: "rgba(13,13,35,0.88)", cornerRadius: unit * 0.02 });
            nodes.push(new Konva.Star({
                name: "editable", x: width * 0.84, y: height * 0.19, numPoints: 5,
                innerRadius: unit * 0.06, outerRadius: unit * 0.12, fill: "#ffdf5a",
                stroke: "#ffffff", strokeWidth: unit * 0.008, draggable: true,
            }));
            badge("TOP 1", 0.08, 0.10, 0.22, "#7b2cff");
            text("VITÓRIA!", 0.08, 0.65, 0.84, 0.16, { fill: "#ffdf5a", align: "center" });
            text("RANK MÁXIMO", 0.08, 0.81, 0.84, 0.06, { align: "center" });
            break;
        case "shorts-split":
            colors = ["#101938", "#4b1168"];
            frame(0.035, 0.19, 0.93, 0.59, "#00e5ff");
            rect(0.035, 0.04, 0.93, 0.14, { fill: "rgba(13,17,35,0.93)", cornerRadius: unit * 0.02 });
            rect(0.035, 0.79, 0.93, 0.16, { fill: "rgba(50,13,76,0.93)", cornerRadius: unit * 0.02 });
            badge("SHORTS", 0.07, 0.205, 0.25, "#bd245e");
            text("OLHA ISSO!", 0.08, 0.07, 0.84, 0.11, { fill: "#ffdf5a", align: "center" });
            text("MOMENTO INSANO", 0.08, 0.83, 0.84, 0.09, { align: "center" });
            break;
        default:
            throw new Error("Template de estúdio desconhecido.");
    }
    return {
        nodes,
        background: {
            fillPriority: "linear-gradient", fillLinearGradientStartPoint: { x: 0, y: 0 },
            fillLinearGradientEndPoint: { x: width, y: height },
            fillLinearGradientColorStops: [0, colors[0], 1, colors[1]],
        },
    };
}

export function createStudioShape(Konva, type, width, height) {
    const unit = Math.min(width, height);
    const attrs = { name: "editable", x: width / 2, y: height / 2, draggable: true };
    switch (type) {
        case "ring":
            return new Konva.Ring({ ...attrs, innerRadius: unit * 0.12, outerRadius: unit * 0.15, fill: "#ffea00" });
        case "hexagon":
        case "triangle":
            return new Konva.RegularPolygon({
                ...attrs, sides: type === "hexagon" ? 6 : 3, radius: unit * 0.15,
                fill: type === "hexagon" ? "#8a2be2" : "#00e5ff", stroke: "#ffffff", strokeWidth: 3,
            });
        case "neon-cyan":
        case "neon-purple": {
            const color = type === "neon-cyan" ? "#00e5ff" : "#b76cff";
            return new Konva.Rect({
                ...attrs, x: width * 0.25, y: height * 0.35, width: width * 0.5, height: height * 0.3,
                cornerRadius: unit * 0.05, fill: "rgba(12,16,30,0.75)", stroke: color,
                strokeWidth: unit * 0.012, shadowColor: color, shadowBlur: unit * 0.06, shadowOpacity: 0.95,
            });
        }
        case "speech":
        case "label": {
            const label = new Konva.Label({ ...attrs, name: "editable badge" });
            label.add(new Konva.Tag({
                fill: type === "speech" ? "#ffffff" : "#8a2be2", cornerRadius: unit * 0.025,
                pointerDirection: type === "speech" ? "down" : "none",
                pointerWidth: unit * 0.08, pointerHeight: unit * 0.06,
                shadowColor: "#000000", shadowBlur: unit * 0.02, shadowOpacity: 0.5,
            }));
            label.add(new Konva.Text({
                name: "viral-text", text: type === "speech" ? "SUA FALA!" : "ETIQUETA",
                fontFamily: "Arial", fontStyle: "bold", fontSize: unit * 0.065,
                fill: type === "speech" ? "#10141d" : "#ffffff", padding: unit * 0.035,
            }));
            return label;
        }
        default:
            throw new Error("Forma de estúdio desconhecida.");
    }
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
                                <option value="horizontal">1280×720 YouTube</option>
                                <option value="square">1080×1080 Square</option>
                            </select>
                        </label>
                        <button class="primary-button" type="button" data-save>Salvar Capa</button>
                    </div>
                    <button class="btn-icon-close" type="button" data-close-editor title="Fechar" aria-label="Fechar"><i class="fa-solid fa-xmark" aria-hidden="true"></i></button>
                </header>
                <div class="konva-editor-content">
                    <nav class="konva-sidebar" aria-label="Ferramentas da capa">
                        <button type="button" data-tab="templates" class="is-active" aria-pressed="true"><i class="fa-solid fa-table-cells-large" aria-hidden="true"></i><span>Templates</span></button>
                        <button type="button" data-tab="text" aria-pressed="false"><i class="fa-solid fa-font" aria-hidden="true"></i><span>Texto</span></button>
                        <button type="button" data-tab="photos" aria-pressed="false"><i class="fa-regular fa-image" aria-hidden="true"></i><span>Mídia</span></button>
                        <button type="button" data-tab="elements" aria-pressed="false"><i class="fa-solid fa-shapes" aria-hidden="true"></i><span>Elementos</span></button>
                        <button type="button" data-tab="draw" aria-pressed="false"><i class="fa-solid fa-pen" aria-hidden="true"></i><span>Desenhar</span></button>
                        <button type="button" data-tab="background" aria-pressed="false"><i class="fa-solid fa-fill-drip" aria-hidden="true"></i><span>Fundo</span></button>
                    </nav>
                    <aside class="konva-controls">
                        <section data-panel="templates">
                            <h3>Templates</h3><p class="muted-copy">Reutilize o layout deste canal.</p>
                            <button class="secondary-button full-width" type="button" data-template="highlight">🔥 Highlight Épico</button>
                            <button class="secondary-button full-width" type="button" data-template="reaction">😱 Reação / Choque</button>
                            <button class="secondary-button full-width" type="button" data-template="impact">⚡ Título Impacto</button>
                            <button class="secondary-button full-width" type="button" data-template="shorts">▶ Shorts Vertical 9:16</button>
                            <button class="secondary-button full-width" type="button" data-template="live">🔴 Live Ao Vivo</button>
                            <button class="secondary-button full-width" type="button" data-template="heist">💰 Cayo Perico / Heist</button>
                            <button class="secondary-button full-width" type="button" data-template="compare">⚔️ Comparativo Antes x Depois</button>
                            <button class="secondary-button full-width" type="button" data-template="breaking">🚨 Alerta / Breaking News</button>
                            <button class="secondary-button full-width" type="button" data-template="rank">🏆 Highlight Rank / Vitória</button>
                            <button class="secondary-button full-width" type="button" data-template="shorts-split">📱 Shorts 9:16 Topo + Base</button>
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
                            <button class="secondary-button full-width" type="button" data-text-preset="title">+ Título gigante</button>
                            <button class="secondary-button full-width" type="button" data-text-preset="subtitle">+ Subtítulo</button>
                            <button class="secondary-button full-width" type="button" data-text-preset="gamer">+ Amarelo gamer</button>
                            <button class="secondary-button full-width" type="button" data-text-preset="neon">+ Neon Kraus Verse</button>
                        </section>
                        <section data-panel="photos" hidden>
                            <h3>Fotos / Frame do vídeo</h3>
                            <label class="field-label">Imagem local<input data-upload type="file" accept="image/png,image/jpeg,image/webp"></label>
                            <video data-video controls preload="metadata" playsinline></video>
                            <button class="secondary-button full-width" type="button" data-capture>Capturar Frame Atual do Vídeo</button>
                            <button class="secondary-button full-width" type="button" data-frames>Capturar outro frame</button>
                            <div class="konva-frames" data-frame-list aria-label="Frames do corte"></div>
                        </section>
                        <section data-panel="elements" hidden>
                            <h3>Elementos</h3>
                            <div class="konva-control-group"><button class="secondary-button" type="button" data-add-shape="rect">+ Retângulo</button><button class="secondary-button" type="button" data-add-shape="star">+ Estrela</button><button class="secondary-button" type="button" data-add-shape="line">+ Linha</button><button class="secondary-button" type="button" data-add-arrow>+ Seta</button><button class="secondary-button" type="button" data-add-circle>+ Círculo</button></div>
                            <div class="konva-control-group"><button class="secondary-button" type="button" data-library-shape="ring">+ Alvo</button><button class="secondary-button" type="button" data-library-shape="hexagon">+ Hexágono</button><button class="secondary-button" type="button" data-library-shape="triangle">+ Triângulo</button><button class="secondary-button" type="button" data-library-shape="neon-cyan">+ Neon ciano</button><button class="secondary-button" type="button" data-library-shape="neon-purple">+ Neon roxo</button><button class="secondary-button" type="button" data-library-shape="speech">+ Balão</button><button class="secondary-button" type="button" data-library-shape="label">+ Etiqueta</button></div>
                            <label class="field-label">Selo<select data-badge><option>AO VIVO</option><option>CLIPADO</option><option>INSANO</option><option>NOVO</option><option>TOP 1</option><option>10/10</option></select></label>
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
                        <section data-panel="background" hidden>
                            <h3>Fundo</h3>
                            <label class="field-label">Cor sólida<input data-background-color type="color" value="#10141d"></label>
                            <button class="secondary-button full-width" type="button" data-solid>Aplicar cor sólida</button>
                            <button class="secondary-button full-width" type="button" data-gradient>Gradiente ciano / roxo</button>
                            <button class="secondary-button full-width" type="button" data-gradient-warm>Gradiente fogo</button>
                            <button class="secondary-button full-width" type="button" data-dark>Dark studio</button>
                            <button class="secondary-button full-width" type="button" data-blur-background>Desfocar imagem de fundo</button>
                            <button class="secondary-button full-width" type="button" data-remove-photo>Remover imagem de fundo</button>
                        </section>
                    </aside>
                    <div class="konva-preview" data-preview>
                        <div class="konva-stage-frame" data-stage-frame><div class="konva-stage-mount" data-stage></div><div class="konva-guide konva-guide-vertical" data-guide-x hidden></div><div class="konva-guide konva-guide-horizontal" data-guide-y hidden></div></div>
                    </div>
                    <aside class="konva-properties">
                        <h3>Propriedades</h3><p class="muted-copy" data-property-empty>Selecione um elemento.</p>
                        <div data-text-properties hidden>
                            <label class="field-label">Fonte<select data-text-property="fontFamily"><option>Arial</option><option>Impact</option><option>Georgia</option><option>Verdana</option><option>Trebuchet MS</option></select></label>
                            <label class="field-label">Tamanho<input data-text-property="fontSize" type="number" min="1" max="500"></label>
                            <label class="field-label">Cor<input data-text-property="fill" type="color"></label>
                            <label class="field-label">Cor da borda<input data-text-property="stroke" type="color"></label>
                            <label class="field-label">Espessura da borda<input data-text-property="strokeWidth" type="number" min="0" max="50"></label>
                            <label class="field-label">Sombra<input data-text-property="shadowBlur" type="range" min="0" max="50"></label>
                            <label class="field-label">Alinhamento<select data-text-property="align"><option value="left">Esquerda</option><option value="center">Centro</option><option value="right">Direita</option></select></label>
                        </div>
                        <div data-image-properties hidden>
                            <label class="field-label">Brilho<input data-filter="brightness" type="range" min="-1" max="1" value="0" step="0.05"></label>
                            <label class="field-label">Contraste<input data-filter="contrast" type="range" min="-100" max="100" value="0" step="1"></label>
                            <label class="field-label">Saturação<input data-filter="saturation" type="range" min="-2" max="2" value="0" step="0.05"></label>
                            <label class="field-label">Desfoque<input data-filter="blur" type="range" min="0" max="20" value="0" step="1"></label>
                            <label class="field-label">Opacidade<input data-opacity type="range" min="0" max="1" value="1" step="0.05"></label>
                        </div>
                        <div data-arrow-properties hidden>
                            <label class="field-label">Cor da seta<input data-arrow-property="stroke" type="color"></label>
                            <label class="field-label">Espessura<input data-arrow-property="strokeWidth" type="range" min="2" max="40" step="1"></label>
                            <label class="field-label">Largura da ponta<input data-arrow-property="pointerWidth" type="range" min="8" max="100" step="1"></label>
                            <label class="field-label">Comprimento da ponta<input data-arrow-property="pointerLength" type="range" min="8" max="100" step="1"></label>
                        </div>
                        <h3>Camadas</h3><div class="konva-layer-list" data-layer-list></div>
                        <button class="secondary-button full-width" type="button" data-delete>Excluir seleção</button>
                    </aside>
                </div>
                <footer class="konva-footer">
                    <p class="editor-status" data-status role="status" aria-live="polite">Capa pronta para edição.</p>
                    <button class="secondary-button" type="button" data-download>Baixar PNG</button>
                    <div class="konva-zoom"><button type="button" data-zoom-out aria-label="Diminuir zoom">−</button><output data-zoom-value>100%</output><button type="button" data-zoom-in aria-label="Aumentar zoom">+</button><button class="konva-fit" type="button" data-fit>Ajustar à tela</button></div>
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
        const images = new Map();
        let nextImageId = 0;
        let textEditor = null;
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

        function applyFilters(node) {
            if (!node?.image()) return;
            node.clearCache();
            if (node.brightness() || node.contrast() || node.saturation() || node.blurRadius()) {
                node.cache({ pixelRatio: 2 });
                node.filters([Konva.Filters.Brighten, Konva.Filters.Contrast, Konva.Filters.HSL, Konva.Filters.Blur]);
            } else {
                node.filters([]);
            }
            node.getLayer().batchDraw();
        }

        function renderProperties() {
            const node = transformer.nodes()[0];
            const text = node?.getClassName() === "Text" && !node.hasName("emoji");
            const image = node?.getClassName() === "Image";
            const arrow = node?.getClassName() === "Arrow";
            find("[data-property-empty]").hidden = Boolean(text || image || arrow);
            find("[data-text-properties]").hidden = !text;
            find("[data-image-properties]").hidden = !image;
            find("[data-arrow-properties]").hidden = !arrow;
            if (text) {
                overlay.querySelectorAll("[data-text-property]").forEach((input) => {
                    const value = node.getAttr(input.dataset.textProperty);
                    if (input.type === "color") input.value = /^#[0-9a-f]{6}$/i.test(value || "") ? value : "#000000";
                    else input.value = value ?? (input.dataset.textProperty === "align" ? "left" : 0);
                });
            }
            if (image) {
                sliders.forEach((slider) => {
                    const method = slider.dataset.filter === "blur" ? "blurRadius" : slider.dataset.filter;
                    slider.value = node[method]();
                });
                find("[data-opacity]").value = node.opacity();
            }
            if (arrow) {
                overlay.querySelectorAll("[data-arrow-property]").forEach((input) => {
                    input.value = node.getAttr(input.dataset.arrowProperty);
                });
            }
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
            applyFilters(background);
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
                transformer.nodes(selected && selected !== stage && !selected.getAttr("locked") ? [selected] : []);
                itemLayer.batchDraw();
                renderLayers();
                renderProperties();
            });
            stage.on("dblclick dbltap", (event) => {
                const node = event.target;
                if (node.getClassName() !== "Text" || !node.hasName("viral-text")) return;
                const owner = node.findAncestor(".editable", true);
                if (owner?.getAttr("locked")) return;
                if (textEditor) return;
                const bounds = node.getClientRect({ relativeTo: stage, skipShadow: true });
                const scale = frame.clientWidth / stage.width();
                const input = document.createElement("textarea");
                textEditor = input;
                input.className = "konva-inline-editor";
                input.value = node.text();
                Object.assign(input.style, {
                    left: `${bounds.x * scale}px`, top: `${bounds.y * scale}px`,
                    width: `${Math.max(100, bounds.width * scale)}px`,
                    height: `${Math.max(40, bounds.height * scale)}px`,
                    fontSize: `${node.fontSize() * scale}px`, fontFamily: node.fontFamily(),
                });
                frame.append(input);
                node.hide();
                transformer.hide();
                input.focus();
                input.select();
                let cancelled = false;
                input.addEventListener("keydown", (e) => {
                    e.stopPropagation();
                    if (e.key === "Escape") { cancelled = true; input.blur(); }
                    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); input.blur(); }
                });
                input.addEventListener("blur", () => {
                    if (!cancelled) node.text(input.value);
                    node.show();
                    transformer.show();
                    input.remove();
                    textEditor = null;
                    stage.batchDraw();
                    if (!cancelled) recordHistory();
                }, { once: true });
            });
            stage.on("dragmove", (event) => {
                const node = event.target;
                if (!node.hasName("editable") || node.getAttr("locked")) return;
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
            stage.find("Image").forEach((node) => {
                if (node !== background) node.image(images.get(node.getAttr("imageId")) || null);
                if (node.image()) applyFilters(node);
            });
            fitPreview();
            stage.batchDraw();
            renderLayers();
            renderProperties();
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
                name.textContent = node === background ? "▧ Imagem de fundo"
                    : node.hasName("emoji") ? `☺ ${node.text()}`
                    : node.hasName("viral-text") ? `T ${node.text()}`
                    : node.hasName("template") ? "▰ Fundo do template"
                    : node.hasName("badge") ? "◆ Selo"
                    : node.hasName("drawing") ? "✎ Desenho"
                    : ({ Image: "▧ Imagem", Arrow: "➜ Seta", Circle: "● Círculo", Ring: "◎ Alvo", RegularPolygon: "⬡ Polígono", Rect: "■ Retângulo", Star: "★ Estrela", Line: "╱ Linha" }[node.getClassName()] || "Elemento");
                name.addEventListener("click", () => {
                    transformer.nodes(node.visible() && !node.getAttr("locked") ? [node] : []);
                    itemLayer.batchDraw();
                    renderLayers();
                    renderProperties();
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
                    renderProperties();
                    recordHistory();
                });
                action(node.getAttr("locked") ? "Desbloquear camada" : "Bloquear camada", node.getAttr("locked") ? "🔒" : "🔓", () => {
                    const locked = !node.getAttr("locked");
                    node.setAttr("locked", locked);
                    node.draggable(!locked);
                    if (locked && transformer.nodes().includes(node)) transformer.nodes([]);
                    renderProperties();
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
            if (textEditor) { textEditor.remove(); textEditor = null; }
            const video = find("[data-video]");
            video.pause();
            video.removeAttribute("src");
            video.load();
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
            renderProperties();
        }
        function onKeyDown(event) {
            if (event.key === "Escape") close();
            if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z"
                && !["INPUT", "TEXTAREA", "SELECT"].includes(event.target.tagName)) {
                event.preventDefault();
                find(event.shiftKey ? "[data-redo]" : "[data-undo]").click();
            }
            if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "y"
                && !["INPUT", "TEXTAREA", "SELECT"].includes(event.target.tagName)) {
                event.preventDefault();
                find("[data-redo]").click();
            }
            if (["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(event.key)
                && !["INPUT", "TEXTAREA", "SELECT"].includes(event.target.tagName)) {
                const node = transformer.nodes()[0];
                if (node && !node.getAttr("locked")) {
                    event.preventDefault();
                    const step = event.shiftKey ? 10 : 1;
                    node.x(node.x() + (event.key === "ArrowRight" ? step : event.key === "ArrowLeft" ? -step : 0));
                    node.y(node.y() + (event.key === "ArrowDown" ? step : event.key === "ArrowUp" ? -step : 0));
                    stage.batchDraw();
                    recordHistory();
                }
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
            if (!["image/png", "image/jpeg", "image/webp"].includes(file.type)) {
                setStatus("Selecione uma imagem PNG, JPG ou WebP.", true);
                return;
            }
            const url = URL.createObjectURL(file);
            try {
                await addImage(url);
            } catch (error) {
                setStatus(error.message, true);
            } finally {
                URL.revokeObjectURL(url);
                input.value = "";
            }
        });

        async function addImage(url) {
            const image = await loadImage(url);
            if (closed) return;
            const imageId = `image-${++nextImageId}`;
            images.set(imageId, image);
            const scale = Math.min(stage.width() * 0.8 / image.width, stage.height() * 0.8 / image.height, 1);
            addItem(new Konva.Image({
                name: "editable photo", imageId, image,
                x: (stage.width() - image.width * scale) / 2,
                y: (stage.height() - image.height * scale) / 2,
                width: image.width * scale, height: image.height * scale, draggable: true,
            }));
            setStatus("Imagem adicionada como camada.");
        }

        const video = find("[data-video]");
        if (payload.mediaUrl) {
            video.crossOrigin = "anonymous";
            video.src = payload.mediaUrl;
            video.addEventListener("loadedmetadata", () => {
                if (Number.isFinite(payload.currentTime)) video.currentTime = Math.min(payload.currentTime, video.duration || 0);
            }, { once: true });
        } else {
            video.hidden = true;
        }
        find("[data-capture]").disabled = !payload.mediaUrl;
        find("[data-capture]").addEventListener("click", async () => {
            try {
                if (video.readyState < 2 || !video.videoWidth || video.seeking) throw new Error("Aguarde o vídeo carregar ou concluir a busca antes de capturar o frame.");
                const canvas = document.createElement("canvas");
                canvas.width = video.videoWidth;
                canvas.height = video.videoHeight;
                canvas.getContext("2d").drawImage(video, 0, 0);
                await addImage(canvas.toDataURL("image/png"));
            } catch (error) {
                setStatus(`Não foi possível capturar o frame: ${error.message}`, true);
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
                        void addImage(imageFrame.data_url).catch((error) => setStatus(error.message, true));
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
            slider.addEventListener("input", () => {
                const node = transformer.nodes()[0];
                if (!node || node.getClassName() !== "Image") return;
                const method = slider.dataset.filter === "blur" ? "blurRadius" : slider.dataset.filter;
                node[method](Number(slider.value));
                applyFilters(node);
            });
            slider.addEventListener("change", recordHistory);
        });
        find("[data-opacity]").addEventListener("input", (event) => {
            const node = transformer.nodes()[0];
            if (node?.getClassName() !== "Image") return;
            node.opacity(Number(event.currentTarget.value));
            stage.batchDraw();
        });
        find("[data-opacity]").addEventListener("change", recordHistory);
        overlay.querySelectorAll("[data-text-property]").forEach((input) => {
            input.addEventListener("input", () => {
                const node = transformer.nodes()[0];
                if (node?.getClassName() !== "Text") return;
                const value = input.type === "number" || input.type === "range" ? Number(input.value) : input.value;
                node.setAttr(input.dataset.textProperty, value);
                transformer.forceUpdate();
                stage.batchDraw();
            });
            input.addEventListener("change", recordHistory);
        });
        overlay.querySelectorAll("[data-arrow-property]").forEach((input) => {
            input.addEventListener("input", () => {
                const node = transformer.nodes()[0];
                if (node?.getClassName() !== "Arrow") return;
                const property = input.dataset.arrowProperty;
                const value = input.type === "color" ? input.value : Number(input.value);
                node.setAttr(property, value);
                if (property === "stroke") node.fill(value);
                transformer.forceUpdate();
                stage.batchDraw();
            });
            input.addEventListener("change", recordHistory);
        });
        function resizeStage(record = true) {
            const size = SIZES[ratio.value];
            const oldWidth = stage.width();
            const oldHeight = stage.height();
            transformer.nodes([]);
            renderProperties();
            const elementScale = size.width / oldWidth;
            itemLayer.getChildren().filter((node) => node !== transformer).forEach((node) => {
                node.position({ x: node.x() * size.width / oldWidth, y: node.y() * size.height / oldHeight });
                node.scale({ x: node.scaleX() * elementScale, y: node.scaleY() * elementScale });
            });
            stage.size(size);
            fitBackground(background.visible());
            updateDrawingOverlay();
            fitPreview();
            stage.batchDraw();
            if (record) recordHistory();
        }
        ratio.addEventListener("change", () => resizeStage());

        function addItem(node, record = true) {
            itemLayer.add(node);
            transformer.nodes([node]);
            transformer.moveToTop();
            itemLayer.batchDraw();
            if (record) recordHistory();
            renderProperties();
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
                const type = button.dataset.template;
                if (["heist", "compare", "breaking", "rank", "shorts-split"].includes(type)) {
                    if (type === "shorts-split" && ratio.value !== "vertical") {
                        ratio.value = "vertical";
                        resizeStage(false);
                    }
                    const template = createStudioTemplate(Konva, type, stage.width(), stage.height());
                    stage.findOne(".backdrop").setAttrs(template.background);
                    template.nodes.forEach((node) => addItem(node, false));
                    recordHistory();
                    return;
                }
                const templates = {
                    highlight: { text: "HIGHLIGHT ÉPICO", color: "#8a2be2", badge: "INSANO" },
                    reaction: { text: "NÃO ACREDITO!", color: "#e43253", badge: "CHOQUE" },
                    impact: { text: "VOCÊ PRECISA VER", color: "#ef8c20", badge: "NOVO" },
                    shorts: { text: "MOMENTO INSANO", color: "#008da0", badge: "SHORTS" },
                    live: { text: "ESTAMOS AO VIVO", color: "#d42348", badge: "AO VIVO" },
                };
                const template = templates[type];
                if (type === "shorts" && ratio.value !== "vertical") {
                    ratio.value = "vertical";
                    resizeStage(false);
                }
                const w = stage.width(), h = stage.height();
                addItem(new Konva.Rect({
                    name: "editable template", x: w * 0.04, y: h * 0.65, width: w * 0.92, height: h * 0.25,
                    fillLinearGradientStartPoint: { x: 0, y: 0 },
                    fillLinearGradientEndPoint: { x: w * 0.92, y: h * 0.25 },
                    fillLinearGradientColorStops: [0, template.color, 1, "#10141d"],
                    cornerRadius: 12, draggable: true,
                }), false);
                addItem(new Konva.Text({
                    name: "editable viral-text", text: template.text, x: w * 0.08, y: h * 0.69, width: w * 0.84,
                    fontSize: w * 0.075, fontStyle: "bold", fontFamily: "Impact",
                    fill: "#ffffff", stroke: "#000000", strokeWidth: 3, shadowColor: "#000000",
                    shadowBlur: 8, shadowOpacity: 0.8, align: "center", draggable: true,
                }), false);
                addItem(new Konva.Rect({
                    name: "editable badge", x: w * 0.08, y: h * 0.59,
                    width: w * 0.25, height: w * 0.065, fill: template.color,
                    cornerRadius: 5, draggable: true,
                }), false);
                addItem(new Konva.Text({
                    name: "editable viral-text badge", text: template.badge, x: w * 0.08, y: h * 0.59,
                    fontSize: w * 0.035, fontStyle: "bold", fontFamily: "Arial", fill: "#ffffff",
                    padding: 8, draggable: true,
                }));
            });
        });
        overlay.querySelectorAll("[data-add-shape]").forEach((button) => {
            button.addEventListener("click", () => {
                const attrs = { name: "editable", x: stage.width() / 2, y: stage.height() / 2, draggable: true };
                const shape = button.dataset.addShape;
                if (shape === "rect") addItem(new Konva.Rect({ ...attrs, width: 140, height: 90, fill: "#8a2be2", cornerRadius: 8 }));
                if (shape === "star") addItem(new Konva.Star({ ...attrs, numPoints: 5, innerRadius: 35, outerRadius: 70, fill: "#ffea00" }));
                if (shape === "line") addItem(new Konva.Line({ ...attrs, points: [0, 0, 160, 0], stroke: "#00e5ff", strokeWidth: 8, lineCap: "round" }));
            });
        });
        overlay.querySelectorAll("[data-library-shape]").forEach((button) => {
            button.addEventListener("click", () => {
                addItem(createStudioShape(Konva, button.dataset.libraryShape, stage.width(), stage.height()));
            });
        });
        find("[data-add-arrow]").addEventListener("click", () => {
            addItem(new Konva.Arrow({
                name: "editable", x: 40, y: 120, points: [0, 0, 140, 70],
                pointerLength: 35, pointerWidth: 40, fill: "#ffea00", stroke: "#ffea00",
                strokeWidth: 12, draggable: true,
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
            zoom = Math.max(0.5, Math.min(1.5, value));
            find("[data-zoom-value]").textContent = `${Math.round(zoom * 100)}%`;
            fitPreview();
        }
        find("[data-zoom-out]").addEventListener("click", () => setZoom(zoom - 0.25));
        find("[data-zoom-in]").addEventListener("click", () => setZoom(zoom + 0.25));
        find("[data-fit]").addEventListener("click", () => setZoom(1));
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
        find("[data-gradient-warm]").addEventListener("click", () => {
            stage.findOne(".backdrop").setAttrs({
                fillPriority: "linear-gradient", fillLinearGradientStartPoint: { x: 0, y: 0 },
                fillLinearGradientEndPoint: { x: stage.width(), y: stage.height() },
                fillLinearGradientColorStops: [0, "#ffb800", 0.5, "#e43253", 1, "#52126d"],
            });
            stage.batchDraw();
            recordHistory();
        });
        find("[data-dark]").addEventListener("click", () => {
            stage.findOne(".backdrop").setAttrs({
                fillPriority: "linear-gradient", fillLinearGradientStartPoint: { x: 0, y: 0 },
                fillLinearGradientEndPoint: { x: stage.width(), y: stage.height() },
                fillLinearGradientColorStops: [0, "#27314a", 1, "#07090e"],
            });
            stage.batchDraw();
            recordHistory();
        });
        find("[data-blur-background]").addEventListener("click", () => {
            if (!background.image()) { setStatus("Adicione uma imagem de fundo para aplicar desfoque.", true); return; }
            background.blurRadius(10);
            applyFilters(background);
            transformer.nodes([background]);
            renderProperties();
            recordHistory();
        });
        find("[data-remove-photo]").addEventListener("click", () => {
            if (!currentImage) return;
            transformer.nodes([background]);
            deleteSelection();
        });
        overlay.querySelectorAll("[data-text-preset]").forEach((button) => {
            button.addEventListener("click", () => {
                const preset = button.dataset.textPreset;
                addItem(new Konva.Text({
                    name: "editable viral-text", x: stage.width() * 0.05, y: stage.height() * 0.1,
                    width: stage.width() * 0.9, text: preset === "subtitle" ? "Seu subtítulo aqui" : "TEXTO VIRAL",
                    fontSize: stage.width() * (preset === "subtitle" ? 0.045 : 0.09),
                    fontFamily: preset === "subtitle" ? "Arial" : "Impact",
                    fontStyle: "bold", fill: preset === "neon" ? "#00e5ff" : preset === "subtitle" ? "#ffffff" : "#ffea00",
                    stroke: preset === "neon" ? "#8a2be2" : "#000000",
                    strokeWidth: preset === "subtitle" ? 1 : 4, lineJoin: "round",
                    shadowColor: preset === "neon" ? "#8a2be2" : "#000000", shadowBlur: 8,
                    shadowOffset: { x: 3, y: 4 }, shadowOpacity: 0.8, draggable: true,
                }));
            });
        });
        find("[data-add-badge]").addEventListener("click", () => {
            const text = find("[data-badge]").value;
            const colors = { "AO VIVO": "#e43253", CLIPADO: "#8a2be2", INSANO: "#ef8c20", NOVO: "#008da0", "TOP 1": "#c28b00", "10/10": "#8a2be2" };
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
                const imageSources = {};
                itemLayer.find("Image").forEach((node) => {
                    if (!node.image()) return;
                    const canvas = document.createElement("canvas");
                    canvas.width = node.image().naturalWidth;
                    canvas.height = node.image().naturalHeight;
                    canvas.getContext("2d").drawImage(node.image(), 0, 0);
                    imageSources[node.getAttr("imageId")] = canvas.toDataURL("image/png");
                });
                localStorage.setItem(presetKey, JSON.stringify({
                    stage: saved.stage, ratio: saved.ratio, filters: saved.filters, imageSources,
                }));
                setStatus("Preset do canal salvo neste navegador.");
            } catch (error) {
                setStatus(`Não foi possível salvar o preset: ${error.message}`, true);
            }
        });
        find("[data-load-preset]").addEventListener("click", async () => {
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
                if (restored.getClassName() !== "Stage" || !restored.findOne(".background")
                    || !restored.findOne(".backdrop") || !restored.findOne(".editor-elements")) {
                    throw new Error("O preset não contém um layout compatível.");
                }
                const loadedImages = await Promise.all(Object.entries(preset.imageSources || {}).map(async ([id, src]) => [id, await loadImage(src)]));
                if (closed) { restored.destroy(); return; }
                const remappedImages = new Map();
                loadedImages.forEach(([id, image]) => {
                    const newId = `image-${++nextImageId}`;
                    images.set(newId, image);
                    remappedImages.set(id, newId);
                });
                restored.findOne(".editor-elements").find("Image").forEach((node) => {
                    const id = remappedImages.get(node.getAttr("imageId"));
                    if (!id) throw new Error("O preset contém uma imagem indisponível.");
                    node.setAttr("imageId", id);
                });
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
                itemLayer.find("Image").forEach((node) => {
                    node.image(images.get(node.getAttr("imageId")) || null);
                    applyFilters(node);
                });
                if (currentImage && background.width() > 0 && background.height() > 0) {
                    background.show();
                    applyFilters(background);
                } else if (currentImage) {
                    fitBackground();
                } else {
                    background.hide();
                }
                if (stage.width() !== size.width || stage.height() !== size.height) ratio.dispatchEvent(new Event("change"));
                fitPreview();
                stage.batchDraw();
                recordHistory();
                renderProperties();
                setStatus("Preset carregado com a imagem de fundo atual.");
            } catch (error) {
                restored?.destroy();
                setStatus(`Não foi possível carregar o preset: ${error.message}`, true);
            }
        });

        function exportImage() {
            if (textEditor) textEditor.blur();
            transformer.hide();
            const drawVisible = drawLayer?.visible();
            if (drawLayer) drawLayer.hide();
            find("[data-guide-x]").hidden = true;
            find("[data-guide-y]").hidden = true;
            try {
                return stage.toDataURL({ mimeType: "image/png", pixelRatio: 2 });
            } finally {
                if (drawLayer && drawVisible) drawLayer.show();
                transformer.show();
                itemLayer.batchDraw();
            }
        }
        find("[data-save]").addEventListener("click", async (event) => {
            const button = event.currentTarget;
            button.disabled = true;
            setStatus("Salvando thumbnail…");
            try {
                const blob = await (await fetch(exportImage())).blob();
                const form = new FormData();
                form.append("thumbnail", blob, `thumbnail_${payload.clipId}.png`);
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
                link.href = exportImage();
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
