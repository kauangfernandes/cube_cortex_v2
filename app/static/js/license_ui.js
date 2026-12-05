let features = new Set();
let paymentId = null;
let pixCode = "";
let pollTimer = null;
let checking = false;
let revision = 0;

const $ = (selector) => document.querySelector(selector);

async function request(url, body) {
    const response = await fetch(url, body === undefined ? {} : {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(typeof result.error === "string" ? result.error : "Falha no licenciamento.");
    return result;
}

function render(status) {
    revision += 1;
    features = new Set(status.features || []);
    $("#license-plan").textContent = status.plan === "pro" ? "Cube Cortex Pro" : "Plano Gratuito · Upgrade";
    document.querySelectorAll("[data-license-feature]").forEach((element) => {
        const locked = !features.has(element.dataset.licenseFeature);
        element.classList.toggle("license-locked", locked);
        let badge = element.querySelector(".license-pro-badge");
        if (locked && !badge) {
            badge = document.createElement("span");
            badge.className = "license-pro-badge";
            badge.textContent = "🔒 PRO";
            element.append(badge);
        } else if (!locked && badge) {
            badge.remove();
        }
    });
}

async function refresh() {
    const requestRevision = revision;
    try {
        const status = await request("/api/license/status");
        if (requestRevision === revision) render(status);
    } catch (error) {
        $("#license-feedback").textContent = error.message || "Não foi possível consultar a licença.";
    }
}

export function requireFeature(feature) {
    if (features.has(feature)) return true;
    openModal();
    return false;
}

function openModal() {
    const modal = $("#license-modal");
    if (!modal.open) modal.showModal();
    if (paymentId) startPolling();
}

async function verify(body, quiet = false) {
    if (checking) return;
    checking = true;
    try {
        const result = await request("/api/license/verify", body);
        if (result.status === "active") {
            render(result);
            stopPolling();
            $("#license-feedback").textContent = "Licença ativada! Os recursos Pro já estão disponíveis.";
            $("#license-pix").hidden = true;
            paymentId = null;
        } else if (!quiet) {
            $("#license-feedback").textContent = "Pagamento ainda não confirmado.";
        }
    } catch (error) {
        $("#license-feedback").textContent = error.message || "Não foi possível verificar o pagamento.";
    } finally {
        checking = false;
    }
}

function stopPolling() {
    if (pollTimer !== null) window.clearInterval(pollTimer);
    pollTimer = null;
}

function startPolling() {
    stopPolling();
    if (paymentId) pollTimer = window.setInterval(() => void verify({ payment_id: paymentId }, true), 5000);
}

export function initializeLicense() {
    document.querySelectorAll('[data-view-target="edited"], [data-auto-edit-toggle]').forEach((el) => { el.dataset.licenseFeature = "editor"; });
    document.querySelectorAll('[data-view-target="connections"]').forEach((el) => { el.dataset.licenseFeature = "publisher"; });
    document.querySelectorAll("[data-chat-toggle]").forEach((el) => { el.dataset.licenseFeature = "chat_analysis"; });
    render({ plan: "free", features: [] });
    $("#license-plan").addEventListener("click", openModal);
    $("#license-close").addEventListener("click", () => $("#license-modal").close());
    $("#license-modal").addEventListener("close", stopPolling);
    $("#license-modal").addEventListener("cancel", stopPolling);
    $("#license-checkout").addEventListener("click", async (event) => {
        const button = event.currentTarget;
        button.disabled = true;
        $("#license-feedback").textContent = "Gerando Pix…";
        try {
            const result = await request("/api/license/checkout", { payer_email: $("#license-email").value.trim() });
            if (result.status === "active") {
                render(result);
                stopPolling();
                $("#license-feedback").textContent = "Licença ativada!";
                return;
            }
            if (!/^[A-Za-z0-9+/=]+$/.test(result.qr_code_base64)) throw new Error("QR Code inválido.");
            paymentId = result.payment_id;
            pixCode = result.qr_code;
            $("#license-pix-code").value = pixCode;
            $("#license-qr").src = `data:image/png;base64,${result.qr_code_base64}`;
            $("#license-amount").textContent = `Valor: ${Number(result.amount).toLocaleString("pt-BR", { style: "currency", currency: "BRL" })}`;
            $("#license-pix").hidden = false;
            $("#license-feedback").textContent = "Aguardando confirmação do pagamento.";
            startPolling();
        } catch (error) {
            $("#license-feedback").textContent = error.message || "Não foi possível gerar o Pix.";
        } finally {
            button.disabled = false;
        }
    });
    $("#license-copy").addEventListener("click", async () => {
        try {
            await navigator.clipboard.writeText(pixCode);
            $("#license-feedback").textContent = "Código Pix copiado.";
        } catch {
            $("#license-feedback").textContent = "Não foi possível copiar o código Pix neste navegador.";
        }
    });
    $("#license-verify-payment").addEventListener("click", () => void verify({ payment_id: paymentId }));
    $("#license-verify-key").addEventListener("click", () => {
        const key = $("#license-key").value.trim();
        if (!key) {
            $("#license-feedback").textContent = "Informe sua chave de licença.";
            return;
        }
        void verify({ license_key: key });
    });
    void refresh();
    window.setInterval(refresh, 30000);
}
