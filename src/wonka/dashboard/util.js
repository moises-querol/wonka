"use strict";
// Helpers both views share: elements, links, icons, times, and step chips.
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

