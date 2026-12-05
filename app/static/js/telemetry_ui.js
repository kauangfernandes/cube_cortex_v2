import { requireFeature } from "./license_ui.js";

async function requestJson(url, options = {}) {
    const response = await fetch(url, {
        headers: { "Content-Type": "application/json", ...options.headers },
        ...options,
    });
    const payload = await response.json();
    if (!response.ok || payload.status !== "ok") {
        throw new Error(payload.error?.message || "A solicitação falhou.");
    }
    return payload.data;
}

function showToast(message, isError = false) {
    window.dispatchEvent(new CustomEvent("cube:toast", {
        detail: { message, type: isError ? "error" : "success" },
    }));
}

function setToggleState(selector, enabled) {
    document.querySelectorAll(selector).forEach((button) => {
        button.setAttribute("aria-pressed", String(enabled));
        button.classList.toggle("is-on", enabled);
        button.title = `${button.dataset.label || button.getAttribute("aria-label")}: ${enabled ? "ligado" : "desligado"}`;
    });
}

function updateMetrics(data) {
    const metrics = data.metrics || {};
    const cpu = Number(metrics.app_cpu_percent || 0);
    const ram = Number(metrics.app_ram_mb || 0);
    const gpu = Number(metrics.gpu_percent || 0);
    document.querySelector("#cpu-value").textContent = cpu.toFixed(1);
    document.querySelector("#ram-value").textContent = ram.toFixed(0);
    document.querySelector("#gpu-value").textContent = gpu.toFixed(1);
    const gpuName = document.querySelector("#gpu-name");
    gpuName.textContent = metrics.gpu_name || "Uso da GPU";
    gpuName.title = metrics.gpu_name || "Uso da GPU";
    document.querySelector("#cpu-meter").style.width = `${Math.min(100, Math.max(cpu, 0))}%`;
    document.querySelector("#ram-meter").style.width = `${Math.min(100, ram / 40.96)}%`;
    document.querySelector("#gpu-meter").style.width = `${Math.min(100, Math.max(gpu, 0))}%`;

    const profileSelect = document.querySelector("#performance-profile-select");
    if (profileSelect && profileSelect.value !== data.performance_profile) {
        profileSelect.value = data.performance_profile;
    }
    const status = document.querySelector("#system-status-label");
    status.textContent = `${data.active_profile} · ${metrics.cpu_cores || "—"} núcleos`;
    setToggleState("[data-ai-toggle]", Boolean(data.ai_enabled));
    setToggleState("[data-chat-toggle]", Boolean(data.chat_analysis_enabled));
    setToggleState("[data-auto-edit-toggle]", Boolean(data.auto_edit_on_capture));
    window.dispatchEvent(new CustomEvent("cube:service-state", { detail: data }));
}

async function pollTelemetry() {
    try {
        const data = await requestJson("/api/system/resources");
        updateMetrics(data);
    } catch (error) {
        const status = document.querySelector("#system-status-label");
        if (status) status.textContent = "Telemetria indisponível";
    }
}

async function toggleService(button, selector, endpoint, enabled) {
    button.disabled = true;
    try {
        const data = await requestJson(endpoint, {
            method: "POST",
            body: JSON.stringify({ enabled }),
        });
        setToggleState(selector, data.enabled);
        if (selector === "[data-chat-toggle]") {
            window.dispatchEvent(new CustomEvent("cube:chat-state", { detail: data }));
        } else {
            window.dispatchEvent(new CustomEvent("cube:ai-state", { detail: data }));
        }
        showToast(`${selector === "[data-chat-toggle]" ? "Análise de chat" : "IA sob demanda"} ${data.enabled ? "ativada" : "desativada"}.`);
    } catch (error) {
        showToast(error.message, true);
        await pollTelemetry();
    } finally {
        button.disabled = false;
    }
}

export function initializeTelemetry() {
    const profileSelect = document.querySelector("#performance-profile-select");
    profileSelect?.addEventListener("change", async () => {
        profileSelect.disabled = true;
        try {
            await requestJson("/api/system/profile", {
                method: "POST",
                body: JSON.stringify({ performance_profile: profileSelect.value }),
            });
            await pollTelemetry();
            showToast("Perfil de execução atualizado.");
        } catch (error) {
            showToast(error.message, true);
            await pollTelemetry();
        } finally {
            profileSelect.disabled = false;
        }
    });

    document.querySelectorAll("[data-ai-toggle]").forEach((button) => {
        button.addEventListener("click", () => {
            const enabled = button.getAttribute("aria-pressed") !== "true";
            void toggleService(button, "[data-ai-toggle]", "/api/ai/toggle", enabled);
        });
    });
    document.querySelectorAll("[data-chat-toggle]").forEach((button) => {
        button.addEventListener("click", () => {
            if (!requireFeature("chat_analysis")) return;
            const enabled = button.getAttribute("aria-pressed") !== "true";
            void toggleService(button, "[data-chat-toggle]", "/api/chat-analyzer/toggle", enabled);
        });
    });
    document.querySelectorAll("[data-auto-edit-toggle]").forEach((button) => {
        button.addEventListener("click", async () => {
            if (!requireFeature("editor")) return;
            button.disabled = true;
            try {
                const data = await requestJson("/api/auto-editor/toggle", {
                    method: "POST",
                    body: JSON.stringify({ enabled: button.getAttribute("aria-pressed") !== "true" }),
                });
                setToggleState("[data-auto-edit-toggle]", data.enabled);
                showToast(`Autoedição na captura ${data.enabled ? "ativada" : "desativada"}.`);
            } catch (error) {
                showToast(error.message, true);
                await pollTelemetry();
            } finally {
                button.disabled = false;
            }
        });
    });

    void pollTelemetry();
    window.setInterval(pollTelemetry, 4_000);
}
