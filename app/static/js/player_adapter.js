export class PlayerAdapter {
    static hlsPlayers = new WeakMap();

    static get container() {
        const container = document.querySelector("#studio-player-container");
        if (!container) {
            throw new Error("O container do player não foi encontrado.");
        }
        return container;
    }

    static mount(context, container = this.container, channelKey = null) {
        this.clear(container);
        const sourceUrl = String(context.stream_or_video_url || "").trim();
        if (!sourceUrl && !context.is_live) return;

        const platform = String(context.platform || "").toLowerCase();
        const hasYoutubeMediaId = platform === "youtube" && this.youtubeMediaId(context);
        const isDirectVideo = sourceUrl && this.isDirectVideo(sourceUrl, context);
        if (
            context.content_type === "channel"
            && !context.is_live
            && platform !== "kick"
            && !hasYoutubeMediaId
            && !isDirectVideo
        ) {
            return;
        }

        if (platform === "youtube") {
            const mediaId = this.youtubeMediaId(context);
            if (mediaId) {
                this.appendIframe(
                    `https://www.youtube.com/embed/${mediaId}?autoplay=1&mute=1&rel=0`,
                    context.title || "YouTube video player",
                    "autoplay; encrypted-media; picture-in-picture",
                    container,
                );
                return;
            }
        }

        if (platform === "twitch") {
            if (context.is_live) {
                const channel = this.twitchChannel(context);
                if (!channel) {
                    this.appendPreview(context, sourceUrl, container);
                    return;
                }
                this.mountTwitchLive(context, channel, container);
                return;
            }
            const mediaId = String(context.media_id || "").trim();
            const hostname = window.location.hostname;
            const isIp = hostname.includes(":") || /^\d{1,3}(?:\.\d{1,3}){3}$/.test(hostname);
            const params = new URLSearchParams({
                parent: isIp ? "cubecortex.local" : hostname,
                autoplay: "true",
                muted: "true",
            });
            if (context.content_type === "vod" && mediaId) {
                params.set("video", mediaId);
            } else {
                const channel = this.twitchChannel(context);
                if (channel) {
                    params.set("channel", channel);
                } else {
                    this.appendPreview(context, sourceUrl, container);
                    return;
                }
            }
            this.appendIframe(
                `https://player.twitch.tv/?${params.toString()}`,
                context.title || "Twitch player",
                "autoplay; encrypted-media; picture-in-picture",
                container,
            );
            if (isIp) {
                const card = document.createElement("div");
                card.className = "player-preview-card twitch-ip-notice";
                const content = document.createElement("div");
                content.className = "player-preview-content";
                const message = document.createElement("span");
                message.textContent = "Twitch indisponível neste IP.";
                const link = document.createElement("a");
                link.href = "https://cubecortex.local:5000";
                link.textContent = "Abrir Cube Cortex";
                content.append(message, link);
                card.append(content);
                container.append(card);
            }
            return;
        }

        if (platform === "kick") {
            const channel = String(context.channel_handle || "").trim().replace(/^@/, "");
            if (!channel) {
                this.appendPreview(context, sourceUrl, container);
                return;
            }
            const params = new URLSearchParams({ autoplay: "true", muted: "true" });
            this.appendIframe(
                `https://player.kick.com/${encodeURIComponent(channel)}?${params.toString()}`,
                context.title || "Kick player",
                "autoplay; fullscreen; picture-in-picture",
                container,
            );
            return;
        }

        if (this.isDirectVideo(sourceUrl, context)) {
            const video = document.createElement("video");
            video.className = "player-media";
            video.controls = true;
            video.autoplay = true;
            video.muted = true;
            video.playsInline = true;
            video.preload = "metadata";
            video.setAttribute("muted", "");
            video.addEventListener("loadedmetadata", () => {
                if (!video.isConnected) return;
                window.dispatchEvent(new CustomEvent("cube:player-metadata", {
                    detail: { duration: video.duration, channelKey },
                }));
            }, { once: true });
            video.addEventListener("error", () => {
                if (!video.isConnected) return;
                window.dispatchEvent(new CustomEvent("cube:player-error", { detail: { channelKey } }));
            }, { once: true });
            video.src = sourceUrl;
            const thumbnail = this.thumbnail(context);
            if (thumbnail) video.poster = thumbnail;
            container.append(video);
            this.showPlayer();
            return;
        }

        this.appendPreview(context, sourceUrl, container);
    }

    static clear(container = this.container) {
        const player = this.hlsPlayers.get(container);
        if (player) {
            this.hlsPlayers.delete(container);
            clearTimeout(player.controlsTimer);
            player.controller.abort();
            player.hls?.destroy();
        }
        container.replaceChildren();
        if (container === this.container) {
            document.querySelector("#player-frame").classList.remove("has-video");
        }
    }

    static mountTwitchLive(context, channel, container) {
        const player = { controller: new AbortController(), hls: null, controlsTimer: null };
        this.hlsPlayers.set(container, player);
        const wrapper = document.createElement("div");
        wrapper.className = "twitch-player";
        const video = document.createElement("video");
        video.className = "player-media";
        video.autoplay = true;
        video.muted = true;
        video.playsInline = true;
        video.preload = "metadata";
        video.setAttribute("muted", "");
        video.setAttribute("aria-label", context.title || "Live da Twitch");
        wrapper.append(video);
        this.createTwitchControls(wrapper, video, player);
        container.append(wrapper);
        this.showPlayer();

        const fail = (message) => {
            if (this.hlsPlayers.get(container) !== player) return;
            this.clear(container);
            this.appendPreview(context, `https://www.twitch.tv/${encodeURIComponent(channel)}`, container, message);
        };
        video.addEventListener("error", () => fail("Não foi possível reproduzir a live da Twitch."));
        void (async () => {
            try {
                const response = await fetch(`/api/studio/twitch-hls?channel=${encodeURIComponent(channel)}`, {
                    signal: player.controller.signal,
                });
                const result = await response.json();
                if (this.hlsPlayers.get(container) !== player) return;
                if (!response.ok || result.status !== "ok" || !result.data?.playback_url) {
                    fail(result.error?.message || "Não foi possível carregar a live da Twitch.");
                    return;
                }
                if (window.Hls?.isSupported()) {
                    const hls = new window.Hls();
                    player.hls = hls;
                    hls.on(window.Hls.Events.ERROR, (_event, data) => {
                        if (data.fatal) fail("Não foi possível reproduzir a live da Twitch.");
                    });
                    hls.loadSource(result.data.playback_url);
                    hls.attachMedia(video);
                } else if (video.canPlayType("application/vnd.apple.mpegurl")) {
                    video.src = result.data.playback_url;
                } else {
                    fail("Este navegador não suporta a reprodução HLS.");
                }
            } catch (error) {
                if (error.name !== "AbortError") fail("Não foi possível carregar a live da Twitch.");
            }
        })();
    }

    static createTwitchControls(wrapper, video, player) {
        const signal = player.controller.signal;
        const controls = document.createElement("div");
        controls.className = "twitch-controls";
        const left = document.createElement("div");
        left.className = "twitch-controls-left";
        const makeButton = (label, iconClass) => {
            const button = document.createElement("button");
            button.type = "button";
            button.className = "twitch-control-button";
            button.setAttribute("aria-label", label);
            button.title = label;
            const icon = document.createElement("i");
            icon.className = `fa-solid ${iconClass}`;
            icon.setAttribute("aria-hidden", "true");
            button.append(icon);
            return { button, icon };
        };
        const play = makeButton("Reproduzir", "fa-play");
        const mute = makeButton("Ativar som", "fa-volume-xmark");
        const volume = document.createElement("input");
        volume.className = "twitch-volume";
        volume.type = "range";
        volume.min = "0";
        volume.max = "1";
        volume.step = "0.01";
        volume.value = "0";
        volume.setAttribute("aria-label", "Volume");
        const live = document.createElement("button");
        live.type = "button";
        live.className = "twitch-live-button";
        live.textContent = "● AO VIVO";
        live.setAttribute("aria-label", "Ir para a transmissão ao vivo");
        live.title = "Ir para a transmissão ao vivo";
        const fullscreen = makeButton("Tela cheia", "fa-expand");
        const status = document.createElement("span");
        status.className = "twitch-player-status";
        status.setAttribute("role", "status");
        status.hidden = true;
        left.append(play.button, mute.button, volume, live);
        controls.append(left, fullscreen.button);
        wrapper.append(controls, status);

        const reportError = (message) => {
            if (signal.aborted) return;
            status.textContent = message;
            status.hidden = false;
        };
        const startPlayback = () => {
            status.hidden = true;
            try {
                video.play().catch(() => reportError("Não foi possível iniciar a reprodução."));
            } catch {
                reportError("Não foi possível iniciar a reprodução.");
            }
        };
        const updatePlay = () => {
            const label = video.paused ? "Reproduzir" : "Pausar";
            play.button.setAttribute("aria-label", label);
            play.button.title = label;
            play.icon.className = `fa-solid ${video.paused ? "fa-play" : "fa-pause"}`;
        };
        let lastVolume = video.volume || 1;
        const updateVolume = () => {
            const muted = video.muted || video.volume === 0;
            volume.value = String(muted ? 0 : video.volume);
            const label = muted ? "Ativar som" : "Silenciar";
            mute.button.setAttribute("aria-label", label);
            mute.button.title = label;
            mute.icon.className = `fa-solid ${muted ? "fa-volume-xmark" : "fa-volume-high"}`;
        };
        const showControls = () => {
            wrapper.classList.add("is-controls-visible");
            clearTimeout(player.controlsTimer);
            player.controlsTimer = setTimeout(() => wrapper.classList.remove("is-controls-visible"), 2000);
        };
        wrapper.addEventListener("pointerenter", showControls, { signal });
        wrapper.addEventListener("pointermove", showControls, { signal });
        wrapper.addEventListener("pointerdown", showControls, { signal });
        wrapper.addEventListener("pointerleave", () => {
            clearTimeout(player.controlsTimer);
            wrapper.classList.remove("is-controls-visible");
        }, { signal });
        video.addEventListener("play", updatePlay, { signal });
        video.addEventListener("pause", updatePlay, { signal });
        video.addEventListener("volumechange", updateVolume, { signal });
        play.button.addEventListener("click", () => {
            if (video.paused) startPlayback();
            else video.pause();
        }, { signal });
        mute.button.addEventListener("click", () => {
            if (video.muted || video.volume === 0) {
                video.volume = lastVolume;
                video.muted = false;
            } else {
                lastVolume = video.volume;
                video.muted = true;
            }
            updateVolume();
        }, { signal });
        volume.addEventListener("input", () => {
            video.volume = Number(volume.value);
            video.muted = video.volume === 0;
            if (video.volume > 0) lastVolume = video.volume;
            updateVolume();
        }, { signal });
        live.addEventListener("click", () => {
            const seekable = video.seekable;
            if (!seekable.length) {
                reportError("A transmissão ainda não está pronta para sincronizar.");
                return;
            }
            const start = seekable.start(seekable.length - 1);
            const end = seekable.end(seekable.length - 1);
            const sync = player.hls?.liveSyncPosition;
            try {
                video.currentTime = Math.max(start, Math.min(end, Number.isFinite(sync) ? sync : end));
                startPlayback();
            } catch {
                reportError("Não foi possível sincronizar a transmissão.");
            }
        }, { signal });
        fullscreen.button.addEventListener("click", () => {
            try {
                const action = document.fullscreenElement === wrapper
                    ? document.exitFullscreen() : wrapper.requestFullscreen();
                action.catch(() => reportError("Não foi possível alterar a tela cheia."));
            } catch {
                reportError("Não foi possível alterar a tela cheia.");
            }
        }, { signal });
        document.addEventListener("fullscreenchange", () => {
            const active = document.fullscreenElement === wrapper;
            const label = active ? "Sair da tela cheia" : "Tela cheia";
            fullscreen.button.setAttribute("aria-label", label);
            fullscreen.button.title = label;
            fullscreen.icon.className = `fa-solid ${active ? "fa-compress" : "fa-expand"}`;
        }, { signal });
        updatePlay();
        updateVolume();
    }

    static youtubeMediaId(context) {
        const validId = (value) => /^[A-Za-z0-9_-]{11}$/.test(value);
        const mediaId = String(context.media_id || "").trim();
        if (validId(mediaId)) return mediaId;

        const sourceUrl = String(context.stream_or_video_url || "").trim();
        const webpageUrl = String(
            context.raw_metadata?.webpage_url || context.raw_metadata?.original_url || "",
        ).trim();
        return this.extractYoutubeId(sourceUrl) || this.extractYoutubeId(webpageUrl);
    }

    static extractYoutubeId(value) {
        const validId = (candidate) => /^[A-Za-z0-9_-]{11}$/.test(candidate);
        if (validId(value)) return value;
        try {
            const url = new URL(value, window.location.href);
            const hostname = url.hostname.toLowerCase();
            const segments = url.pathname.split("/").filter(Boolean);
            let candidate = "";
            if (hostname === "youtu.be" || hostname === "www.youtu.be") {
                candidate = segments[0] || "";
            } else if (url.pathname === "/watch") {
                candidate = url.searchParams.get("v") || "";
            } else {
                const mediaRoute = segments.findIndex((part) =>
                    ["live", "shorts", "embed", "v"].includes(part.toLowerCase()),
                );
                if (mediaRoute >= 0) candidate = segments[mediaRoute + 1] || "";
            }
            return validId(candidate) ? candidate : "";
        } catch {
            return "";
        }
    }

    static twitchChannel(context) {
        const rawMetadata = context.raw_metadata || {};
        const handle = String(
            context.channel_handle || rawMetadata.uploader_id || context.channel_name || "",
        ).trim().replace(/^@/, "");
        if (handle) return handle;
        const webpageUrl = String(rawMetadata.webpage_url || rawMetadata.original_url || "");
        try {
            const path = new URL(webpageUrl, window.location.href).pathname;
            const channel = path.split("/").filter(Boolean)[0] || "";
            return channel.toLowerCase() === "videos" ? "" : channel;
        } catch {
            return "";
        }
    }

    static isDirectVideo(sourceUrl, context) {
        const extension = String(context.raw_metadata?.ext || "").toLowerCase();
        if (["mp4", "webm", "m4v", "mov", "m3u8"].includes(extension)) return true;
        try {
            const pathname = new URL(sourceUrl, window.location.href).pathname.toLowerCase();
            return /\/media\//.test(pathname)
                || /\.(mp4|webm|m4v|mov|m3u8)$/.test(pathname);
        } catch {
            return false;
        }
    }

    static thumbnail(context) {
        return String(
            context.thumbnail_url
                || context.avatar_url
                || context.raw_metadata?.thumbnail
                || "",
        ).trim();
    }

    static appendIframe(
        sourceUrl,
        title,
        allow = "autoplay; encrypted-media; picture-in-picture",
        container = this.container,
    ) {
        const iframe = document.createElement("iframe");
        iframe.className = "player-media";
        iframe.src = sourceUrl;
        iframe.title = title;
        iframe.allow = allow;
        iframe.allowFullscreen = true;
        iframe.setAttribute("frameborder", "0");
        container.append(iframe);
        this.showPlayer();
    }

    static appendPreview(context, sourceUrl, container = this.container, messageText = "") {
        const card = document.createElement("div");
        card.className = "player-preview-card";
        const thumbnail = this.thumbnail(context);
        if (thumbnail) {
            const image = document.createElement("img");
            image.src = thumbnail;
            image.alt = "";
            card.append(image);
        }

        const content = document.createElement("div");
        content.className = "player-preview-content";
        const title = document.createElement("strong");
        title.textContent = context.title || "Prévia da transmissão";
        const message = document.createElement("span");
        message.textContent = messageText || "A plataforma não permite reprodução incorporada. Abra o conteúdo original.";
        content.append(title, message);

        const originalUrl = String(
            context.raw_metadata?.webpage_url
                || context.raw_metadata?.original_url
                || sourceUrl,
        ).trim();
        if (originalUrl) {
            const link = document.createElement("a");
            link.href = originalUrl;
            if (link.protocol === "http:" || link.protocol === "https:") {
                link.target = "_blank";
                link.rel = "noopener noreferrer";
                link.textContent = "Abrir transmissão original";
                content.append(link);
            }
        }
        card.append(content);
        container.append(card);
        this.showPlayer();
    }

    static showPlayer() {
        document.querySelector("#player-frame").classList.add("has-video");
    }
}
