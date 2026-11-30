const editorAdapters = new Map();

export class EditorRegistry {
    constructor() {
        this.imageEditor = "konva";
    }

    register(type, adapter) {
        if (typeof type !== "string" || !type.trim()) {
            throw new TypeError("O tipo do editor deve ser uma string não vazia.");
        }
        if (!adapter || typeof adapter.open !== "function") {
            throw new TypeError("O adaptador precisa implementar open(payload).");
        }
        editorAdapters.set(type, adapter);
        return this;
    }

    open(type, payload) {
        const adapter = editorAdapters.get(type === "image" ? this.imageEditor : type);
        if (!adapter) {
            throw new Error(`Nenhum editor registrado para o tipo "${type}".`);
        }
        return adapter.open(payload);
    }

    has(type) {
        return editorAdapters.has(type === "image" ? this.imageEditor : type);
    }

    setImageEditor(type) {
        if (!["konva", "filerobot"].includes(type) || !editorAdapters.has(type)) {
            throw new Error("Editor de imagem não registrado.");
        }
        this.imageEditor = type;
    }
}

export const editorRegistry = new EditorRegistry();
