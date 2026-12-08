"use strict";
// The operations view: `#operations` shows the token usage and today's budget
// spend, `#operations/health` what slows Wonka down. Usage and Health are its
// navbar tabs; `days`, `by` and `kind` ride in the usage fragment's query.
// The health answer also marks the sidebar's Operations entry red when a part
// fails, whatever view is shown.
const OPERATIONS_PATHS = { operations: "usage", "operations/health": "health" };
const USAGE_RANGES = [7, 30, 90];
const USAGE_KINDS = [
  ["all", "All tokens"],
  ["input", "Input"],
  ["cache_read", "Cache reads"],
  ["cache_creation", "Cache writes"],
  ["output", "Output"],
];
// How often the usage is read again while it is shown; the health is read on
// every poll, and the server keeps its local checks for a minute.
const USAGE_EVERY_MS = 60000;
const operations = {
  tab: "usage", days: 30, by: "model", kind: "all",
  usage: null, budget: null, health: null, usageRoute: "", usageAt: 0,
};

// Whether a fragment's path is the operations view; reads its tab and query.
function readOperations(path, params) {
  const tab = OPERATIONS_PATHS[path];
  if (!tab) return false;
  operations.tab = tab;
  const days = Number(params.get("days"));
  operations.days = USAGE_RANGES.includes(days) ? days : 30;
  operations.by = params.get("by") === "repository" ? "repository" : "model";
  const kind = params.get("kind");
  operations.kind = USAGE_KINDS.some(([value]) => value === kind) ? kind : "all";
  return true;
}

function usageFragment(changes) {
  const wanted = { days: operations.days, by: operations.by, kind: operations.kind,
    ...changes };
  const params = new URLSearchParams();
  if (wanted.days !== 30) params.set("days", wanted.days);
  if (wanted.by !== "model") params.set("by", wanted.by);
  if (wanted.kind !== "all") params.set("kind", wanted.kind);
  const query = params.toString();
  return `#operations${query ? "?" + query : ""}`;
}

// Read the health without holding up the rest of the poll: the first read
// after a minute runs the local checks, which take a moment.
let healthReading = false;
async function refreshHealth() {
  if (healthReading) return;
  healthReading = true;
  try {
    operations.health = (await getJson("/api/health")).data;
  } catch (error) {
    operations.health = null;
  } finally {
    healthReading = false;
  }
  renderOperationsEntry();
  if (page.view === "operations" && operations.tab === "health") {
    renderOperations(document.getElementById("body"));
  }
}

async function refreshOperations() {
  if (operations.tab === "health") return;
  const route = `/api/usage?days=${operations.days}&by=${operations.by}` +
    `&kind=${operations.kind}`;
  if (route === operations.usageRoute && Date.now() - operations.usageAt < USAGE_EVERY_MS) {
    return;
  }
  const [usage, budget] = await Promise.all([getJson(route), getJson("/api/usage/budget")]);
  operations.usage = usage.data;
  operations.budget = budget.data;
  operations.usageRoute = route;
  operations.usageAt = Date.now();
}

function renderOperationsEntry() {
  const entry = document.getElementById("nav-operations");
  entry.classList.toggle("selected", page.view === "operations");
  const failing = operations.health && !operations.health.ok;
  entry.classList.toggle("failing", Boolean(failing));
  entry.title = failing ? "Operations: a health check fails" : "Operations";
}

// The navbar's tabs: Issues, or the operations view's Usage and Health.
function renderNavbar() {
  const inOperations = page.view === "operations";
  document.getElementById("nav-issues").hidden = inOperations;
  document.getElementById("scope").hidden = inOperations;
  for (const [id, tab] of [["nav-usage", "usage"], ["nav-health", "health"]]) {
    const node = document.getElementById(id);
    node.hidden = !inOperations;
    node.classList.toggle("on", inOperations && operations.tab === tab);
  }
  const failing = operations.health && !operations.health.ok;
  document.getElementById("nav-health").classList.toggle("failing", Boolean(failing));
}

function segmented(choices, current, fragment) {
  return el("div", { class: "segmented" }, ...choices.map(([value, label]) =>
    el("button", { class: value === current ? "on" : "", text: label,
      onclick: () => { location.hash = fragment(value); } })));
}

function usageControls() {
  const kind = el("select", { class: "sort", "aria-label": "Token kind",
    onchange: (event) => { location.hash = usageFragment({ kind: event.target.value }); } },
    ...USAGE_KINDS.map(([value, label]) => {
      const option = el("option", { value, text: label });
      option.selected = value === operations.kind;
      return option;
    }));
  return el("div", { class: "toolbar" },
    segmented(USAGE_RANGES.map((days) => [days, `${days} days`]), operations.days,
      (days) => usageFragment({ days })),
    segmented([["model", "By model"], ["repository", "By repository"]], operations.by,
      (by) => usageFragment({ by })),
    kind);
}

function dayLabel(day) {
  return day.slice(5);
}

function usageStats(usage) {
  return el("div", { class: "stats" },
    el("div", { class: "stat" }, el("span", { class: "label", text: "Total tokens" }),
      el("span", { class: "value", title: usage.total.toLocaleString(),
        text: compactNumber(usage.total) })),
    ...USAGE_KINDS.slice(1).map(([key, label]) => el("div", { class: "stat" },
      el("span", { class: "label", text: label }),
      el("span", { class: "value", title: usage.kinds[key].toLocaleString(),
        text: compactNumber(usage.kinds[key]) }))));
}

function usageTable(usage) {
  const head = el("div", { class: "usage-row head" },
    ...[usage.by === "model" ? "Model" : "Repository", "Total", "Share", "Min / day",
      "Max / day", "Average / day"].map((text) => el("span", { text })));
  const rows = usage.series.map((one, index) => el("div", { class: "usage-row" },
    el("span", { class: "name" },
      el("span", { class: "swatch", style: `background:${seriesColor(index)}` }),
      el("span", { text: one.name, title: one.name })),
    el("span", { text: one.total.toLocaleString() }),
    el("span", { class: "share" },
      el("span", { class: "meter" }, el("span", { style: `width:${one.share * 100}%` })),
      el("span", { text: `${(one.share * 100).toFixed(1)}%` })),
    el("span", { text: one.min.toLocaleString() }),
    el("span", { text: one.max.toLocaleString() }),
    el("span", { text: one.average.toLocaleString() })));
  return el("div", { class: "table usage-table" }, head, ...(rows.length ? rows :
    [el("div", { class: "empty", text: "No run spent tokens in this range." })]));
}

function budgetBlock(budget) {
  const title = el("div", { class: "panel-head" },
    el("h2", { text: `Today's spend (${budget.day}, UTC)` }),
    el("span", { class: "muted", text: budget.limit === null ?
      "No daily budget set" : `Budget ${budget.limit.toLocaleString()} tokens per repository` }));
  const rows = budget.repositories.map((spend) => {
    const width = spend.share === null ? 0 : Math.min(spend.share, 1) * 100;
    return el("div", { class: `budget-row${spend.over ? " over" : ""}` },
      el("a", { class: "name", href: `#${encodeURIComponent(spend.slug)}`, text: spend.slug }),
      el("span", { class: "meter" }, el("span", { style: `width:${width}%` })),
      el("span", { class: "amount", text: spend.share === null ?
        spend.tokens.toLocaleString() :
        `${spend.tokens.toLocaleString()} · ${(spend.share * 100).toFixed(0)}%` }));
  });
  return el("div", { class: "block budget" }, title, ...(rows.length ? rows :
    [el("div", { class: "muted", text: "No repository spent tokens today." })]));
}

function renderUsage(body) {
  const { usage, budget } = operations;
  if (!usage || !budget) return;
  const chart = barChart(usage.days,
    usage.series.map((one) => ({ name: one.name, values: one.tokens })),
    { label: dayLabel, title: `Tokens per day by ${usage.by}` });
  body.append(usageControls(), usageStats(usage),
    el("div", { class: "block chart-block" }, chart),
    el("h2", { class: "section-title", text: "Spend per " + usage.by }),
    usageTable(usage), budgetBlock(budget));
}

function seconds(count) {
  if (count === null || count === undefined) return "";
  for (const [unit, size] of [["day", 86400], ["hour", 3600], ["minute", 60]]) {
    if (count >= size) return plural(Math.floor(count / size), unit);
  }
  return plural(count, "second");
}

function healthBlock(title, part, ...children) {
  const state = part.ok ? "passed" : "failed";
  return el("div", { class: `block health ${state}` },
    el("div", { class: "panel-head" },
      el("h2", {}, icon(state), el("span", { text: title })),
      el("span", { class: `chip ${state}`, text: part.ok ? "OK" : "Failing" })),
    part.error ? el("div", { class: "phase", text: part.error }) : null,
    ...children);
}

function deliveriesBlock(part) {
  return healthBlock("Webhook deliveries", part, el("div", { class: "muted",
    text: part.pending ? `${plural(part.pending, "delivery")} pending; the oldest came ` +
      `${seconds(part.oldest_seconds)} ago (late after ${seconds(part.late_after)}).` :
      "No delivery is waiting." }));
}

function outagesBlock(part) {
  return healthBlock("Model outages", part, ...(part.outages.length ?
    part.outages.map((outage) => el("div", { class: "health-row" },
      el("span", { class: "name", text: outage.model }),
      el("span", { text: outage.reason.replaceAll("_", " ") }),
      el("span", { class: "muted", title: outage.since, text: `since ${ago(outage.since)}` }),
      el("span", { class: "muted detail", text: outage.detail || "" }))) :
    [el("div", { class: "muted", text: "Every model answers." })]));
}

function heldBlock(part) {
  return healthBlock("Held issues", part, ...(part.issues.length ?
    part.issues.map((issue) => el("div", { class: "health-row" },
      el("a", { class: "name", href: issueFragment(issue.slug, issue.number),
        text: issue.title || `${issue.slug} #${issue.number}` }),
      el("span", { text: issue.step || "" }),
      el("span", { class: "muted", title: issue.since || "",
        text: issue.seconds === null ? "" : `for ${seconds(issue.seconds)}` }),
      el("span", { class: issue.held ? "muted" : "phase",
        text: issue.held ? "held" : "no process holds it" }))) :
    [el("div", { class: "muted", text: "No issue is being worked on." })]));
}

function checksBlock(part) {
  const states = { PASS: "passed", FAIL: "failed", WARN: "running" };
  return healthBlock("Local checks", part,
    el("div", { class: "muted", text: part.checked_at ?
      `wonka doctor, without network checks; ran ${ago(part.checked_at)}` :
      "No local checks configured." }),
    ...part.checks.map((check) => el("div", { class: "health-row check" },
      el("span", { class: `chip ${states[check.state] || "not_reached"}`, text: check.state }),
      el("span", { class: "name", text: check.name }),
      el("span", { class: "muted detail", text: check.detail }))));
}

function renderHealth(body) {
  const health = operations.health;
  if (!health) {
    body.append(el("div", { class: "muted", text: "Reading the health…" }));
    return;
  }
  body.append(el("div", { class: "health-grid" },
    deliveriesBlock(health.deliveries), outagesBlock(health.outages),
    heldBlock(health.held), checksBlock(health.checks)));
}

function renderOperations(body) {
  const health = operations.tab === "health";
  body.replaceChildren(
    el("div", { class: "heading" }, el("h1", { text: "Operations" })),
    el("p", { class: "subtitle", text: health ?
      "What slows Wonka down: webhooks piling up, model outages, issues held by a " +
      "dead step, and failing setup checks." :
      "Tokens per day by model or repository, and each repository's spend today." }));
  if (health) renderHealth(body);
  else renderUsage(body);
}
