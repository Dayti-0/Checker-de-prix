export class ApiError extends Error {
    constructor(message, status) {
        super(message);
        this.status = status;
    }
}

async function failure(response) {
    let detail = null;
    try {
        detail = (await response.json()).detail;
    } catch {
        /* not JSON */
    }
    if (response.status === 429) {
        detail = detail || "Trop de recherches, patientez quelques secondes.";
    }
    return new ApiError(detail || `Erreur serveur (${response.status})`, response.status);
}

async function getJSON(url, options) {
    const response = await fetch(url, options);
    if (!response.ok) throw await failure(response);
    return response.json();
}

function query(params) {
    const search = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
        if (value != null && value !== "" && value !== false) search.set(key, value);
    }
    return search.toString();
}

export const api = {
    stores: () => getJSON("/api/stores"),
    status: () => getJSON("/api/status"),
    communes: (postalCode) => getJSON(`/api/geo/communes?${query({ postal_code: postalCode })}`),
    reverse: (lat, lon) => getJSON(`/api/geo/reverse?${query({ lat, lon })}`),
    history: (productId, postalCode) =>
        getJSON(`/api/products/${encodeURIComponent(productId)}/history?${query({ postal_code: postalCode })}`),
    compareBasket: (body) =>
        getJSON("/api/basket/compare", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body),
        }),

    /** Streams NDJSON search events and calls onEvent for each of them. */
    async streamSearch(params, onEvent, signal) {
        const response = await fetch(`/api/search/stream?${query(params)}`, {
            signal,
            headers: { Accept: "application/x-ndjson" },
        });
        if (!response.ok) throw await failure(response);
        if (!response.body || !response.body.getReader) {
            const text = await response.text();
            text.split("\n").filter((line) => line.trim()).forEach((line) => onEvent(JSON.parse(line)));
            return;
        }
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        for (;;) {
            const { value, done } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            let newline;
            while ((newline = buffer.indexOf("\n")) >= 0) {
                const line = buffer.slice(0, newline).trim();
                buffer = buffer.slice(newline + 1);
                if (line) onEvent(JSON.parse(line));
            }
        }
        buffer += decoder.decode();
        if (buffer.trim()) onEvent(JSON.parse(buffer));
    },
};
