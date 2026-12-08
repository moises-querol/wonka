"use strict";
// Bar charts drawn as inline SVG by the page's own script: no chart library
// and no request. `barChart(labels, series, options)` stacks each series'
// value of each label, the oldest label at the left; any view may reuse it.
// Text goes in as `textContent`, never as markup.
const SVG_NS = (() => {
  const holder = document.createElement("div");
  holder.innerHTML = "<svg></svg>";
  return holder.firstChild.namespaceURI;
})();
// Series colours in order, after the OpenRouter palette; they repeat past ten.
const CHART_COLORS = ["#6366f1", "#f97316", "#10b981", "#ec4899", "#0ea5e9",
  "#eab308", "#8b5cf6", "#14b8a6", "#ef4444", "#64748b"];

function svg(tag, attrs, ...children) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (key === "text") node.textContent = value;
    else node.setAttribute(key, value);
  }
  for (const child of children) if (child) node.append(child);
  return node;
}

function seriesColor(index) {
  return CHART_COLORS[index % CHART_COLORS.length];
}

// 1234 as "1.2K", 5600000 as "5.6M".
function compactNumber(value) {
  for (const [suffix, size] of [["B", 1e9], ["M", 1e6], ["K", 1e3]]) {
    if (Math.abs(value) >= size) {
      return `${(value / size).toFixed(value >= size * 10 ? 0 : 1)}${suffix}`;
    }
  }
  return String(Math.round(value));
}

// A round top for the axis, at or above `max`: 1, 2 or 5 times a power of ten.
function niceTop(max) {
  if (max <= 0) return 1;
  const power = 10 ** Math.floor(Math.log10(max));
  return [1, 2, 5, 10].map((step) => step * power).find((top) => top >= max);
}

// `labels` name the bars; each of `series` is `{ name, values }`, one value
// per label. `options.format` writes a value, `options.label` a bar's label
// under the axis, and `options.height` sets the drawing's height.
function barChart(labels, series, options = {}) {
  const format = options.format || compactNumber;
  const labelText = options.label || ((label) => label);
  const [width, height] = [760, options.height || 220];
  const [left, bottom, top] = [48, 22, 8];
  const plotHeight = height - bottom - top;
  const totals = labels.map((_, at) =>
    series.reduce((sum, one) => sum + (one.values[at] || 0), 0));
  const axisTop = niceTop(Math.max(0, ...totals));
  const slot = (width - left) / Math.max(labels.length, 1);
  const barWidth = Math.max(Math.min(slot * 0.7, 28), 2);
  const y = (value) => top + plotHeight - (value / axisTop) * plotHeight;
  const drawing = svg("svg", {
    viewBox: `0 0 ${width} ${height}`, class: "bar-chart", role: "img",
    "aria-label": options.title || "Bar chart",
  });
  for (const tick of [0, axisTop / 2, axisTop]) {
    drawing.append(
      svg("line", { x1: left, x2: width, y1: y(tick), y2: y(tick), class: "grid" }),
      svg("text", { x: left - 6, y: y(tick) + 4, class: "tick", "text-anchor": "end",
        text: format(tick) }));
  }
  const every = Math.ceil(labels.length / 10);
  labels.forEach((label, at) => {
    const x = left + slot * at + (slot - barWidth) / 2;
    let base = 0;
    const bar = svg("g", { class: "bar" });
    series.forEach((one, index) => {
      const value = one.values[at] || 0;
      if (!value) return;
      bar.append(svg("rect", {
        x, width: barWidth, y: y(base + value), height: y(base) - y(base + value),
        fill: one.color || seriesColor(index), rx: 1.5,
      }, svg("title", { text: `${one.name} · ${labelText(label)}: ${format(value)}` })));
      base += value;
    });
    bar.append(svg("title", { text: `${labelText(label)}: ${format(totals[at])}` }));
    drawing.append(bar);
    if (at % every === 0) {
      drawing.append(svg("text", { x: x + barWidth / 2, y: height - 6, class: "tick",
        "text-anchor": "middle", text: labelText(label) }));
    }
  });
  const legend = el("div", { class: "legend" }, ...series.map((one, index) =>
    el("span", { class: "legend-key" },
      el("span", { class: "swatch", style: `background:${one.color || seriesColor(index)}` }),
      el("span", { text: one.name }))));
  return el("figure", { class: "chart" }, drawing, series.length ? legend : null);
}
