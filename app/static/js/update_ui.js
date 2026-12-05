const DISMISSED_KEY = "cube-cortex-dismissed-update";

export function initializeUpdateUI({ requestJson, notify }) {
    const modal = document.querySelector("#update-modal");
    const checkButton = document.querySelector("#check-updates");
    const applyButton = document.querySelector("#update-apply");
    const dismissButton = document.querySelector("#update-dismiss");
    const feedback = document.querySelector("#update-feedback");
    let update = null;
    let applying = false;

    function dismiss() {
        if (applying || !update) return;
        try {
            window.localStorage.setItem(DISMISSED_KEY, update.remote_commit);
        } catch (error) {
            console.warn("Não foi possível lembrar a versão dispensada:", error);
        }
        modal.close();
    }

    async function check(force = false) {
        checkButton.disabled = true;
        try {
            const result = await requestJson(`/api/system/updates${force ? "?force=1" : ""}`, { cache: "no-store" });
            if (result.fetch_failed) {
                if (force) notify(result.reason, "error");
                return;
            }
            if (!result.update_available) {
                if (force) notify(result.reason || "O Cube Cortex já está atualizado.", result.reason ? "error" : "success");
                return;
            }
            let dismissed = "";
            try {
                dismissed = window.localStorage.getItem(DISMISSED_KEY);
            } catch (error) {
                console.warn("Não foi possível consultar a versão dispensada:", error);
            }
            if (!force && dismissed === result.remote_commit) return;
            update = result;
            document.querySelector("#update-version").textContent =
                `${result.local_commit} → ${result.remote_commit} · ${result.behind_count} atualização(ões)`;
            const list = document.querySelector("#update-commits");
            list.replaceChildren();
            for (const message of result.commits) {
                const item = document.createElement("li");
                item.textContent = message;
                list.append(item);
            }
            const warning = document.querySelector("#update-warning");
            warning.hidden = result.can_auto_update;
            warning.textContent = result.can_auto_update ? "" :
                `${result.reason} Confira o repositório e use git pull --ff-only manualmente quando for seguro.`;
            feedback.textContent = "";
            applyButton.disabled = !result.can_auto_update;
            if (!modal.open) modal.showModal();
        } catch (error) {
            console.warn("Não foi possível verificar atualizações:", error);
            if (force) notify("Não foi possível verificar atualizações.", "error");
        } finally {
            checkButton.disabled = false;
        }
    }

    async function waitForRestart(previousInstance) {
        const deadline = Date.now() + 120_000;
        while (Date.now() < deadline) {
            await new Promise((resolve) => window.setTimeout(resolve, 1_000));
            const controller = new AbortController();
            const timeout = window.setTimeout(() => controller.abort(), 3_000);
            try {
                const result = await requestJson("/api/system/resources", { cache: "no-store", signal: controller.signal });
                if (result.instance_id && result.instance_id !== previousInstance) return;
            } catch (error) {
                // A indisponibilidade temporária é esperada durante o reinício.
            } finally {
                window.clearTimeout(timeout);
            }
        }
        throw new Error("Não foi possível confirmar o reinício. Verifique o servidor e recarregue a página manualmente.");
    }

    async function apply() {
        if (applying || !update?.can_auto_update) return;
        applying = true;
        let accepted = false;
        applyButton.disabled = true;
        dismissButton.disabled = true;
        checkButton.disabled = true;
        applyButton.textContent = "Atualizando e reiniciando...";
        feedback.textContent = "Aguarde a atualização e o retorno do servidor.";
        try {
            const result = await requestJson("/api/system/updates/apply", {
                method: "POST",
                headers: { "X-Cube-Update": "1" },
                body: JSON.stringify({}),
            });
            accepted = true;
            await waitForRestart(result.instance_id);
            window.location.reload();
        } catch (error) {
            feedback.textContent = error.message || "Não foi possível atualizar o aplicativo.";
            applyButton.disabled = accepted;
            dismissButton.disabled = false;
            checkButton.disabled = false;
            applyButton.textContent = "Atualizar Agora";
            applying = false;
        }
    }

    checkButton.addEventListener("click", () => void check(true));
    dismissButton.addEventListener("click", dismiss);
    applyButton.addEventListener("click", () => void apply());
    modal.addEventListener("cancel", (event) => {
        event.preventDefault();
        dismiss();
    });
    void check();
}
