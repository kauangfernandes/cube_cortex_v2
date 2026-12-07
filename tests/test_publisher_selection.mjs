import assert from "node:assert/strict";
import test from "node:test";
import { readAccountSelection } from "../app/static/js/publications_ui.js";

test("cada navegador começa sem conta e preserva apenas sua própria seleção", () => {
    const browserA = { getItem: () => JSON.stringify({ youtube: "a" }) };
    const browserB = { getItem: () => null };
    assert.deepEqual(readAccountSelection(browserA), { youtube: "a" });
    assert.deepEqual(readAccountSelection(browserB), {});
});

test("formato inválido de seleção é reportado", () => {
    assert.throws(() => readAccountSelection({ getItem: () => "invalid" }));
});
