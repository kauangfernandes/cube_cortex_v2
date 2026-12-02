function clipScore(clip) {
    if (clip.viral_score == null || clip.viral_score === "") return null;
    const score = Number(clip.viral_score);
    if (!Number.isFinite(score) || score < 0 || score > 10) return null;
    return score > 0 || String(clip.ai_summary || "").trim() ? score : null;
}

export function selectTopClips(clips, page = 0) {
    return [...clips].sort((a, b) => {
        const aScore = clipScore(a);
        const bScore = clipScore(b);
        if (aScore !== null && bScore === null) return -1;
        if (aScore === null && bScore !== null) return 1;
        if (aScore !== null && bScore !== null && aScore !== bScore) return bScore - aScore;
        const left = a.created_at || "";
        const right = b.created_at || "";
        return (left < right ? 1 : left > right ? -1 : 0) || Number(b.id) - Number(a.id);
    }).slice(page * 4, page * 4 + 4);
}

export function renderTopClips(container, count, clips, onOpen, formatTime, error = "", page = 0) {
    const top = selectTopClips(clips, page);
    const key = JSON.stringify([top, error, page, clips.length]);
    if (container.dataset.renderKey === key) return;
    container.dataset.renderKey = key;
    count.textContent = `Top ${top.length}`;
    container.replaceChildren();
    if (!top.length) {
        const empty = document.createElement("p");
        empty.className = error ? "inline-feedback is-error" : "empty-note";
        empty.textContent = error || "Os clipes desta sessão aparecerão aqui.";
        container.append(empty);
        return;
    }

    for (const clip of top) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "top-clip";
        const thumbnail = document.createElement("span");
        thumbnail.className = "top-clip-thumbnail";
        if (clip.thumbnail_url) {
            const image = document.createElement("img");
            image.src = clip.thumbnail_url;
            image.alt = "";
            image.loading = "lazy";
            image.addEventListener("error", () => image.remove());
            thumbnail.append(image);
        } else if (clip.file_url) {
            const video = document.createElement("video");
            video.preload = "metadata";
            video.muted = true;
            video.playsInline = true;
            video.src = clip.file_url;
            video.setAttribute("aria-hidden", "true");
            thumbnail.append(video);
        }
        const duration = document.createElement("span");
        duration.className = "top-clip-duration";
        duration.textContent = formatTime(clip.duration_seconds);
        const score = clipScore(clip);
        const rating = document.createElement("span");
        rating.className = "top-clip-score";
        rating.textContent = score === null ? "—" : score.toFixed(1);
        const scoreLabel = score === null ? "Nota indisponível" : `Nota viral da IA: ${score.toFixed(1)} de 10`;
        button.setAttribute("aria-label", `Abrir detalhes: ${clip.title || "Clipe sem título"}. ${scoreLabel}. Duração ${duration.textContent}`);
        thumbnail.append(duration, rating);
        const title = document.createElement("span");
        title.className = "top-clip-title";
        title.textContent = clip.title || "Clipe sem título";
        title.title = title.textContent;
        button.append(thumbnail, title);
        button.addEventListener("click", () => onOpen(clip));
        container.append(button);
    }
    if (clips.length > 4) {
        for (let i = top.length; i < 4; i += 1) {
            const spacer = document.createElement("span");
            spacer.className = "top-clip top-clip-spacer";
            spacer.setAttribute("aria-hidden", "true");
            const thumbnail = document.createElement("span");
            thumbnail.className = "top-clip-thumbnail";
            const title = document.createElement("span");
            title.className = "top-clip-title";
            title.textContent = " ";
            spacer.append(thumbnail, title);
            container.append(spacer);
        }
    }
}
