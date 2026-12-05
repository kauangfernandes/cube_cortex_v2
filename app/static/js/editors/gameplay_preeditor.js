const DEFAULT_CROPS = {
    gameplay_crop: { x: 0.1, y: 0.1, width: 0.8, height: 0.8 },
    facecam_crop: { x: 0.03, y: 0.03, width: 0.3, height: 0.3 },
};

function validCrop(crop) {
    return crop && ["x", "y", "width", "height"].every((key) => Number.isFinite(crop[key]))
        && crop.x >= 0 && crop.y >= 0 && crop.width > 0 && crop.height > 0
        && crop.x + crop.width <= 1 + 1e-9 && crop.y + crop.height <= 1 + 1e-9;
}

function drawCrop(context, video, crop, x, y, width, height) {
    const sx = crop.x * video.videoWidth;
    const sy = crop.y * video.videoHeight;
    const sw = crop.width * video.videoWidth;
    const sh = crop.height * video.videoHeight;
    const scale = Math.max(width / sw, height / sh);
    const drawWidth = sw * scale;
    const drawHeight = sh * scale;
    context.save();
    context.beginPath();
    context.rect(x, y, width, height);
    context.clip();
    context.drawImage(video, sx, sy, sw, sh,
        x + (width - drawWidth) / 2, y + (height - drawHeight) / 2, drawWidth, drawHeight);
    context.restore();
}

export function drawGameplay(context, video, width, height, layout) {
    if (!validCrop(layout?.gameplay_crop) || !validCrop(layout?.facecam_crop)) {
        throw new Error("As áreas de gameplay e câmera são inválidas.");
    }
    context.fillStyle = "#05070b";
    context.fillRect(0, 0, width, height);
    const ratio = Number.isFinite(layout.split_ratio) && layout.split_ratio > 0 && layout.split_ratio < 1
        ? layout.split_ratio : 1 / 3;
    const cameraHeight = Math.round(height * ratio);
    drawCrop(context, video, layout.facecam_crop, 0, 0, width, cameraHeight);
    drawCrop(context, video, layout.gameplay_crop, 0, cameraHeight, width, height - cameraHeight);
}

export async function saveGameplayLayout(clipId, crops) {
    const response = await fetch(`/api/clips/${encodeURIComponent(clipId)}/gameplay-layout`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(crops),
    });
    const result = await response.json();
    if (!response.ok || result.status !== "ok") {
        throw new Error(result.error?.message || "Não foi possível salvar o layout.");
    }
    return result.data;
}

export class GameplayPreEditor {
    open({ clipId, mediaUrl, gameplayCrop, facecamCrop, splitRatio = 1 / 3, onConfirm }) {
        if (!clipId || !mediaUrl || typeof onConfirm !== "function") {
            throw new TypeError("O pré-editor precisa do clipe, vídeo e destino do layout.");
        }
        const crops = {
            gameplay_crop: { ...(validCrop(gameplayCrop) ? gameplayCrop : DEFAULT_CROPS.gameplay_crop) },
            facecam_crop: { ...(validCrop(facecamCrop) ? facecamCrop : DEFAULT_CROPS.facecam_crop) },
            split_ratio: splitRatio,
        };
        const overlay = document.createElement("div");
        overlay.className = "editor-overlay";
        overlay.innerHTML = `
            <section class="gameplay-modal" role="dialog" aria-modal="true" aria-labelledby="gameplay-title">
                <header class="editor-modal-header">
                    <h2 id="gameplay-title">Pré-editor Gameplay</h2>
                    <button class="btn-icon-close" type="button" data-close title="Fechar" aria-label="Fechar"><i class="fa-solid fa-xmark" aria-hidden="true"></i></button>
                </header>
                <div class="gameplay-content">
                    <div class="gameplay-source-column">
                        <p>Arraste as caixas e use a alça no canto para redimensionar.</p>
                        <div class="gameplay-source">
                            <video controls playsinline preload="metadata"></video>
                            <div class="gameplay-selection game-area" data-crop="gameplay_crop" tabindex="0" aria-label="Área do jogo: use as setas para mover"><span>Jogo</span><button type="button" data-resize aria-label="Área do jogo: use as setas para redimensionar"></button></div>
                            <div class="gameplay-selection camera-area" data-crop="facecam_crop" tabindex="0" aria-label="Área da câmera: use as setas para mover"><span>Câmera</span><button type="button" data-resize aria-label="Área da câmera: use as setas para redimensionar"></button></div>
                        </div>
                    </div>
                    <div class="gameplay-result">
                        <h3>Prévia 9:16</h3>
                        <canvas width="270" height="480" aria-label="Prévia da câmera acima do jogo"></canvas>
                        <p>Câmera no topo · jogo embaixo</p>
                    </div>
                </div>
                <footer class="gameplay-footer">
                    <p class="editor-status" role="status" aria-live="polite">Carregando vídeo…</p>
                    <button class="primary-button" type="button" data-confirm disabled>Confirmar e editar vídeo</button>
                </footer>
            </section>`;
        document.querySelector("#editor-modal-root").append(overlay);
        const video = overlay.querySelector("video");
        const source = overlay.querySelector(".gameplay-source");
        const canvas = overlay.querySelector("canvas");
        const context = canvas.getContext("2d");
        const status = overlay.querySelector(".editor-status");
        const confirm = overlay.querySelector("[data-confirm]");
        let frame = 0;
        let closed = false;
        let saving = false;

        const renderBoxes = () => {
            overlay.querySelectorAll("[data-crop]").forEach((box) => {
                const crop = crops[box.dataset.crop];
                Object.assign(box.style, {
                    left: `${crop.x * 100}%`, top: `${crop.y * 100}%`,
                    width: `${crop.width * 100}%`, height: `${crop.height * 100}%`,
                });
            });
        };
        const paint = () => {
            if (closed) return;
            if (context && video.readyState >= 2 && video.videoWidth && video.videoHeight) {
                drawGameplay(context, video, canvas.width, canvas.height, crops);
            }
            frame = requestAnimationFrame(paint);
        };
        const close = () => {
            if (saving || closed) return;
            closed = true;
            cancelAnimationFrame(frame);
            video.pause();
            video.removeAttribute("src");
            video.load();
            document.removeEventListener("keydown", onKeyDown);
            overlay.remove();
        };
        const onKeyDown = (event) => {
            if (event.key === "Escape" && document.querySelector(".editor-overlay:last-of-type") === overlay) close();
        };
        document.addEventListener("keydown", onKeyDown);
        overlay.querySelector("[data-close]").addEventListener("click", close);
        overlay.addEventListener("click", (event) => { if (event.target === overlay) close(); });

        overlay.querySelectorAll("[data-crop]").forEach((box) => {
            box.addEventListener("keydown", (event) => {
                const delta = {
                    ArrowLeft: [-0.01, 0], ArrowRight: [0.01, 0],
                    ArrowUp: [0, -0.01], ArrowDown: [0, 0.01],
                }[event.key];
                if (!delta) return;
                event.preventDefault();
                const crop = crops[box.dataset.crop];
                if (event.target.hasAttribute("data-resize")) {
                    crop.width = Math.min(1 - crop.x, Math.max(0.05, crop.width + delta[0]));
                    crop.height = Math.min(1 - crop.y, Math.max(0.05, crop.height + delta[1]));
                } else {
                    crop.x = Math.max(0, Math.min(1 - crop.width, crop.x + delta[0]));
                    crop.y = Math.max(0, Math.min(1 - crop.height, crop.y + delta[1]));
                }
                renderBoxes();
            });
            box.addEventListener("pointerdown", (event) => {
                if (event.button !== 0) return;
                event.preventDefault();
                box.setPointerCapture(event.pointerId);
                const rect = source.getBoundingClientRect();
                const original = { ...crops[box.dataset.crop] };
                const resize = event.target.hasAttribute("data-resize");
                const startX = event.clientX;
                const startY = event.clientY;
                const move = (moveEvent) => {
                    const dx = (moveEvent.clientX - startX) / rect.width;
                    const dy = (moveEvent.clientY - startY) / rect.height;
                    const crop = crops[box.dataset.crop];
                    if (resize) {
                        crop.width = Math.min(1 - original.x, Math.max(0.05, original.width + dx));
                        crop.height = Math.min(1 - original.y, Math.max(0.05, original.height + dy));
                    } else {
                        crop.x = Math.max(0, Math.min(1 - original.width, original.x + dx));
                        crop.y = Math.max(0, Math.min(1 - original.height, original.y + dy));
                    }
                    renderBoxes();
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
        video.addEventListener("loadedmetadata", () => {
            if (!video.videoWidth || !video.videoHeight || !context) {
                status.textContent = "Não foi possível preparar a prévia do vídeo.";
                return;
            }
            source.style.aspectRatio = `${video.videoWidth} / ${video.videoHeight}`;
            confirm.disabled = false;
            status.textContent = "Ajuste as áreas e confirme para continuar.";
        });
        video.addEventListener("error", () => {
            status.textContent = "Não foi possível carregar o vídeo original.";
            confirm.disabled = true;
        });
        confirm.addEventListener("click", async () => {
            saving = true;
            confirm.disabled = true;
            status.textContent = "Salvando layout…";
            try {
                const saved = await saveGameplayLayout(clipId, crops);
                saved.split_ratio = splitRatio;
                await onConfirm(saved);
                saving = false;
                close();
            } catch (error) {
                saving = false;
                confirm.disabled = false;
                status.textContent = error.message || "Não foi possível salvar o layout.";
            }
        });
        video.src = mediaUrl;
        renderBoxes();
        paint();
        return overlay;
    }
}

export const gameplayPreEditor = new GameplayPreEditor();
