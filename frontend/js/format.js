const euro = new Intl.NumberFormat("fr-FR", { style: "currency", currency: "EUR" });

export const formatPrice = (value) => euro.format(value);

export function formatUnitPrice(value, unit) {
    return `${euro.format(value)}/${unit === "unité" ? "unité" : unit}`;
}

export function formatDay(isoDate) {
    const date = new Date(`${isoDate}T12:00:00`);
    return date.toLocaleDateString("fr-FR", { day: "numeric", month: "short" });
}

export function timeAgo(isoDateTime) {
    if (!isoDateTime) return "";
    const seconds = Math.max(0, (Date.now() - new Date(isoDateTime).getTime()) / 1000);
    if (seconds < 90) return "à l'instant";
    const minutes = Math.round(seconds / 60);
    if (minutes < 60) return `il y a ${minutes} min`;
    const hours = Math.round(minutes / 60);
    return `il y a ${hours} h`;
}

export function plural(count, singular, pluralForm = `${singular}s`) {
    return `${count} ${count > 1 ? pluralForm : singular}`;
}

export function safeUrl(url) {
    return typeof url === "string" && /^https?:\/\//i.test(url) ? url : null;
}

// Readable text colour (dark or white) on a store's brand colour.
export function inkFor(hex) {
    const match = /^#?([0-9a-f]{6})$/i.exec(hex || "");
    if (!match) return "#ffffff";
    const n = parseInt(match[1], 16);
    const [r, g, b] = [(n >> 16) & 255, (n >> 8) & 255, n & 255].map((c) => {
        const s = c / 255;
        return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
    });
    const luminance = 0.2126 * r + 0.7152 * g + 0.0722 * b;
    return luminance > 0.45 ? "#111827" : "#ffffff";
}

export function debounce(fn, delay = 250) {
    let timer;
    return (...args) => {
        clearTimeout(timer);
        timer = setTimeout(() => fn(...args), delay);
    };
}
