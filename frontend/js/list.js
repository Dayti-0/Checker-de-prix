// Shopping list model, persisted on the device (localStorage).
import { storage } from "./storage.js";
import { formatPrice } from "./format.js";

const KEY = "list";
const listeners = new Set();
let items = sanitize(storage.get(KEY, []));

function sanitize(value) {
    if (!Array.isArray(value)) return [];
    return value.filter((item) => item && typeof item.id === "string" && typeof item.name === "string");
}

function save() {
    storage.set(KEY, items);
    listeners.forEach((fn) => fn(items));
}

export const shoppingList = {
    items: () => items,
    count: () => items.reduce((sum, item) => sum + item.count, 0),
    has: (id) => items.some((item) => item.id === id),
    subscribe(fn) {
        listeners.add(fn);
        return () => listeners.delete(fn);
    },
    add(product, query) {
        const existing = items.find((item) => item.id === product.id);
        if (existing) {
            existing.count += 1;
        } else {
            items.push({
                id: product.id,
                store: product.store,
                store_name: product.store_name,
                name: product.name,
                brand: product.brand,
                quantity: product.quantity,
                price: product.price,
                unit_price: product.unit_price,
                unit: product.unit,
                image_url: product.image_url,
                product_url: product.product_url,
                // The search term only describes the product when the product *is*
                // the searched item (not "sardines" found for "huile de tournesol").
                query: query && product.relevance >= 0.999 ? query : product.name,
                count: 1,
                added_at: Date.now(),
            });
        }
        save();
    },
    setCount(id, count) {
        const item = items.find((entry) => entry.id === id);
        if (!item) return;
        if (count <= 0) items = items.filter((entry) => entry.id !== id);
        else item.count = Math.min(count, 99);
        save();
    },
    remove(id) {
        items = items.filter((entry) => entry.id !== id);
        save();
    },
    clear() {
        items = [];
        save();
    },
    /** Items grouped by store with subtotals. */
    groups() {
        const groups = new Map();
        for (const item of items) {
            if (!groups.has(item.store)) {
                groups.set(item.store, { store: item.store, store_name: item.store_name, items: [], total: 0, unpriced: 0 });
            }
            const group = groups.get(item.store);
            group.items.push(item);
            if (item.price != null) group.total += item.price * item.count;
            else group.unpriced += 1;
        }
        return [...groups.values()];
    },
    total() {
        return items.reduce((sum, item) => sum + (item.price ?? 0) * item.count, 0);
    },
    /**
     * Search terms of the list for the basket comparison. Items found with the
     * same search add up within a store (two different coffees = 2 coffees),
     * but the same need noted at several stores counts once: adding the oil
     * of Aldi and the oil of Carrefour means "1 bottle of oil", not 2.
     */
    basketQueries() {
        const merged = new Map();
        for (const item of items) {
            const key = item.query.trim().toLowerCase();
            const entry = merged.get(key) || { query: item.query.trim(), perStore: new Map() };
            entry.perStore.set(item.store, (entry.perStore.get(item.store) || 0) + item.count);
            merged.set(key, entry);
        }
        return [...merged.values()].slice(0, 30).map(({ query, perStore }) => ({
            query,
            quantity: Math.min(99, Math.max(...perStore.values())),
        }));
    },
    asText() {
        const lines = ["Ma liste PrixMalin", ""];
        for (const group of this.groups()) {
            lines.push(`— ${group.store_name} —`);
            for (const item of group.items) {
                const price = item.price != null ? ` — ${formatPrice(item.price * item.count)}` : "";
                const size = item.quantity ? ` (${item.quantity})` : "";
                lines.push(`• ${item.count} × ${item.name}${size}${price}`);
            }
            lines.push(`Sous-total : ${formatPrice(group.total)}`, "");
        }
        lines.push(`Total : ${formatPrice(this.total())}`);
        return lines.join("\n");
    },
};
