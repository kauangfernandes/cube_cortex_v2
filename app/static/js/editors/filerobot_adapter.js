const FILEROBOT_CDN =
    "https://scaleflex.cloudimg.io/v7/plugins/filerobot-image-editor/latest/filerobot-image-editor.min.js";

let filerobotLoading;

function loadFilerobotEditor() {
    if (globalThis.FilerobotImageEditor) return Promise.resolve(globalThis.FilerobotImageEditor);
    if (filerobotLoading) return filerobotLoading;

    filerobotLoading = new Promise((resolve, reject) => {
        const script = document.createElement("script");
        script.src = FILEROBOT_CDN;
        script.async = true;
        script.onload = () => {
            if (globalThis.FilerobotImageEditor) {
                resolve(globalThis.FilerobotImageEditor);
            } else {
                reject(new Error("O editor de imagem não foi disponibilizado pelo CDN."));
            }
        };
        script.onerror = () => reject(new Error("Não foi possível carregar o Filerobot Image Editor."));
        document.head.append(script);
    }).catch((error) => {
        filerobotLoading = undefined;
        throw error;
    });
    return filerobotLoading;
}

async function toImageBlob(editedImage) {
    if (editedImage instanceof Blob) return editedImage;
    const blob = editedImage?.imageBlob || editedImage?.blob;
    if (blob instanceof Blob) return blob;

    const canvas = editedImage?.imageCanvas || editedImage?.canvas;
    if (canvas instanceof HTMLCanvasElement) {
        return new Promise((resolve, reject) => {
            canvas.toBlob((result) => {
                if (result) resolve(result);
                else reject(new Error("Não foi possível converter a imagem exportada."));
            }, "image/png");
        });
    }

    let dataUrl = typeof editedImage === "string"
        ? editedImage
        : editedImage?.imageBase64 || editedImage?.imageData || editedImage?.data;
    if (typeof dataUrl !== "string" || !dataUrl) {
        throw new Error("O editor não retornou uma imagem exportada.");
    }
    if (!dataUrl.startsWith("data:")) {
        dataUrl = `data:image/png;base64,${dataUrl}`;
    }
    const response = await fetch(dataUrl);
    return response.blob();
}

async function uploadThumbnail(clipId, blob) {
    const extension = blob.type.includes("jpeg") || blob.type.includes("jpg") ? "jpg" : "png";
    const formData = new FormData();
    formData.append("thumbnail", blob, `thumbnail_${clipId}.${extension}`);
    const response = await fetch(`/api/clips/${clipId}/save-edited`, {
        method: "POST",
        body: formData,
    });
    const result = await response.json();
    if (!response.ok || result.status !== "ok") {
        throw new Error(result.error?.message || "Não foi possível salvar a thumbnail.");
    }
    return result.data;
}

export class FilerobotAdapter {
    async open(payload) {
        if (!payload?.clipId || !payload?.imageUrl) {
            throw new TypeError("O editor de imagem precisa de clipId e imageUrl.");
        }

        const overlay = document.createElement("div");
        overlay.className = "editor-overlay";
        overlay.setAttribute("role", "dialog");
        overlay.setAttribute("aria-modal", "true");
        overlay.setAttribute("aria-label", "Editor de thumbnail");
        overlay.innerHTML = `
            <section class="filerobot-modal">
                <header class="editor-modal-header">
                    <div><p class="eyebrow">FILEROBOT IMAGE EDITOR / SCALEFLEX</p><h2>Editar thumbnail</h2></div>
                    <button class="icon-button" type="button" data-close-editor aria-label="Fechar editor">×</button>
                </header>
                <p class="editor-status" data-editor-status role="status" aria-live="polite">Carregando editor…</p>
                <div class="filerobot-container" data-filerobot-container></div>
            </section>`;
        document.querySelector("#editor-modal-root").append(overlay);
        const editorContainer = overlay.querySelector("[data-filerobot-container]");
        const statusNode = overlay.querySelector("[data-editor-status]");
        let editor;
        let closed = false;

        const close = () => {
            if (closed) return;
            closed = true;
            editor?.terminate();
            overlay.remove();
            document.removeEventListener("keydown", onKeyDown);
        };
        const onKeyDown = (event) => {
            if (event.key === "Escape") close();
        };
        overlay.querySelector("[data-close-editor]").addEventListener("click", close);
        overlay.addEventListener("click", (event) => {
            if (event.target === overlay) close();
        });
        document.addEventListener("keydown", onKeyDown);

        try {
            const FilerobotImageEditor = await loadFilerobotEditor();
            if (closed) return null;
            const { TABS, TOOLS } = FilerobotImageEditor;
            statusNode.textContent = "Editor pronto.";
            editor = new FilerobotImageEditor(editorContainer, {
                source: payload.imageUrl,
                onSave: async (editedImageObject) => {
                    statusNode.textContent = "Salvando a imagem editada…";
                    try {
                        const blob = await toImageBlob(editedImageObject);
                        const saved = await uploadThumbnail(payload.clipId, blob);
                        statusNode.textContent = "Thumbnail salva com sucesso.";
                        payload.onSaved?.(saved);
                        window.setTimeout(close, 800);
                    } catch (error) {
                        statusNode.textContent = error.message || "Falha ao salvar a imagem.";
                    }
                },
                annotationsCommon: { fill: "#00e5ff" },
                theme: {
                    palette: {
                        "bg-primary": "#131722",
                        "bg-secondary": "#0b0d12",
                        "accent-primary": "#00e5ff",
                        "accent-primary-active": "#00bdd3",
                    },
                },
                Crop: {
                    presetsItems: [
                        { titleKey: "shortVertical", descriptionKey: "9:16", ratio: 9 / 16 },
                        { titleKey: "wideVideo", descriptionKey: "16:9", ratio: 16 / 9 },
                        { titleKey: "square", descriptionKey: "1:1", ratio: 1 },
                    ],
                },
                tabsIds: [TABS.ADJUST, TABS.ANNOTATE, TABS.FILTERS, TABS.RESIZE].filter(Boolean),
                defaultTabId: TABS.ADJUST,
                defaultToolId: TOOLS.CROP,
            });
            editor.render({
                onClose: () => close(),
            });
        } catch (error) {
            statusNode.textContent = error.message || "Não foi possível iniciar o editor.";
            statusNode.classList.add("is-error");
        }
        return overlay;
    }
}

export const filerobotAdapter = new FilerobotAdapter();
