"use strict";
// The Pull requests section the page opens on, `#` or `#pulls`: every pull
// request Wonka opened, across repositories. `view`, `q`, `repository` and
// `sort` ride in the fragment's query. A poll asks only for what changed
// since its last answer: on the first page, newest first, it puts the
// changed rows on top and drops those that left the view, such as a merged
// one; elsewhere it reads the page again when anything changed.
const PULL_STATS = [
  ["open", "Open pull requests", "passed"],
  ["opened_today", "Opened today", "running"],
  ["merged_today", "Merged today", "passed"],
];
// How many rows a page holds, the route's default.
const PULLS_LIMIT = 50;
const PULL_VIEWS = ["open", "all", "opened_today", "merged_today"];
const PULL_SORTS = SORTS.filter(([value]) => !value.endsWith("created"));
const pulls = {
  view: "open", q: "", repository: "", sort: "-updated",
  cursors: [null], asOf: null, data: null, shown: "",
};

function readPulls(path, params) {
  if (path !== "" && path !== "pulls") return false;
  const view = params.get("view");
  Object.assign(pulls, {
    view: PULL_VIEWS.includes(view) ? view : "open",
    q: params.get("q") || "",
    repository: params.get("repository") || "",
    sort: params.get("sort") || "-updated",
    cursors: [null], asOf: null, data: null, shown: "",
  });
  return true;
}

function pullsFragment() {
  const params = new URLSearchParams();
  if (pulls.view !== "open") params.set("view", pulls.view);
  if (pulls.q) params.set("q", pulls.q);
  if (pulls.repository) params.set("repository", pulls.repository);
  if (pulls.sort !== "-updated") params.set("sort", pulls.sort);
  const query = params.toString();
  return `#pulls${query ? "?" + query : ""}`;
}

function pullsRoute(extra) {
  const params = new URLSearchParams({ view: pulls.view, sort: pulls.sort });
  if (pulls.q) params.set("q", pulls.q);
  if (pulls.repository) params.set("repository", pulls.repository);
  for (const [key, value] of Object.entries(extra || {})) {
    if (value !== null && value !== undefined) params.set(key, value);
  }
  return `/api/pull-requests?${params}`;
}

// Change the list's filters in place, keeping one history entry per view.
function setPulls(changes) {
  Object.assign(pulls, changes, { cursors: [null], asOf: null });
  history.replaceState(null, "", pullsFragment());
  refresh();
}

function pullKey(row) {
  return `${row.slug}#${row.number}`;
}

// Put a poll's changed rows on top of the first page and drop the ones that
// left; false when the page must be read again instead.
function mergePulls(delta) {
  const data = pulls.data;
  if (delta.cursor) return false;
  const changed = new Set([...delta.pull_requests, ...delta.left].map(pullKey));
  const kept = data.pull_requests.filter((row) => !changed.has(pullKey(row)));
  const rows = [...delta.pull_requests, ...kept];
  // More rows than a page holds would make its cursor skip some.
  if (rows.length > PULLS_LIMIT) return false;
  pulls.data = { ...data, pull_requests: rows, counts: delta.counts, as_of: delta.as_of };
  return true;
}

async function refreshPulls() {
  if (pulls.data && pulls.asOf) {
    const firstPage = pulls.cursors.length === 1 && pulls.sort === "-updated";
    const delta = (await getJson(pullsRoute({ since: pulls.asOf,
      limit: firstPage ? null : 1 }))).data;
    const quiet = !delta.pull_requests.length && !delta.left.length &&
      JSON.stringify(delta.counts) === JSON.stringify(pulls.data.counts);
    if (!delta.error && quiet) return;
    if (!delta.error && firstPage && mergePulls(delta)) {
      pulls.asOf = delta.as_of;
      return;
    }
  }
  const cursor = pulls.cursors[pulls.cursors.length - 1];
  pulls.data = (await getJson(pullsRoute({ cursor }))).data;
  pulls.asOf = pulls.data.as_of;
}

function pullRow(row) {
  const state = rowState({ status: row.status, pull_request_url: row.url });
  const here = issueFragment(row.slug, row.issue);
  return el("div", { class: `row pull ${state}` },
    el("div", { class: "issue" },
      el("div", { class: "title" }, icon(state),
        link(row.url, { text: row.title || `Pull request ${row.number}`,
          title: row.title || "" }),
        el("span", { class: "number", text: `#${row.number}` })),
      el("div", { class: "meta", text: row.slug }),
      conditionBadges(row.condition)),
    el("div", {}, el("a", { href: here, text: `Issue #${row.issue}`,
      title: "Open the issue's page" }), " ",
    link(row.issue_url, { class: "out", text: "↗", title: "Open the issue on GitHub" })),
    el("div", {}, el("span", { class: `badge ${state}`, text: row.status || row.state })),
    el("div", { class: "updated", title: row.opened_at || "", text: ago(row.opened_at) }),
    el("div", { class: "updated", title: row.updated_at, text: ago(row.updated_at) }));
}

// The search box, kept across polls so typing in it is never cut off.
const pullSearch = el("input", { type: "search", placeholder: "Filter by title",
  autocomplete: "off", "aria-label": "Filter pull requests by title" });
let pullTimer = null;
pullSearch.addEventListener("input", () => {
  clearTimeout(pullTimer);
  pullTimer = setTimeout(() => setPulls({ q: pullSearch.value.trim() }), 300);
});

function pullsToolbar() {
  if (document.activeElement !== pullSearch) pullSearch.value = pulls.q;
  const repositories = (page.sidebar ? page.sidebar.entries : []).map((entry) =>
    [entry.id, entry.label]);
  if (pulls.repository && !repositories.some(([id]) => id === pulls.repository)) {
    repositories.push([pulls.repository, pulls.repository]);
  }
  return el("div", { class: "toolbar" },
    el("label", { class: "search filter" }, pullSearch),
    choice([["", "All repositories"], ...repositories], pulls.repository, "Repository",
      (repository) => setPulls({ repository })),
    choice(PULL_SORTS, pulls.sort, "Sort", (sort) => setPulls({ sort })));
}

function pullsPager(data) {
  const at = pulls.cursors.length - 1;
  const turn = (change) => () => {
    change();
    pulls.asOf = null;
    refresh();
  };
  const newer = el("button", { class: "page-button", text: "← Previous",
    onclick: turn(() => pulls.cursors.pop()) });
  newer.disabled = at === 0;
  const older = el("button", { class: "page-button", text: "Next →",
    onclick: turn(() => pulls.cursors.push(data.cursor)) });
  older.disabled = !data.cursor;
  return el("div", { class: "pager" }, newer,
    el("span", { class: "muted", text: `Page ${at + 1}` }), older);
}

function renderPulls(body) {
  const data = pulls.data;
  if (!data) return;
  const shown = JSON.stringify([data.pull_requests, data.counts, data.cursor,
    pulls.view, pulls.repository, pulls.sort, page.sidebar && page.sidebar.entries]);
  if (shown === pulls.shown && body.contains(pullSearch)) return;
  pulls.shown = shown;
  const stats = el("div", { class: "stats" }, ...PULL_STATS.map(([key, label, state]) =>
    el("button", {
      class: `stat ${data.counts[key] ? state : ""}${pulls.view === key ? " on" : ""}`,
      title: key === "open" ? "Show the open pull requests" : `Show the ones ${label.toLowerCase()}`,
      onclick: () => setPulls({ view: key }),
    }, el("span", { class: "label", text: label }),
    el("span", { class: "value", text: String(data.counts[key]) }))));
  const rows = data.pull_requests;
  const filtered = pulls.q || pulls.repository;
  const empty = filtered ? "No pull request matches this filter." :
    pulls.view === "open" ? "Wonka has no open pull request. Choose All to show " +
      "merged and closed ones." :
    pulls.view === "all" ? "Wonka has opened no pull request yet." :
    "None today yet.";
  const table = el("div", { class: "table" },
    el("div", { class: "row pull head" },
      el("div", { text: "Pull request" }), el("div", { text: "Issue" }),
      el("div", { text: "Status" }), el("div", { class: "updated", text: "Opened" }),
      el("div", { class: "updated", text: "Last update" })),
    ...(rows.length ? rows.map(pullRow) : [el("div", { class: "empty", text: empty })]));
  body.replaceChildren(...[stats, pullsToolbar(), table,
    data.cursor || pulls.cursors.length > 1 ? pullsPager(data) : null].filter(Boolean));
}

addSection({
  id: "pulls", label: "Pull requests", icon: "pulls", order: 10,
  href: "#pulls",
  count: () => sectionCounts().pull_requests,
  route: readPulls,
  tabs: () => [{ label: "Pull requests", icon: "pulls", href: "#pulls", on: true }],
  actions: () => [scopeToggle(pulls.view === "all" ? true :
    pulls.view === "open" ? false : null,
  (all) => setPulls({ view: all ? "all" : "open" })), "inbox"],
  description: () => "Every pull request Wonka opened, across repositories, kept " +
    "up to date as they open, merge and close.",
  refresh: refreshPulls,
  render: renderPulls,
  error: () => pulls.data && pulls.data.error,
});
