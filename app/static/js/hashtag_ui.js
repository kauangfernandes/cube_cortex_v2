const GROUPS = [
    ["niche_tags", "Nicho"],
    ["viral_tags", "Alcance e tendências"],
    ["platform_specific_tags", "Específicas da plataforma"],
];

async function analyze(payload) {
    const response = await fetch("/api/hashtags/analyze", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
    });
    const result = await response.json();
    if (!response.ok || result.status !== "ok") {
        throw new Error(result.error?.message || "Não foi possível gerar hashtags.");
    }
    return result.data;
}

function renderGroup(container, title, tags) {
    const group = document.createElement("div");
    group.className = "hashtag-group";
    const label = document.createElement("span");
    label.className = "hashtag-group-title";
    label.textContent = title;
    group.append(label);
    const tagList = document.createElement("div");
    tagList.className = "hashtag-tags";
    for (const tag of tags) {
        const chip = document.createElement("span");
        chip.className = "hashtag-tag";
        chip.textContent = tag;
        tagList.append(chip);
    }
    if (!tags.length) {
        const empty = document.createElement("span");
        empty.className = "muted-copy";
        empty.textContent = "Adicione um título ou palavras-chave.";
        tagList.append(empty);
    }
    group.append(tagList);
    container.append(group);
}

export function initializeHashtagAnalyzer() {
    const form = document.querySelector("#hashtag-form");
    const results = document.querySelector("#hashtag-results");
    const copyButton = document.querySelector("#copy-hashtags");
    let currentTags = [];

    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const submitButton = form.querySelector("button[type=submit]");
        submitButton.disabled = true;
        results.replaceChildren();
        const loading = document.createElement("p");
        loading.className = "empty-note";
        loading.textContent = "Preparando sugestões…";
        results.append(loading);

        try {
            const data = await analyze({
                tool_context: form.elements.tool_context.value,
                platform: form.elements.platform.value,
                title: form.elements.title.value.trim(),
                keywords: form.elements.keywords.value.trim(),
            });
            results.replaceChildren();
            for (const [key, title] of GROUPS) {
                renderGroup(results, title, data[key] || []);
            }
            const reach = document.createElement("p");
            reach.className = "reach-score";
            reach.textContent = `Potencial de alcance estimado: ${data.reach_score}/100`;
            results.append(reach);
            currentTags = GROUPS.flatMap(([key]) => data[key] || []);
            copyButton.disabled = currentTags.length === 0;
        } catch (error) {
            results.replaceChildren();
            const message = document.createElement("p");
            message.className = "inline-feedback is-error";
            message.textContent = error.message;
            results.append(message);
            currentTags = [];
            copyButton.disabled = true;
        } finally {
            submitButton.disabled = false;
        }
    });

    copyButton.addEventListener("click", async () => {
        if (!currentTags.length) return;
        try {
            await navigator.clipboard.writeText(currentTags.join(" "));
            window.dispatchEvent(new CustomEvent("cube:toast", {
                detail: { message: "Hashtags copiadas.", type: "success" },
            }));
        } catch {
            window.dispatchEvent(new CustomEvent("cube:toast", {
                detail: { message: "A área de transferência não está disponível.", type: "error" },
            }));
        }
    });

    window.addEventListener("cube:active-context", (event) => {
        const context = event.detail;
        const titleInput = form.elements.title;
        if (context?.title && !titleInput.value) titleInput.value = context.title;
        form.elements.tool_context.value =
            context?.content_type === "live" ? "corte_live" : "video_vod";
        const platformMap = {
            youtube: "YT",
            tiktok: "TTK",
            twitch: "Twitch",
            instagram: "IG",
            ig: "IG",
        };
        if (platformMap[context?.platform]) {
            form.elements.platform.value = platformMap[context.platform];
        }
    });
}
