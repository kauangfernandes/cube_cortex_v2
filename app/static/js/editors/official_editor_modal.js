export function mountOfficialEditor(content, { name, title, onSave, onClose }) {
    const overlay = document.querySelector("#official-editor-modal");
    const workspace = overlay.querySelector("[data-editor-workspace]");
    if (!overlay.hidden) throw new Error("Já existe um editor aberto.");
    overlay.querySelector("[data-editor-name]").textContent = name;
    overlay.querySelector("[data-editor-title]").textContent = title || "Clipe";
    const expand = overlay.querySelector("[data-editor-expand]");
    const save = overlay.querySelector("[data-editor-save]");
    const close = overlay.querySelector("[data-editor-close]");
    const toggle = () => {
        const expanded = overlay.classList.toggle("is-expanded");
        expand.setAttribute("aria-pressed", String(expanded));
        expand.textContent = expanded ? "Restaurar" : "Expandir";
    };
    const backdrop = (event) => { if (event.target === overlay) onClose(); };
    expand.addEventListener("click", toggle);
    save.addEventListener("click", onSave);
    close.addEventListener("click", onClose);
    overlay.addEventListener("click", backdrop);
    workspace.replaceChildren(content);
    overlay.hidden = false;
    return () => {
        expand.removeEventListener("click", toggle);
        save.removeEventListener("click", onSave);
        close.removeEventListener("click", onClose);
        overlay.removeEventListener("click", backdrop);
        workspace.replaceChildren();
        overlay.hidden = true;
        overlay.classList.remove("is-expanded");
        expand.setAttribute("aria-pressed", "false");
        expand.textContent = "Expandir";
    };
}
