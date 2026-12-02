function clipScore(clip) {
    if (clip.viral_score == null || clip.viral_score === "") return null;
    const score = Number(clip.viral_score);
    if (!Number.isFinite(score) || score < 0 || score > 10) return null;
    return score > 0 || String(clip.ai_summary || "").trim() ? score : null;
}

export function selectTopClips(clips) {
    return [...clips].sort((a, b) => {
        const aScore = clipScore(a);
        const bScore = clipScore(b);
        if (aScore !== null && bScore === null) return -1;
        if (aScore === null && bScore !== null) return 1;
        if (aScore !== null && bScore !== null && aScore !== bScore) return bScore - aScore;
        const left = a.created_at || "";
        const right = b.created_at || "";
        return (left < right ? 1 : left > right ? -1 : 0) || Number(b.id) - Number(a.id);
    }).slice(0, 5);
}

export function renderTopClips(container, count, clips, onOpen, formatTime, error = "") {
    const top = selectTopClips(clips);
    const key = JSON.stringify([top, error]);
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

    for (const [index, clip] of top.entries()) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = index === 0 ? "top-clip top-clip-podium" : "top-clip";
        const rank = document.createElement("span");
        rank.className = "top-clip-rank";
        if (index === 0) {
            const trophy = document.createElement("i");
            trophy.className = "fa-solid fa-trophy";
            trophy.setAttribute("aria-hidden", "true");
            rank.append(trophy);
        }
        const rankNumber = document.createElement("span");
        rankNumber.textContent = `#${index + 1}`;
        rank.append(rankNumber);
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
        thumbnail.append(duration);
        const title = document.createElement("span");
        title.className = "top-clip-title";
        title.textContent = clip.title || "Clipe sem título";
        title.title = title.textContent;
        const score = clipScore(clip);
        const ratingGroup = document.createElement("span");
        ratingGroup.className = "top-clip-rating";
        const face = document.createElement("i");
        const faceType = index === 0 || (score !== null && score >= 8)
            ? "grin-stars" : score !== null && score >= 6 ? "smile-beam" : "meh";
        face.className = `fa-solid fa-face-${faceType} top-clip-face top-clip-face-${faceType}`;
        face.setAttribute("aria-hidden", "true");
        const rating = document.createElement("span");
        rating.className = "top-clip-score";
        rating.textContent = score === null ? "—" : score.toFixed(1);
        const scoreLabel = score === null ? "Nota indisponível" : `Nota viral da IA: ${score.toFixed(1)} de 10`;
        button.setAttribute("aria-label", `Posição ${index + 1}. Abrir detalhes: ${title.textContent}. ${scoreLabel}. Duração ${duration.textContent}`);
        ratingGroup.append(face, rating);
        button.append(rank, thumbnail, title, ratingGroup);
        button.addEventListener("click", () => onOpen(clip));
        container.append(button);
    }
}
