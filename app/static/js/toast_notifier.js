export const ToastNotifier = {
    show({ title = "", message = "", type = "info", duration = 10000, thumbnailUrl, onClick }) {
        if (!Number.isFinite(duration) || duration <= 0) throw new RangeError("Duração do toast inválida.");
        const region = document.querySelector("#toast-container");
        const toast = document.createElement("div");
        toast.className = `toast is-${["success", "error", "info"].includes(type) ? type : "info"}`;
        toast.style.setProperty("--toast-duration", `${duration}ms`);
        const clickable = typeof onClick === "function";
        const main = document.createElement(clickable ? "button" : "div");
        main.className = "toast-main";
        if (clickable) main.type = "button";
        if (thumbnailUrl) {
            const image = document.createElement("img");
            image.className = "toast-thumbnail";
            image.src = thumbnailUrl;
            image.alt = "";
            main.append(image);
        }
        const content = document.createElement("div");
        content.className = "toast-content";
        if (title) {
            const heading = document.createElement("strong");
            heading.className = "toast-title";
            heading.textContent = title;
            content.append(heading);
        }
        const text = document.createElement("span");
        text.textContent = message;
        content.append(text);
        main.append(content);
        toast.append(main);
        const closeButton = document.createElement("button");
        closeButton.type = "button";
        closeButton.className = "toast-close";
        closeButton.setAttribute("aria-label", "Fechar notificação");
        closeButton.textContent = "×";
        toast.append(closeButton);
        const progress = document.createElement("div");
        progress.className = "toast-progress";
        progress.setAttribute("aria-hidden", "true");
        toast.append(progress);
        let closed = false;
        const close = () => {
            if (closed) return;
            closed = true;
            window.clearTimeout(timer);
            toast.classList.add("is-leaving");
            window.setTimeout(() => toast.remove(), 200);
        };
        closeButton.addEventListener("click", (event) => {
            event.stopPropagation();
            close();
        });
        if (clickable) {
            toast.classList.add("is-clickable");
            const activate = () => {
                if (closed) return;
                close();
                onClick();
            };
            toast.addEventListener("click", activate);
        }
        region.append(toast);
        const timer = window.setTimeout(close, duration);
    },
};
