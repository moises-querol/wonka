"use strict";
// Helpers every section shares: elements, links, icons, times, step chips,
// and reading the JSON API.
const STATE_WORDS = {
  passed: "passed", failed: "failed", running: "running", not_reached: "not reached",
};

function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value);
  }
  for (const child of children) if (child) node.append(child);
  return node;
}

function link(url, attrs, ...children) {
  if (!/^https?:\/\//.test(url || "")) return el("span", attrs, ...children);
  return el("a", { ...attrs, href: url, target: "_blank", rel: "noopener" },
    ...children);
}

// The shell's line icons, as the inside of a 24-unit SVG.
const ICONS = {
  pulls: '<circle cx="6" cy="6" r="2.5"/><circle cx="6" cy="18" r="2.5"/>' +
    '<circle cx="18" cy="18" r="2.5"/><path d="M6 8.5v7M18 15.5V9a3 3 0 0 0-3-3h-4"/>' +
    '<path d="m13 3.5-2.5 2.5L13 8.5"/>',
  issues: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="1.5" fill="currentColor"/>',
  inbox: '<path d="M22 12h-6l-2 3h-4l-2-3H2"/><path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16' +
    'a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/>',
  overview: '<rect x="3" y="3" width="7" height="9" rx="1"/><rect x="14" y="3" width="7" ' +
    'height="5" rx="1"/><rect x="14" y="12" width="7" height="9" rx="1"/>' +
    '<rect x="3" y="16" width="7" height="5" rx="1"/>',
  operations: '<path d="M3 12h4l3-8 4 16 3-8h4"/>',
  usage: '<path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/>',
  health: '<path d="M20.8 4.6a5.5 5.5 0 0 0-7.8 0L12 5.7l-1-1.1a5.5 5.5 0 0 0-7.8 7.8' +
    'L12 21.2l8.8-8.8a5.5 5.5 0 0 0 0-7.8z"/>',
  settings: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1' +
    'a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-2.9 1.2V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-2.9' +
    '-1.2l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1A1.7 1.7 0 0 0 4.6 15H4.5a2 2 0 1 1 0-4h.1a1.7 1.7 0 ' +
    '0 0 1.2-2.9l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1A1.7 1.7 0 0 0 11 4.5V4.5a2 2 0 1 1 4 0v.1' +
    'a1.7 1.7 0 0 0 2.9 1.2l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0 1.2 2.9h.1a2 2 0 1 ' +
    '1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
  collapse: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
  moon: '<path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/>',
  issue: '<circle cx="12" cy="12" r="9"/><path d="M12 8v5M12 16h.01"/>',
};

function svgIcon(name, size = 16) {
  const node = el("span", { class: "glyph", "aria-hidden": "true" });
  node.innerHTML = `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" ` +
    'stroke="currentColor" stroke-width="2" stroke-linecap="round" ' +
    `stroke-linejoin="round">${ICONS[name] || ""}</svg>`;
  return node;
}

// Read a route of the JSON API; a 404 is an answer, any other failure throws.
async function getJson(route) {
  const response = await fetch(route);
  if (!response.ok && response.status !== 404) {
    const answer = await response.json().catch(() => ({}));
    const detail = typeof answer.detail === "string" ? `: ${answer.detail}` : "";
    throw new Error(`${route} answered ${response.status}${detail}`);
  }
  return { status: response.status, data: await response.json() };
}

// A drop-down of `[value, label]` choices that calls `change` with the value.
function choice(choices, current, label, change) {
  const node = el("select", { class: "sort", "aria-label": label },
    ...choices.map(([value, text]) => {
      const option = el("option", { value, text });
      option.selected = value === current;
      return option;
    }));
  node.addEventListener("change", () => change(node.value));
  return node;
}

// A state icon: a check, a cross, a pulsing dot, or a hollow circle.
function icon(state) {
  const paths = {
    passed: '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
    failed: '<path d="M6 6l12 12M18 6 6 18"/>',
    running: '<circle cx="12" cy="12" r="5" fill="currentColor"/>',
    idle: '<circle cx="12" cy="12" r="6"/>',
  };
  const node = el("span", { class: `icon ${state}` });
  node.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" ' +
    'stroke="currentColor" stroke-width="2.6" stroke-linecap="round" ' +
    `stroke-linejoin="round">${paths[state] || paths.idle}</svg>`;
  node.style.display = "inline-flex";
  return node;
}

function clock() {
  const node = el("span", { class: "icon idle" });
  node.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" ' +
    'stroke="currentColor" stroke-width="2" stroke-linecap="round">' +
    '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>';
  node.style.display = "inline-flex";
  return node;
}

function ago(time) {
  if (!time) return "";
  const seconds = (Date.now() - Date.parse(time)) / 1000;
  if (Number.isNaN(seconds)) return "";
  for (const [unit, size] of [["day", 86400], ["hour", 3600], ["minute", 60]]) {
    if (seconds >= size) {
      const count = Math.floor(seconds / size);
      return `${count} ${unit}${count > 1 ? "s" : ""} ago`;
    }
  }
  return "just now";
}

function plural(count, word) {
  return `${count} ${word}${count === 1 ? "" : "s"}`;
}

// How an issue's row is marked: running, failed, passed, or idle.
function rowState(card) {
  if (card.error) return "failed";
  if (card.active) return "running";
  if (card.status === "failed" || card.status === "closed") return "failed";
  if (card.status === "merged" || card.pull_request_url) return "passed";
  return "idle";
}

// A pull request's checks, review, and mergeability, as serve and clean last
// learned them, each with how long ago it changed. Values are enum words.
const CONDITION_PARTS = [
  ["checks", { passing: "passed", failing: "failed", pending: "running" }],
  ["review", { approved: "passed", changes_requested: "failed", none: "idle" }],
  ["mergeable", { clean: "passed", conflict: "failed", unknown: "idle" }],
];
const CONDITION_WORDS = {
  checks: { passing: "checks passing", failing: "checks failing", pending: "checks pending" },
  review: { approved: "approved", changes_requested: "changes requested", none: "no review" },
  mergeable: { clean: "no conflict", conflict: "conflict", unknown: "mergeability unknown" },
};

// "3 hours ago" as "3h", for a badge.
function shortAgo(time) {
  const words = ago(time);
  const match = /^(\d+) (\w)/.exec(words);
  return match ? `${match[1]}${match[2]}` : words;
}

function conditionBadges(condition) {
  if (!condition) return null;
  const node = el("div", { class: "condition" });
  for (const [key, states] of CONDITION_PARTS) {
    const value = condition[key];
    if (!value) continue;
    const since = condition[`${key}_at`];
    const words = CONDITION_WORDS[key][value] || value;
    node.append(el("span", {
      class: `badge ${states[value] || ""}`,
      title: `${words} since ${since}, as last learned from GitHub`,
      text: `${words} · ${shortAgo(since)}`,
    }));
  }
  return node.childNodes.length ? node : null;
}

function chip(label, state, url, title) {
  return link(url, {
    class: `chip ${state}`,
    title: title || `${label}: ${STATE_WORDS[state]}`,
  }, label);
}

function roundChip(round, url) {
  const parts = el("span", { class: "parts" },
    el("span", { class: `part ${round.tests}`, title: `tests ${STATE_WORDS[round.tests]}` }),
    el("span", { class: `part ${round.review}`,
      title: `review ${STATE_WORDS[round.review]}` }));
  const title = `Round ${round.number}: tests ${STATE_WORDS[round.tests]}, ` +
    `review ${STATE_WORDS[round.review]}`;
  const node = chip(`R${round.number}`, round.state, url, title);
  node.append(parts);
  return node;
}

function trace(card) {
  const steps = card.trace;
  const work = card.pull_request_url || card.url;
  const row = el("div", { class: "trace" });
  const arrow = () => el("span", { class: "arrow", text: "›" });
  const planning = steps.planning.detail ? `Planning (${steps.planning.detail})` : null;
  row.append(chip("Planning", steps.planning.state, card.url, planning));
  for (const run of steps.runs) {
    row.append(arrow());
    const box = el("span", { class: "run" });
    const outcome = run.outcome ? `, ${run.outcome}` : "";
    box.append(chip(`Run ${run.number}`, run.state, work,
      `Run ${run.number}${run.trigger ? ` (${run.trigger})` : ""}: ` +
      `${STATE_WORDS[run.state]}${outcome}`));
    for (const round of run.rounds) box.append(roundChip(round, work));
    if (run.refactor.state !== "not_reached") {
      const detail = run.refactor.detail ? `: ${run.refactor.detail}` : "";
      box.append(chip("Refactor", run.refactor.state, work,
        `Refactor ${STATE_WORDS[run.refactor.state]}${detail}`));
    }
    row.append(box);
  }
  row.append(arrow());
  row.append(chip("Pull request", steps.pull_request.state, steps.pull_request.url));
  return row;
}

