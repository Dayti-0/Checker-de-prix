import { api, ApiError } from "./api.js";
import { priceChart } from "./chart.js";
import { $, append, clear, h, icon } from "./dom.js";
import {
    debounce,
    formatDay,
    formatPrice,
    formatUnitPrice,
    inkFor,
    plural,
    safeUrl,
    timeAgo,
} from "./format.js";
import { shoppingList } from "./list.js";
import { storage } from "./storage.js";

const EXAMPLES = ["Huile de tournesol", "Farine", "Lait demi-écrémé", "Café moulu", "Pâtes", "Eau minérale"];
const PRIMARY = 0.999; // relevance: the product *is* the searched item
const EXACT = 0.9; // relevance: every keyword present

const state = {
    stores: [],
    storeByKey: new Map(),
    selected: new Set(storage.get("stores", [])),
    postalCode: storage.get("postalCode", null),
    commune: storage.get("commune", null),
    sort: storage.get("sort", "relevance"),
    promoOnly: false,
    query: "",
    outcomes: new Map(), // store key -> { status, message, products, cached, fetched_at } | { status: "loading" }
    approximate: new Map(),
    controller: null,
    renderQueued: false,
};

const el = {
    form: $("#search-form"),
    input: $("#search-input"),
    searchBtn: $("#search-btn"),
    filters: $("#store-filters"),
    suggestions: $("#suggestions"),
    results: $("#results"),
    status: $("#store-status"),
    bestOffers: $("#best-offers"),
    bestOffersList: $("#best-offers-list"),
    count: $("#results-count"),
    grid: $("#results-grid"),
    empty: $("#empty-state"),
    approxNote: $("#approx-note"),
    sort: $("#sort-select"),
    promoOnly: $("#promo-only"),
    refresh: $("#refresh-btn"),
    locationBtn: $("#location-btn"),
    locationLabel: $("#location-label"),
    locationDialog: $("#location-dialog"),
    locationForm: $("#location-form"),
    postalInput: $("#postal-input"),
    communeHint: $("#commune-hint"),
    locateBtn: $("#locate-btn"),
    locationClear: $("#location-clear"),
    listBtn: $("#list-btn"),
    listCount: $("#list-count"),
    listPanel: $("#list-panel"),
    listBody: $("#list-body"),
    listFooter: $("#list-footer"),
    backdrop: $("#drawer-backdrop"),
    historyDialog: $("#history-dialog"),
    historyContent: $("#history-content"),
    basketDialog: $("#basket-dialog"),
    basketContent: $("#basket-content"),
    statusDialog: $("#status-dialog"),
    statusContent: $("#status-content"),
    statusBtn: $("#status-btn"),
    toasts: $("#toasts"),
};

// ---------------------------------------------------------------------------
// Boot
// ---------------------------------------------------------------------------

async function init() {
    bindEvents();
    renderLocation();
    renderListBadge();
    el.sort.value = state.sort;
    try {
        state.stores = await api.stores();
    } catch {
        toast("Impossible de charger les enseignes. Vérifiez que le serveur est lancé.", { error: true });
        state.stores = [];
    }
    state.storeByKey = new Map(state.stores.map((s) => [s.key, s]));
    const known = [...state.selected].filter((k) => state.storeByKey.has(k));
    state.selected = new Set(known.length ? known : state.stores.map((s) => s.key));
    renderFilters();
    renderSuggestions();

    const params = new URLSearchParams(location.search);
    const q = params.get("q");
    if (q) {
        el.input.value = q;
        search(q, { push: false });
    }
    registerServiceWorker();
}

function bindEvents() {
    el.form.addEventListener("submit", (event) => {
        event.preventDefault();
        const q = el.input.value.trim();
        if (q) search(q);
    });
    document.addEventListener("keydown", (event) => {
        const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement?.tagName);
        if (event.key === "/" && !typing) {
            event.preventDefault();
            el.input.focus();
            el.input.select();
        } else if (event.key === "Escape" && !el.listPanel.hidden && !document.querySelector("dialog[open]")) {
            // A dialog opened above the list handles its own Escape.
            closeDrawer();
        }
    });
    window.addEventListener("popstate", () => {
        const q = new URLSearchParams(location.search).get("q");
        if (q) {
            el.input.value = q;
            search(q, { push: false });
        } else {
            resetToHome();
        }
    });
    el.sort.addEventListener("change", () => {
        state.sort = el.sort.value;
        storage.set("sort", state.sort);
        renderResults();
    });
    el.promoOnly.addEventListener("change", () => {
        state.promoOnly = el.promoOnly.checked;
        renderResults();
    });
    el.refresh.addEventListener("click", () => state.query && search(state.query, { refresh: true, push: false }));

    // Location dialog
    el.locationBtn.addEventListener("click", openLocationDialog);
    el.locationForm.addEventListener("submit", saveLocation);
    el.postalInput.addEventListener("input", onPostalInput);
    el.locateBtn.addEventListener("click", locateMe);
    el.locationClear.addEventListener("click", () => {
        setLocation(null, null);
        el.locationDialog.close();
        toast("Code postal effacé.");
    });

    // Shopping list drawer
    el.listBtn.addEventListener("click", openDrawer);
    el.backdrop.addEventListener("click", closeDrawer);
    el.listPanel.querySelector("[data-close-drawer]").addEventListener("click", closeDrawer);
    shoppingList.subscribe(() => {
        renderListBadge();
        if (!el.listPanel.hidden) renderList();
        syncAddButtons();
    });

    // Dialog close buttons + light dismiss
    document.querySelectorAll("dialog").forEach((dialog) => {
        dialog.addEventListener("click", (event) => {
            if (event.target === dialog) dialog.close();
            if (event.target.closest("[data-close-dialog]")) dialog.close();
        });
    });
    el.statusBtn.addEventListener("click", openStatusDialog);

    // Broken product pictures -> placeholder (no inline handlers under CSP)
    document.addEventListener(
        "error",
        (event) => {
            const img = event.target;
            if (img instanceof HTMLImageElement && img.dataset.fallback !== "done") {
                img.dataset.fallback = "done";
                img.replaceWith(img.closest(".card-media") ? placeholderIcon() : h("span", { class: "thumb" }));
            }
        },
        true,
    );
}

// ---------------------------------------------------------------------------
// Store filters & suggestions
// ---------------------------------------------------------------------------

function storeStyle(storeKey) {
    const store = state.storeByKey.get(storeKey);
    const color = store?.color || "#3451d1";
    return { "--store": color, "--store-ink": inkFor(color) };
}

function renderFilters() {
    const legend = el.filters.querySelector("legend");
    clear(el.filters).append(legend);
    for (const store of state.stores) {
        const input = h("input", {
            type: "checkbox",
            value: store.key,
            checked: state.selected.has(store.key),
            "aria-describedby": store.requires_location ? `hint-${store.key}` : null,
        });
        input.addEventListener("change", () => {
            if (input.checked) state.selected.add(store.key);
            else state.selected.delete(store.key);
            if (state.selected.size === 0) {
                input.checked = true;
                state.selected.add(store.key);
                toast("Sélectionnez au moins une enseigne.");
                return;
            }
            storage.set("stores", [...state.selected]);
            if (state.query) search(state.query, { push: false });
        });
        el.filters.append(
            h("label", { class: "store-toggle", style: storeStyle(store.key) },
                input,
                h("span", {},
                    store.name,
                    store.requires_location && !state.postalCode
                        ? h("small", { id: `hint-${store.key}` }, "· code postal")
                        : null,
                ),
            ),
        );
    }
}

function renderSuggestions() {
    const recent = storage.get("recent", []).slice(0, 5);
    const items = recent.length ? recent : EXAMPLES;
    clear(el.suggestions).append(
        h("span", { class: "suggestions-label" }, recent.length ? "Recherches récentes" : "Idées de recherche"),
        ...items.map((term) =>
            h("button", {
                type: "button",
                class: "suggestion",
                onclick: () => {
                    el.input.value = term;
                    search(term);
                },
            }, term),
        ),
    );
}

function rememberSearch(query) {
    const recent = storage.get("recent", []).filter((q) => q.toLowerCase() !== query.toLowerCase());
    recent.unshift(query);
    storage.set("recent", recent.slice(0, 8));
}

// ---------------------------------------------------------------------------
// Search
// ---------------------------------------------------------------------------

async function search(query, { refresh = false, push = true } = {}) {
    query = query.trim().slice(0, 100);
    if (!query) return;
    state.controller?.abort();
    const controller = new AbortController();
    state.controller = controller;
    state.query = query;
    state.outcomes = new Map();
    state.approximate = new Map();
    const stores = state.stores.filter((s) => state.selected.has(s.key));
    for (const store of stores) state.outcomes.set(store.key, { status: "loading" });

    if (push) {
        const url = `${location.pathname}?q=${encodeURIComponent(query)}`;
        if (location.search !== `?q=${encodeURIComponent(query)}`) history.pushState({ q: query }, "", url);
    }
    document.title = `${query} — PrixMalin`;
    document.body.classList.add("has-results");
    el.results.hidden = false;
    el.searchBtn.disabled = true;
    el.grid.setAttribute("aria-busy", "true");
    renderStatus();
    renderResults();

    const params = {
        q: query,
        stores: stores.length < state.stores.length ? stores.map((s) => s.key).join(",") : null,
        postal_code: state.postalCode,
        refresh: refresh ? "true" : null,
    };
    try {
        await api.streamSearch(params, (event) => onSearchEvent(event, controller), controller.signal);
        if (state.controller === controller) rememberSearch(query);
    } catch (error) {
        if (error.name === "AbortError" || state.controller !== controller) return;
        for (const [key, outcome] of state.outcomes) {
            if (outcome.status === "loading") {
                state.outcomes.set(key, { status: "error", message: "Recherche interrompue.", products: [] });
            }
        }
        const message = error instanceof ApiError ? error.message : "Connexion au serveur impossible.";
        toast(message, { error: true, action: { label: "Réessayer", run: () => search(query, { push: false }) } });
    } finally {
        if (state.controller === controller) {
            el.searchBtn.disabled = false;
            el.grid.setAttribute("aria-busy", "false");
            scheduleRender();
        }
    }
}

function onSearchEvent(event, controller) {
    if (state.controller !== controller) return;
    if (event.type === "store") {
        const result = event.store;
        state.outcomes.set(result.store, { ...result, products: event.results || [] });
        state.approximate.set(result.store, Boolean(event.approximate));
        scheduleRender();
    }
}

function scheduleRender() {
    if (state.renderQueued) return;
    state.renderQueued = true;
    requestAnimationFrame(() => {
        state.renderQueued = false;
        renderStatus();
        renderResults();
    });
}

function resetToHome() {
    state.controller?.abort();
    state.query = "";
    el.input.value = "";
    document.body.classList.remove("has-results");
    el.results.hidden = true;
    document.title = "PrixMalin — Comparateur de prix des supermarchés";
    renderSuggestions();
}

// ---------------------------------------------------------------------------
// Rendering: status, best offers, product grid
// ---------------------------------------------------------------------------

const STATUS_TEXT = {
    loading: "recherche…",
    empty: "aucun produit",
    blocked: "bloqué par le site",
    timeout: "trop lent",
    error: "indisponible",
    location_required: "code postal requis",
};

function renderStatus() {
    clear(el.status);
    for (const [key, outcome] of state.outcomes) {
        const store = state.storeByKey.get(key);
        const detail =
            outcome.status === "ok"
                ? `${plural(outcome.count ?? outcome.products.length, "produit")}${outcome.cached && outcome.fetched_at ? ` · ${timeAgo(outcome.fetched_at)}` : ""}`
                : STATUS_TEXT[outcome.status] || outcome.status;
        const pill = h("span", {
            class: "status-pill",
            dataset: { status: outcome.status },
            title: outcome.message || "",
            style: storeStyle(key),
        },
            h("span", { class: "dot" }),
            h("span", { class: "store-name" }, store?.name || key),
            h("span", { class: "detail" }, detail),
        );
        if (outcome.status === "location_required") {
            pill.setAttribute("role", "button");
            pill.setAttribute("tabindex", "0");
            pill.addEventListener("click", openLocationDialog);
            pill.addEventListener("keydown", (e) => (e.key === "Enter" || e.key === " ") && openLocationDialog());
        }
        el.status.append(pill);
    }
}

function allProducts() {
    const products = [];
    for (const outcome of state.outcomes.values()) {
        if (outcome.products) products.push(...outcome.products);
    }
    return products;
}

const isBuyable = (p) => p.price != null && !p.available_from && p.in_stock !== false;

function dominantUnit(products) {
    const counts = new Map();
    for (const p of products) if (p.unit_price != null) counts.set(p.unit, (counts.get(p.unit) || 0) + 1);
    return [...counts.entries()].sort((a, b) => b[1] - a[1])[0]?.[0] ?? null;
}

function sortProducts(products) {
    // Products that *are* the searched item always come first ("huile de
    // tournesol" before "sardines à l'huile de tournesol"), whatever the sort.
    const tier = (p) => (p.relevance >= PRIMARY ? 0 : p.relevance >= EXACT ? 1 : 2);
    const group = (p) => (p.relevance >= PRIMARY ? 0 : 1);
    const byPrice = (a, b) => (a.price == null) - (b.price == null) || (a.price ?? 0) - (b.price ?? 0);
    const sorted = [...products];
    if (state.sort === "price") {
        sorted.sort((a, b) => group(a) - group(b) || byPrice(a, b));
    } else if (state.sort === "unit") {
        const unit = dominantUnit(products.filter((p) => group(p) === 0)) ?? dominantUnit(products);
        const rank = (p) => (p.unit_price == null ? 2 : p.unit === unit ? 0 : 1);
        sorted.sort((a, b) => group(a) - group(b) || rank(a) - rank(b)
            || (a.unit_price ?? 0) - (b.unit_price ?? 0) || byPrice(a, b));
    } else {
        sorted.sort((a, b) => tier(a) - tier(b) || byPrice(a, b));
    }
    return sorted;
}

function computeBadges(products) {
    const primary = products.filter((p) => p.relevance >= PRIMARY && isBuyable(p));
    const pool = primary.length ? primary : products.filter(isBuyable);
    const best = pool.reduce((min, p) => (min == null || p.price < min.price ? p : min), null);
    const unit = dominantUnit(pool);
    const bestUnit = pool
        .filter((p) => p.unit_price != null && p.unit === unit)
        .reduce((min, p) => (min == null || p.unit_price < min.unit_price ? p : min), null);
    return { bestId: best?.id, bestUnitId: bestUnit && bestUnit.id !== best?.id ? bestUnit.id : null, unit };
}

function renderResults() {
    const loading = [...state.outcomes.values()].filter((o) => o.status === "loading").length;
    let products = allProducts();
    const totalFound = products.length;
    if (state.promoOnly) products = products.filter((p) => p.original_price != null || p.promo_label);
    const sorted = sortProducts(products);
    const badges = computeBadges(products);

    const storesWithResults = [...state.outcomes.values()].filter((o) => o.products?.length).length;
    el.count.textContent = totalFound
        ? `${plural(sorted.length, "produit")} · ${plural(storesWithResults, "enseigne")}${loading ? " · recherche en cours…" : ""}`
        : loading
            ? "Recherche en cours…"
            : "Aucun résultat";
    const approxStores = [...state.approximate.entries()].filter(([, a]) => a).map(([k]) => k);
    el.approxNote.hidden = !(totalFound && approxStores.length && approxStores.length === storesWithResults);

    renderBestOffers();
    clear(el.grid);
    const fragment = document.createDocumentFragment();
    for (const product of sorted) fragment.append(productCard(product, badges));
    if (loading && sorted.length < 4) {
        for (let i = 0; i < Math.min(loading * 2, 4); i += 1) fragment.append(skeletonCard());
    }
    el.grid.append(fragment);
    renderEmptyState(sorted.length, totalFound, loading);
}

function renderEmptyState(shown, totalFound, loading) {
    if (shown || loading) {
        el.empty.hidden = true;
        return;
    }
    const outcomes = [...state.outcomes.values()];
    const needsLocation = outcomes.some((o) => o.status === "location_required");
    const failed = outcomes.filter((o) => ["blocked", "error", "timeout"].includes(o.status)).length;
    let title = "Aucun produit trouvé";
    let text = "Essayez un terme plus simple (« farine » plutôt que « farine de blé T45 bio 1 kg »).";
    if (totalFound && state.promoOnly) {
        title = "Aucune promotion en cours";
        text = "Décochez « Promos » pour voir tous les produits.";
    } else if (failed && failed === outcomes.length) {
        title = "Les enseignes ne répondent pas";
        text = "Les sites sont momentanément indisponibles ou bloquent les recherches automatiques. Réessayez dans quelques minutes.";
    }
    append(clear(el.empty), [
        h("h3", {}, title),
        h("p", {}, text),
        needsLocation
            ? h("p", {}, h("button", { type: "button", class: "btn btn-ghost", onclick: openLocationDialog },
                icon("pin"), "Indiquer mon code postal"))
            : null,
    ]);
    el.empty.hidden = false;
}

function renderBestOffers() {
    const cards = [];
    for (const [key, outcome] of state.outcomes) {
        const products = (outcome.products || []).filter(isBuyable);
        if (!products.length) continue;
        const primary = products.filter((p) => p.relevance >= PRIMARY);
        const pool = primary.length ? primary : products;
        const withUnit = pool.filter((p) => p.unit_price != null);
        const unit = dominantUnit(withUnit);
        const best = withUnit.length
            ? withUnit.filter((p) => p.unit === unit).reduce((a, b) => (b.unit_price < a.unit_price ? b : a))
            : pool.reduce((a, b) => (b.price < a.price ? b : a));
        cards.push({ key, product: best });
    }
    if (cards.length < 2) {
        el.bestOffers.hidden = true;
        return;
    }
    const units = new Set(cards.map((c) => c.product.unit).filter(Boolean));
    const comparableByUnit = units.size === 1 && cards.every((c) => c.product.unit_price != null);
    const winner = cards.reduce((a, b) => {
        const va = comparableByUnit ? a.product.unit_price : a.product.price;
        const vb = comparableByUnit ? b.product.unit_price : b.product.price;
        return vb < va ? b : a;
    });
    clear(el.bestOffersList);
    for (const { key, product } of cards) {
        const isWinner = product === winner.product;
        el.bestOffersList.append(
            h("article", { class: `offer-card${isWinner ? " is-best" : ""}`, style: storeStyle(key) },
                h("div", { class: "offer-head" },
                    h("span", { class: "offer-store" }, product.store_name),
                    isWinner ? h("span", { class: "tag tag-best" }, comparableByUnit ? `Moins cher au ${product.unit}` : "Moins cher") : null,
                ),
                h("span", { class: "offer-price" }, formatPrice(product.price)),
                product.unit_price != null
                    ? h("span", { class: "offer-unit" }, `soit ${formatUnitPrice(product.unit_price, product.unit)}`)
                    : null,
                h("span", { class: "offer-name" }, [product.name, product.quantity].filter(Boolean).join(" · ")),
            ),
        );
    }
    el.bestOffers.hidden = false;
}

function placeholderIcon() {
    return icon("list", "icon placeholder");
}

function productCard(product, badges) {
    const tags = [h("span", { class: "store-badge" }, product.store_name)];
    if (product.id === badges.bestId) tags.push(h("span", { class: "tag tag-best" }, icon("check"), "Meilleur prix"));
    if (product.id === badges.bestUnitId) {
        tags.push(h("span", { class: "tag tag-best" }, icon("scale"), `Meilleur prix au ${badges.unit}`));
    }
    if (product.promo_label) tags.push(h("span", { class: "tag tag-promo" }, product.promo_label));
    else if (product.original_price != null) {
        const pct = Math.round((1 - product.price / product.original_price) * 100);
        tags.push(h("span", { class: "tag tag-promo" }, `Promo -${pct} %`));
    }
    if (product.available_from) tags.push(h("span", { class: "tag tag-soon" }, `Dès le ${formatDay(product.available_from)}`));
    if (product.in_stock === false) tags.push(h("span", { class: "tag tag-muted" }, "Indisponible"));
    if (product.relevance < EXACT) tags.push(h("span", { class: "tag tag-muted" }, "Approchant"));

    const image = safeUrl(product.image_url)
        ? h("img", { src: product.image_url, alt: "", loading: "lazy", decoding: "async", referrerpolicy: "no-referrer" })
        : placeholderIcon();

    const meta = [product.brand, product.quantity].filter(Boolean).join(" · ");
    const pricing = h("div", { class: "card-pricing" });
    if (product.price != null) {
        append(pricing, [
            h("span", { class: "price" }, formatPrice(product.price)),
            product.original_price != null ? h("span", { class: "price-old" }, formatPrice(product.original_price)) : null,
            product.unit_price != null
                ? h("span", { class: "price-unit" }, formatUnitPrice(product.unit_price, product.unit))
                : product.price_per_unit ? h("span", { class: "price-unit" }, product.price_per_unit) : null,
        ]);
    } else {
        pricing.append(h("span", { class: "price-none" }, "Prix non communiqué"));
    }

    const addBtn = h("button", {
        type: "button",
        class: "btn btn-ghost btn-sm btn-add",
        dataset: { productId: product.id, productName: product.name },
        onclick: () => {
            if (shoppingList.has(product.id)) {
                openDrawer(); // quantities are adjusted in the list itself
                return;
            }
            shoppingList.add(product, state.query);
            toast(`« ${product.name} » ajouté à la liste.`, { action: { label: "Voir", run: openDrawer } });
        },
    });
    renderAddButton(addBtn);

    const link = safeUrl(product.product_url);
    const isBest = product.id === badges.bestId;
    return h("article", {
        class: `card${isBest ? " is-best" : ""}${product.in_stock === false || product.available_from ? " is-unavailable" : ""}`,
        style: storeStyle(product.store),
    },
        h("div", { class: "card-media" }, image, h("div", { class: "card-tags" }, tags)),
        h("div", { class: "card-body" },
            h("h3", { class: "card-name", title: product.name }, product.name),
            meta ? h("p", { class: "card-meta" }, meta) : null,
            pricing,
            product.price_note ? h("p", { class: "price-note" }, product.price_note) : null,
        ),
        h("div", { class: "card-actions" },
            addBtn,
            h("button", {
                type: "button",
                class: "icon-btn",
                title: "Historique des prix",
                "aria-label": `Historique des prix de ${product.name}`,
                onclick: () => openHistory(product),
            }, icon("chart")),
            link
                ? h("a", {
                    class: "icon-btn",
                    href: link,
                    target: "_blank",
                    rel: "noopener noreferrer",
                    title: `Voir sur le site ${product.store_name}`,
                    "aria-label": `Voir ${product.name} sur le site ${product.store_name}`,
                }, icon("external"))
                : null,
        ),
    );
}

function skeletonCard() {
    return h("div", { class: "card skeleton", "aria-hidden": "true" },
        h("div", { class: "card-media" }),
        h("div", { class: "card-body" }, h("div", { class: "line" }), h("div", { class: "line w-60" }), h("div", { class: "line w-40" })),
    );
}

// The visible text stays part of the accessible name (WCAG 2.5.3), the
// product name tells the many "Ajouter" buttons apart for screen readers.
function renderAddButton(button) {
    const inList = shoppingList.has(button.dataset.productId);
    const name = button.dataset.productName;
    button.classList.toggle("is-added", inList);
    button.setAttribute("aria-label", inList ? `Dans la liste : ${name}, ouvrir la liste` : `Ajouter ${name} à la liste`);
    button.replaceChildren(icon(inList ? "check" : "plus"), h("span", {}, inList ? "Dans la liste" : "Ajouter"));
}

function syncAddButtons() {
    document.querySelectorAll(".btn-add").forEach(renderAddButton);
}

// ---------------------------------------------------------------------------
// Location
// ---------------------------------------------------------------------------

function renderLocation() {
    el.locationLabel.textContent = state.postalCode
        ? [state.postalCode, state.commune].filter(Boolean).join(" · ")
        : "Code postal";
    el.locationBtn.classList.toggle("is-set", Boolean(state.postalCode));
    el.locationBtn.title = state.postalCode ? "Modifier votre code postal" : "Indiquer votre code postal";
}

function setLocation(postalCode, commune) {
    const changed = postalCode !== state.postalCode;
    state.postalCode = postalCode;
    state.commune = commune;
    if (postalCode) {
        storage.set("postalCode", postalCode);
        storage.set("commune", commune);
    } else {
        storage.remove("postalCode");
        storage.remove("commune");
    }
    renderLocation();
    renderFilters();
    if (changed && state.query) search(state.query, { push: false });
}

function openLocationDialog() {
    el.postalInput.value = state.postalCode || "";
    el.communeHint.textContent = state.commune || "";
    el.communeHint.classList.remove("is-error");
    el.locationDialog.showModal();
    el.postalInput.focus();
}

const lookupCommune = debounce(async (postalCode) => {
    try {
        const { communes } = await api.communes(postalCode);
        if (el.postalInput.value !== postalCode) return;
        el.communeHint.textContent = communes.length ? communes.join(", ") : "";
        el.locationForm.dataset.commune = communes.length === 1 ? communes[0] : "";
    } catch {
        /* optional enrichment */
    }
}, 300);

function onPostalInput() {
    el.postalInput.value = el.postalInput.value.replace(/\D/g, "").slice(0, 5);
    el.communeHint.classList.remove("is-error");
    el.communeHint.textContent = "";
    el.locationForm.dataset.commune = "";
    if (el.postalInput.value.length === 5) lookupCommune(el.postalInput.value);
}

function saveLocation(event) {
    event.preventDefault();
    const postalCode = el.postalInput.value.trim();
    if (!/^\d{5}$/.test(postalCode)) {
        el.communeHint.textContent = "Le code postal doit contenir 5 chiffres.";
        el.communeHint.classList.add("is-error");
        el.postalInput.focus();
        return;
    }
    setLocation(postalCode, el.locationForm.dataset.commune || null);
    el.locationDialog.close();
    toast(`Code postal ${postalCode} enregistré.`);
}

function locateMe() {
    if (!navigator.geolocation) {
        toast("La géolocalisation n'est pas disponible sur cet appareil.", { error: true });
        return;
    }
    el.communeHint.textContent = "Localisation en cours…";
    navigator.geolocation.getCurrentPosition(
        async (position) => {
            try {
                const found = await api.reverse(position.coords.latitude.toFixed(4), position.coords.longitude.toFixed(4));
                el.postalInput.value = found.postal_code;
                el.communeHint.textContent = found.city || "";
                el.locationForm.dataset.commune = found.city || "";
            } catch (error) {
                el.communeHint.textContent = error.message || "Position introuvable.";
                el.communeHint.classList.add("is-error");
            }
        },
        () => {
            el.communeHint.textContent = "Accès à la position refusé : saisissez votre code postal.";
            el.communeHint.classList.add("is-error");
        },
        { timeout: 10000, maximumAge: 600000 },
    );
}

// ---------------------------------------------------------------------------
// Shopping list
// ---------------------------------------------------------------------------

function renderListBadge() {
    const count = shoppingList.count();
    el.listCount.hidden = count === 0;
    el.listCount.textContent = String(count);
    // Starts with the visible text ("Ma liste 3") so that voice control users can say what they see.
    el.listBtn.setAttribute("aria-label", count ? `Ma liste ${plural(count, "article")}` : "Ma liste");
}

function openDrawer() {
    renderList();
    el.listPanel.hidden = false;
    el.backdrop.hidden = false;
    el.listBtn.setAttribute("aria-expanded", "true");
    document.body.classList.add("drawer-open");
    document.body.style.setProperty("overflow", "hidden");
    el.listPanel.focus();
}

function closeDrawer() {
    el.listPanel.hidden = true;
    el.backdrop.hidden = true;
    el.listBtn.setAttribute("aria-expanded", "false");
    document.body.classList.remove("drawer-open");
    document.body.style.removeProperty("overflow");
    el.listBtn.focus();
}

function renderList() {
    clear(el.listBody);
    clear(el.listFooter);
    const groups = shoppingList.groups();
    if (!groups.length) {
        el.listBody.append(
            h("div", { class: "drawer-empty" },
                icon("list"),
                h("p", {}, h("strong", {}, "Votre liste est vide.")),
                h("p", {}, "Ajoutez des produits depuis les résultats pour comparer le total par enseigne."),
            ),
        );
        return;
    }
    for (const group of groups) {
        el.listBody.append(
            h("section", { class: "list-group", style: storeStyle(group.store) },
                h("div", { class: "list-group-head" },
                    h("span", { class: "store-badge" }, group.store_name),
                    h("strong", {}, formatPrice(group.total)),
                ),
                group.items.map(listItem),
            ),
        );
    }
    el.listFooter.append(
        h("div", { class: "totals-row" },
            h("span", {}, `Total (${plural(shoppingList.count(), "article")})`),
            h("strong", {}, formatPrice(shoppingList.total())),
        ),
        h("button", { type: "button", class: "btn btn-primary btn-block", onclick: openBasketComparison },
            icon("scale"), "Comparer ma liste entre enseignes"),
        h("div", { class: "footer-actions" },
            h("button", { type: "button", class: "btn btn-ghost btn-sm", onclick: copyList }, icon("copy"), "Copier"),
            h("button", {
                type: "button",
                class: "btn btn-ghost btn-sm",
                onclick: () => {
                    if (confirm("Vider toute la liste de courses ?")) shoppingList.clear();
                },
            }, icon("trash"), "Vider"),
        ),
    );
}

function listItem(item) {
    const image = safeUrl(item.image_url)
        ? h("img", { src: item.image_url, alt: "", loading: "lazy", referrerpolicy: "no-referrer" })
        : h("span", { class: "thumb" });
    const sub = [item.quantity, item.unit_price != null ? formatUnitPrice(item.unit_price, item.unit) : null]
        .filter(Boolean)
        .join(" · ");
    return h("div", { class: "list-item" },
        image,
        h("div", {},
            safeUrl(item.product_url)
                ? h("a", { class: "list-item-name", href: item.product_url, target: "_blank", rel: "noopener noreferrer" }, item.name)
                : h("span", { class: "list-item-name" }, item.name),
            sub ? h("div", { class: "list-item-sub" }, sub) : null,
        ),
        h("div", { class: "list-item-side" },
            h("span", { class: "list-item-total" }, item.price != null ? formatPrice(item.price * item.count) : "—"),
            h("div", { class: "stepper" },
                h("button", {
                    type: "button",
                    "aria-label": item.count > 1 ? "Retirer un" : "Supprimer",
                    onclick: () => shoppingList.setCount(item.id, item.count - 1),
                }, icon(item.count > 1 ? "minus" : "trash")),
                h("span", { "aria-live": "polite" }, String(item.count)),
                h("button", {
                    type: "button",
                    "aria-label": "Ajouter un",
                    onclick: () => shoppingList.setCount(item.id, item.count + 1),
                }, icon("plus")),
            ),
        ),
    );
}

async function copyList() {
    try {
        await navigator.clipboard.writeText(shoppingList.asText());
        toast("Liste copiée dans le presse-papiers.");
    } catch {
        toast("Copie impossible sur ce navigateur.", { error: true });
    }
}

async function openBasketComparison() {
    const items = shoppingList.basketQueries();
    clear(el.basketContent).append(
        h("p", { class: "muted" }, `Recherche des ${plural(items.length, "produit")} de votre liste dans chaque enseigne…`),
        h("div", { class: "basket-grid" }, state.stores.filter((s) => state.selected.has(s.key)).map(() => skeletonLine())),
    );
    el.basketDialog.showModal();
    try {
        const data = await api.compareBasket({
            items,
            stores: [...state.selected],
            postal_code: state.postalCode,
        });
        renderBasket(data, items.length);
    } catch (error) {
        clear(el.basketContent).append(h("p", { class: "hint is-error" }, error.message || "Comparaison impossible."));
    }
}

function skeletonLine() {
    return h("div", { class: "basket-store skeleton" }, h("div", { class: "line" }), h("div", { class: "line w-60" }));
}

function renderBasket(data, itemCount) {
    clear(el.basketContent);
    el.basketContent.append(
        h("p", { class: "muted" },
            "Pour chaque produit de votre liste, le moins cher correspondant est retenu dans chaque enseigne. Les quantités de votre liste sont appliquées."),
    );
    const ranked = [...data.stores].sort((a, b) =>
        (b.found - a.found) || ((a.total ?? Infinity) - (b.total ?? Infinity)));
    const grid = h("div", { class: "basket-grid" });
    for (const store of ranked) {
        const isBest = store.store === data.cheapest_store;
        const lines = store.lines.map((line) =>
            line.product
                ? h("div", {}, `${line.quantity} × ${line.product.name}${line.product.quantity ? ` (${line.product.quantity})` : ""} — ${formatPrice(line.line_total)}`)
                : h("div", { class: "missing" }, `${line.quantity} × ${line.query} — non trouvé`),
        );
        grid.append(
            h("article", { class: `basket-store${isBest ? " is-best" : ""}`, style: storeStyle(store.store) },
                h("div", { class: "basket-store-head" },
                    h("div", { class: "basket-store-name" },
                        h("strong", {}, store.store_name),
                        isBest ? h("span", { class: "tag tag-best" }, icon("check"), "Le moins cher") : null,
                    ),
                    h("span", { class: "basket-total" }, store.total != null ? formatPrice(store.total) : "—"),
                ),
                h("div", { class: "muted" },
                    store.found
                        ? `${plural(store.found, "produit trouvé", "produits trouvés")} sur ${itemCount}`
                        : store.message || "Aucun produit correspondant trouvé"),
                store.found
                    ? h("details", { class: "basket-details", open: store.found < itemCount },
                        h("summary", {}, "Détail"), h("div", { class: "basket-lines" }, lines))
                    : null,
            ),
        );
    }
    el.basketContent.append(grid);
}

// ---------------------------------------------------------------------------
// Price history & status dialogs
// ---------------------------------------------------------------------------

async function openHistory(product) {
    clear(el.historyContent).append(
        h("p", {}, h("strong", {}, product.name), " — ", product.store_name),
        h("p", { class: "muted" }, "Chargement…"),
    );
    el.historyDialog.showModal();
    try {
        const data = await api.history(product.id, state.postalCode);
        const points = data.points;
        const prices = points.map((p) => p.price);
        const current = prices[prices.length - 1];
        append(clear(el.historyContent), [
            h("p", {}, h("strong", {}, product.name), " — ", product.store_name),
            points.length > 1
                ? [
                    h("div", { class: "history-stats" },
                        stat("Prix actuel", formatPrice(current)),
                        stat("Plus bas", formatPrice(Math.min(...prices))),
                        stat("Plus haut", formatPrice(Math.max(...prices))),
                    ),
                    priceChart(points),
                    h("p", { class: "muted" }, `${plural(points.length, "relevé")} depuis le ${formatDay(points[0].date)}`),
                ]
                : [
                    h("div", { class: "history-stats" }, stat(`Relevé du ${formatDay(points[0].date)}`, formatPrice(current))),
                    h("p", { class: "muted" },
                        "L'historique se construit au fil des recherches (un relevé par jour). Revenez dans quelques jours pour suivre l'évolution du prix."),
                ],
        ]);
    } catch (error) {
        clear(el.historyContent).append(
            h("p", {}, h("strong", {}, product.name)),
            h("p", { class: "muted" }, error.status === 404 ? "Pas encore d'historique pour ce produit." : error.message),
        );
    }
}

function stat(label, value) {
    return h("div", { class: "stat" }, h("div", { class: "stat-label" }, label), h("div", { class: "stat-value" }, value));
}

const HEALTH_TEXT = { ok: "Opérationnelle", degraded: "Perturbée", down: "En panne", unknown: "Pas encore utilisée" };

async function openStatusDialog() {
    clear(el.statusContent).append(h("p", { class: "muted" }, "Chargement…"));
    el.statusDialog.showModal();
    try {
        const { stores } = await api.status();
        clear(el.statusContent).append(
            h("div", { class: "status-list" },
                stores.map((s) =>
                    h("div", { class: "status-row" },
                        h("div", {},
                            h("strong", {}, s.store_name),
                            h("small", {},
                                s.runs_24h
                                    ? `${Math.round((s.success_rate_24h ?? 0) * 100)} % de réussite sur 24 h (${plural(s.runs_24h, "recherche")})`
                                    : "Aucune recherche récente",
                            ),
                            s.paused_until ? h("small", {}, `En pause jusqu'à ${new Date(s.paused_until).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" })}`) : null,
                        ),
                        h("span", { class: `health health-${s.status}` }, HEALTH_TEXT[s.status] || s.status),
                    ),
                ),
            ),
            h("p", { class: "muted" }, "Certaines enseignes protègent leur site contre les robots : leurs prix peuvent être momentanément indisponibles."),
        );
    } catch (error) {
        clear(el.statusContent).append(h("p", { class: "hint is-error" }, error.message));
    }
}

// ---------------------------------------------------------------------------
// Toasts & service worker
// ---------------------------------------------------------------------------

function toast(message, { error = false, action = null, duration = 3500 } = {}) {
    const node = h("div", { class: `toast${error ? " is-error" : ""}` },
        h("span", {}, message),
        action
            ? h("button", {
                type: "button",
                class: "btn-link",
                onclick: () => {
                    node.remove();
                    action.run();
                },
            }, action.label)
            : null,
    );
    el.toasts.append(node);
    while (el.toasts.children.length > 3) el.toasts.firstChild.remove();
    setTimeout(() => node.remove(), action ? duration + 2500 : duration);
}

function registerServiceWorker() {
    if ("serviceWorker" in navigator && location.protocol !== "file:") {
        navigator.serviceWorker.register("/sw.js").catch(() => {});
    }
}

init();
