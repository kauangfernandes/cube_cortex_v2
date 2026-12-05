import assert from "node:assert/strict";
import test from "node:test";
import { initializeLicense, requireFeature } from "../app/static/js/license_ui.js";

test("Pix verifica a cada cinco segundos e libera recursos após confirmação", async () => {
    const elements = new Map();
    const timers = new Map();
    const calls = [];
    let timerId = 0;
    for (const id of [
        "license-plan", "license-modal", "license-close", "license-checkout",
        "license-feedback", "license-pix", "license-pix-code", "license-qr",
        "license-amount", "license-copy", "license-verify-payment", "license-verify-key", "license-key", "license-email",
        "license-terms-accept", "license-checkout-control", "license-terms-feedback",
        "terms-open", "terms-modal", "terms-close",
    ]) {
        elements.set(`#${id}`, {
            listeners: {}, open: false, value: "", hidden: false,
            addEventListener(name, callback) { this.listeners[name] = callback; },
            showModal() { this.open = true; },
            close() { this.open = false; this.listeners.close?.(); },
        });
    }
    globalThis.document = {
        querySelector: (selector) => elements.get(selector),
        querySelectorAll: () => [],
    };
    globalThis.window = {
        setInterval(callback, delay) { const id = ++timerId; timers.set(id, { callback, delay }); return id; },
        clearInterval(id) { timers.delete(id); },
    };
    let checkoutError = true;
    let finishCheckout;
    globalThis.fetch = async (url, options) => {
        calls.push({ url, options });
        if (url.endsWith("/checkout") && checkoutError) {
            await new Promise((resolve) => { finishCheckout = resolve; });
            return { ok: false, json: async () => ({ error: "Detalhe do Mercado Pago" }) };
        }
        const data = url.endsWith("/status")
            ? { plan: "free", features: [] }
            : url.endsWith("/checkout")
                ? { status: "pending", payment_id: "123", qr_code: "pix", qr_code_base64: "aW1n", amount: 19.9 }
                : { status: "active", plan: "pro", features: ["publisher", "editor", "chat_analysis"] };
        return { ok: true, json: async () => data };
    };

    initializeLicense();
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(requireFeature("publisher"), false);
    const checkout = elements.get("#license-checkout");
    const terms = elements.get("#license-terms-accept");
    const control = elements.get("#license-checkout-control");
    const termsFeedback = elements.get("#license-terms-feedback");
    assert.equal(checkout.disabled, true);
    control.listeners.click();
    assert.equal(termsFeedback.textContent, "Aceite os termos antes de gerar o Pix.");
    termsFeedback.textContent = "";
    let prevented = false;
    control.listeners.keydown({ key: "Enter", preventDefault() { prevented = true; } });
    assert.equal(prevented, true);
    assert.equal(termsFeedback.textContent, "Aceite os termos antes de gerar o Pix.");
    await checkout.listeners.click();
    assert.equal(calls.some((call) => call.url.endsWith("/checkout")), false);
    elements.get("#terms-open").listeners.click();
    assert.equal(elements.get("#terms-modal").open, true);
    elements.get("#terms-close").listeners.click();
    assert.equal(elements.get("#terms-modal").open, false);
    terms.checked = true;
    terms.listeners.change();
    assert.equal(checkout.disabled, false);
    assert.equal(termsFeedback.textContent, "");
    elements.get("#license-email").value = " pessoa@example.com ";
    const pending = checkout.listeners.click();
    assert.deepEqual(JSON.parse(calls.at(-1).options.body), { payer_email: "pessoa@example.com" });
    assert.equal(checkout.disabled, true);
    terms.checked = false;
    terms.listeners.change();
    finishCheckout();
    await pending;
    assert.equal(checkout.disabled, true);
    assert.equal(elements.get("#license-feedback").textContent, "Detalhe do Mercado Pago");
    terms.checked = true;
    terms.listeners.change();
    assert.equal(checkout.disabled, false);
    checkoutError = false;
    elements.get("#license-email").value = "";
    await checkout.listeners.click();
    assert.deepEqual(JSON.parse(calls.at(-1).options.body), { payer_email: "" });
    assert.equal(elements.get("#license-pix-code").value, "pix");
    assert.equal(elements.get("#license-qr").src, "data:image/png;base64,aW1n");
    const paymentTimer = [...timers.values()].find((timer) => timer.delay === 5000);
    assert.ok(paymentTimer);
    paymentTimer.callback();
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(JSON.parse(calls.at(-1).options.body).payment_id, "123");
    assert.equal(requireFeature("publisher"), true);
    assert.equal(elements.get("#license-plan").textContent, "Cube Cortex Pro");
    assert.equal([...timers.values()].some((timer) => timer.delay === 5000), false);
});
