// Minimal SVG line chart for price history (no dependency).
import { svg } from "./dom.js";
import { formatDay, formatPrice } from "./format.js";

export function priceChart(points, { width = 640, height = 220 } = {}) {
    const pad = { top: 16, right: 16, bottom: 28, left: 56 };
    const innerW = width - pad.left - pad.right;
    const innerH = height - pad.top - pad.bottom;
    const prices = points.map((p) => p.price);
    let min = Math.min(...prices);
    let max = Math.max(...prices);
    if (max - min < 0.01) {
        min -= 0.5;
        max += 0.5;
    }
    const margin = (max - min) * 0.15;
    min = Math.max(0, min - margin);
    max += margin;
    const x = (i) => pad.left + (points.length === 1 ? innerW / 2 : (i / (points.length - 1)) * innerW);
    const y = (v) => pad.top + innerH - ((v - min) / (max - min)) * innerH;

    const root = svg("svg", {
        class: "chart",
        viewBox: `0 0 ${width} ${height}`,
        role: "img",
        "aria-label": `Évolution du prix sur ${points.length} relevés`,
    });
    for (let i = 0; i <= 3; i += 1) {
        const value = min + ((max - min) * i) / 3;
        root.append(
            svg("line", { class: "grid", x1: pad.left, x2: width - pad.right, y1: y(value), y2: y(value) }),
            svg("text", { x: pad.left - 8, y: y(value) + 4, "text-anchor": "end" }, formatPrice(value)),
        );
    }
    const path = points.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p.price).toFixed(1)}`).join(" ");
    const area = `${path} L${x(points.length - 1).toFixed(1)},${pad.top + innerH} L${x(0).toFixed(1)},${pad.top + innerH} Z`;
    root.append(svg("path", { class: "area", d: area, opacity: 0.6 }), svg("path", { class: "line", d: path }));
    points.forEach((p, i) => {
        const dot = svg("circle", { class: "dot", cx: x(i), cy: y(p.price), r: 3.5 });
        dot.append(svg("title", {}, `${formatDay(p.date)} : ${formatPrice(p.price)}`));
        root.append(dot);
    });
    const labelIdx = points.length > 1 ? [0, points.length - 1] : [0];
    for (const i of labelIdx) {
        root.append(
            svg("text", { x: x(i), y: height - 8, "text-anchor": i === 0 && points.length > 1 ? "start" : "end" },
                formatDay(points[i].date)),
        );
    }
    return root;
}
