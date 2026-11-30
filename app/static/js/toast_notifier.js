export const ToastNotifier = {
    show({ title = "", message = "", type = "info", duration = 4200 }) {
        const region = document.querySelector("#toast-region");
        const toast = document.createElement("div");
        toast.className = `toast is-${["success", "error", "info"].includes(type) ? type : "info"}`;

        if (title) {
            const heading = document.createElement("strong");
            heading.className = "toast-title";
            heading.textContent = title;
            toast.append(heading);
        }
        const text = document.createElement("span");
        text.textContent = message;
        toast.append(text);
        region.append(toast);

        window.setTimeout(() => {
            toast.classList.add("is-leaving");
            window.setTimeout(() => toast.remove(), 200);
        }, duration);
    },
};
