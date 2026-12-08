"use strict";
// The page reads only the JSON API; every view has a fragment and a route.
// `#` is the overview, `#issues?status=failed` a list across repositories,
// `#acme/widgets` one repository's list, and `#acme/widgets/issues/7` an issue;
// `#operations` and `#operations/health` are the operations view's tabs.
// A list's `status`, `q` and `sort` ride in its fragment's query.
const POLL_MS = 5000;
const STATS = [
  ["issues", "Issues"],
  ["running", "Running"],
  ["failed", "Failed"],
  ["waiting", "Waiting"],
  ["pull_requests", "Open pull requests"],
  ["stale", "Stale"],
];
const SORTS = [
  ["-updated", "Recently updated"],
  ["updated", "Least recently updated"],
  ["-created", "Newest"],
  ["created", "Oldest"],
  ["title", "Title"],
  ["repository", "Repository"],
  ["-number", "Number"],
];
// The pull request filters a list offers, each a `part=value` query pair.
const PULL_REQUEST_FILTERS = [
  ["", "Any pull request"],
  ["checks=failing", "Checks failing"],
  ["checks=pending", "Checks pending"],
  ["checks=passing", "Checks passing"],
  ["review=changes_requested", "Changes requested"],
  ["review=approved", "Approved"],
  ["mergeable=conflict", "Conflict"],
  ["mergeable=clean", "No conflict"],
];
const ISSUE_FRAGMENT = /^(.+)\/issues\/(\d+)$/;
// `?stale_after=<seconds>` on the page's own address sets the stale rule.
const STALE_AFTER = new URLSearchParams(location.search).get("stale_after");
const page = {
  all: false,
  tab: "all",
  query: "",
  view: "overview",
  selected: "",
  issue: null,
  sidebar: null,
  data: null,
  // The list's filters, its cursors (the first page's is null), and the
  // `as_of` of its last full answer, which a poll asks for changes since.
  list: { status: "", q: "", sort: "-updated", pr: "", cursors: [null], asOf: null },
};

function readFragment() {
  const raw = location.hash.slice(1);
  const at = raw.indexOf("?");
  const path = decodeURIComponent(at < 0 ? raw : raw.slice(0, at));
  const params = new URLSearchParams(at < 0 ? "" : raw.slice(at + 1));
  const match = ISSUE_FRAGMENT.exec(path);
  page.issue = match ? Number(match[2]) : null;
  page.view = match ? "issue" : path === "" ? "overview" : "list";
  if (readOperations(path, params)) {
    page.view = "operations";
    page.selected = "";
    return;
  }
  page.selected = match ? match[1] : path === "issues" ? "" : path;
  if (path === "issues") page.selected = params.get("repository") || "";
  page.list = {
    status: params.get("status") || "",
    q: params.get("q") || "",
    sort: params.get("sort") || "-updated",
    pr: prFilter(params),
    cursors: [null],
    asOf: null,
  };
}

// The pull request filter a fragment's query names, if it names a known one.
function prFilter(params) {
  const found = PULL_REQUEST_FILTERS.find(([value]) => {
    const [key, wanted] = value.split("=");
    return value && params.get(key) === wanted;
  });
  return found ? found[0] : "";
}

// The fragment of a list: one repository's, or every repository's.
function listFragment(repository, status, q, sort, pr) {
  const params = new URLSearchParams();
  if (status) params.set("status", status);
  if (q) params.set("q", q);
  if (sort && sort !== "-updated") params.set("sort", sort);
  if (pr) params.set(...pr.split("="));
  const query = params.toString();
  const path = repository ? encodeURIComponent(repository) : "issues";
  return `#${path}${query ? "?" + query : ""}`;
}

function issueFragment(slug, number) {
  return `#${encodeURIComponent(slug)}/issues/${number}`;
}

function withStale(route) {
  if (!STALE_AFTER) return route;
  const separator = route.includes("?") ? "&" : "?";
  return `${route}${separator}stale_after=${encodeURIComponent(STALE_AFTER)}`;
}

async function getJson(route) {
  const response = await fetch(route);
  if (!response.ok && response.status !== 404) {
    const answer = await response.json().catch(() => ({}));
    const detail = typeof answer.detail === "string" ? `: ${answer.detail}` : "";
    throw new Error(`${route} answered ${response.status}${detail}`);
  }
  return { status: response.status, data: await response.json() };
}

// The status a list asks for: its own, or open or all issues by the scope.
function listStatus() {
  return page.list.status || (page.all ? "all" : "open");
}

function listRoute(extra) {
  const params = new URLSearchParams({ status: listStatus(), sort: page.list.sort });
  if (page.list.q) params.set("q", page.list.q);
  if (page.list.pr) params.set(...page.list.pr.split("="));
  if (STALE_AFTER) params.set("stale_after", STALE_AFTER);
  for (const [key, value] of Object.entries(extra || {})) {
    if (value === null || value === undefined) params.delete(key);
    else params.set(key, value);
  }
  const base = page.selected ? `/api/repositories/${page.selected}` : "/api/issues";
  return `${base}?${params}`;
}

// A row opens its issue's page, unless the click was on one of its links.
function rowClick(card) {
  return (event) => {
    if (!event.target.closest("a")) location.hash = issueFragment(card.slug, card.number);
  };
}

function issueRow(card) {
  const state = rowState(card);
  const here = issueFragment(card.slug, card.number);
  const where = page.selected ? null : el("span", { class: "number", text: card.slug });
  if (card.error) {
    return el("div", { class: "row failed open", onclick: rowClick(card) },
      el("div", { class: "issue" },
        el("div", { class: "title" }, icon("failed"),
          el("a", { href: here, text: `Issue #${card.number}` }), where,
          link(card.url, { class: "out", text: "↗", title: "Open on GitHub" })),
        el("div", { class: "meta why", text: card.error })),
      el("div"),
      el("div", {}, el("span", { class: "badge failed", text: "error" })),
      el("div", { class: "updated" }));
  }
  const meta = el("div", { class: "meta" });
  meta.append(card.current_step ? `step: ${card.current_step}` : "no step yet");
  if (card.pull_request_url) {
    meta.append(" · ", link(card.pull_request_url, { text: "pull request" }));
  }
  if (card.step_error) {
    meta.append(" · ", el("span", { class: "why", text: card.step_error }));
  }
  return el("div", { class: `row ${state} open`, onclick: rowClick(card) },
    el("div", { class: "issue" },
      el("div", { class: "title" }, icon(state),
        el("a", { href: here, text: card.title || `Issue ${card.number}`,
          title: card.title || "" }),
        el("span", { class: "number", text: `#${card.number}` }), where,
        link(card.url, { class: "out", text: "↗", title: "Open on GitHub" })),
      meta, conditionBadges(card.pull_request_condition)),
    trace(card),
    el("div", {}, el("span", { class: `badge ${state}`, text: card.status })),
    el("div", { class: "updated", text: ago(card.updated_at) }));
}

function showError(message) {
  const banner = document.getElementById("banner");
  banner.replaceChildren(message ? el("div", { class: "banner", text: message }) : "");
}

function renderSidebar() {
  renderNavbar();
  renderOperationsEntry();
  const list = document.getElementById("sidebar");
  document.getElementById("nav-overview").classList.toggle("selected",
    page.view === "overview" || (page.view === "list" && !page.selected));
  const entries = page.sidebar ? page.sidebar.entries : [];
  const running = entries.filter((entry) => entry.state === "running");
  document.getElementById("tab-all").textContent = `Repositories (${entries.length})`;
  document.getElementById("tab-running").textContent = `Running (${running.length})`;
  const query = page.query.toLowerCase();
  const shown = (page.tab === "running" ? running : entries)
    .filter((entry) => entry.label.toLowerCase().includes(query));
  if (!shown.length) {
    list.replaceChildren(el("div", { class: "empty", text: !entries.length ?
      "No repository has issues in the store yet." :
      page.tab === "running" && !query ? "Nothing is running now." :
      "No repository matches." }));
    return;
  }
  list.replaceChildren(...shown.map((entry) => el("a", {
    class: `entry ${entry.state}${entry.id === page.selected ? " selected" : ""}`,
    href: `#${encodeURIComponent(entry.id)}`,
    title: `${entry.label}: ${entry.state}`,
  },
    el("div", { class: "line" }, icon(entry.state),
      el("span", { class: "name", text: entry.label }),
      el("span", { class: "count", text: `# ${entry.issues}` })),
    el("div", { class: "when" }, clock(),
      el("span", { text: entry.updated_at ? `Updated ${ago(entry.updated_at)}` : "" })))));
}

// Change the list's filters in place, keeping one history entry per view.
function setList(changes) {
  Object.assign(page.list, changes, { cursors: [null], asOf: null });
  history.replaceState(null, "",
    listFragment(page.selected, page.list.status, page.list.q, page.list.sort,
      page.list.pr));
  refresh();
}

function statKey(key) {
  return key === "issues" ? "" : key;
}

function listToolbar() {
  const search = el("input", { type: "search", placeholder: "Filter by title",
    value: page.list.q, autocomplete: "off", "aria-label": "Filter by title" });
  let timer = null;
  search.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(() => setList({ q: search.value.trim() }), 300);
  });
  const sort = el("select", { class: "sort", "aria-label": "Sort" },
    ...SORTS.map(([value, label]) => {
      const option = el("option", { value, text: label });
      option.selected = value === page.list.sort;
      return option;
    }));
  sort.addEventListener("change", () => setList({ sort: sort.value }));
  const pr = el("select", { class: "sort", "aria-label": "Pull request" },
    ...PULL_REQUEST_FILTERS.map(([value, label]) => {
      const option = el("option", { value, text: label });
      option.selected = value === page.list.pr;
      return option;
    }));
  pr.addEventListener("change", () => setList({ pr: pr.value }));
  return el("div", { class: "toolbar" },
    el("label", { class: "search filter" }, search), pr, sort);
}

function pager(data) {
  const at = page.list.cursors.length - 1;
  const turn = (change) => () => {
    change();
    page.list.asOf = null;
    refresh();
  };
  const newer = el("button", { class: "page-button", text: "← Previous",
    onclick: turn(() => page.list.cursors.pop()) });
  newer.disabled = at === 0;
  const older = el("button", { class: "page-button", text: "Next →",
    onclick: turn(() => page.list.cursors.push(data.cursor)) });
  older.disabled = !data.cursor;
  return el("div", { class: "pager" }, newer,
    el("span", { class: "muted", text: `Page ${at + 1}` }), older);
}

function renderList() {
  const body = document.getElementById("body");
  const data = page.data;
  if (!data) {
    body.replaceChildren(el("div", { class: "empty",
      text: `No issues of ${page.selected} are in the store.` }));
    return;
  }
  const entry = (page.sidebar ? page.sidebar.entries : [])
    .find((item) => item.id === page.selected);
  const title = page.selected ? page.selected.replace("/", " / ") : "All repositories";
  const heading = el("div", { class: "heading" }, el("h1", { text: title }));
  if (entry) {
    heading.append(el("span", { class: "status-badge", title: `Repository ${entry.state}` },
      el("span", { class: "label", text: "wonka" }),
      el("span", { class: entry.state, text: entry.state })));
  }
  const cards = data.issues || [];
  const withUrl = cards.find((card) => /^https?:\/\//.test(card.url));
  const home = page.selected && withUrl ? withUrl.url.replace(/\/issues\/\d+$/, "") : null;
  const subtitle = el("p", { class: "subtitle" },
    page.selected ? null : el("a", { href: "#", text: "← Overview" }),
    page.selected ? "" : " · ",
    plural(data.counts.issues, "issue"),
    entry && entry.updated_at ? ` · updated ${ago(entry.updated_at)}` : "",
    home ? " · " : "", home ? link(home, { text: "open on GitHub ↗" }) : null);
  const current = page.list.status;
  const known = STATS.some(([key]) => statKey(key) === current);
  const stats = el("div", { class: "stats" }, ...STATS.map(([key, label]) =>
    el("button", {
      class: `stat${statKey(key) === current ? " on" : ""}`,
      onclick: () => setList({ status: statKey(key) }),
    },
      el("span", { class: "label", text: key === "issues" && !page.all ? "Open issues" : label }),
      el("span", { class: "value",
        text: String(key === "issues" && !page.all ? data.counts.open : data.counts[key]) }))));
  const filter = known ? null : el("p", { class: "notice" },
    `Showing status ${current}. `, el("a", { href: "#", text: "Clear the filter",
      onclick: (event) => { event.preventDefault(); setList({ status: "" }); } }));
  const rows = el("div", { class: "table" },
    el("div", { class: "row head" },
      el("div", { text: "Issue" }), el("div", { text: "Steps" }),
      el("div", { text: "Status" }), el("div", { class: "updated", text: "Last update" })),
    ...(cards.length ? cards.map(issueRow) : [el("div", { class: "empty",
      text: page.list.q || page.list.pr || current ? "No issue matches this filter." :
        page.all ? "No issues." :
        "No open issues. Choose All to show merged and closed ones." })]));
  body.replaceChildren(...[heading, subtitle, stats, filter, listToolbar(), rows,
    data.cursor || page.list.cursors.length > 1 ? pager(data) : null].filter(Boolean));
}

// A list's poll asks only for issues saved, or whose pull request was learned
// of, since its last answer, in any status, and reads its page again only
// when one was or a count moved, as one does when an issue goes stale.
async function refreshList() {
  if (page.data && page.list.asOf) {
    const changed = (await getJson(listRoute({
      status: "all", sort: null, q: null, checks: null, review: null, mergeable: null,
      limit: 1, since: page.list.asOf,
    }))).data;
    const moved = JSON.stringify(changed.counts) !== JSON.stringify(page.data.counts);
    if (!changed.error && !changed.issues.length && !moved) return;
  }
  const cursor = page.list.cursors[page.list.cursors.length - 1];
  const answer = await getJson(listRoute({ cursor }));
  page.data = answer.status === 404 ? null : answer.data;
  page.list.asOf = page.data ? page.data.as_of : null;
}

let refreshing = false;
let again = false;
async function refresh() {
  if (refreshing) {
    again = true;
    return;
  }
  refreshing = true;
  again = false;
  const live = document.getElementById("live");
  const body = document.getElementById("body");
  try {
    page.sidebar = (await getJson(`/api/sidebar${page.all ? "?all=1" : ""}`)).data;
    refreshHealth();
    await refreshInbox();
    const view = page.view;
    const shown = location.hash;
    if (view === "issue") {
      const answer = await getJson(`/api/issues/${page.selected}/${page.issue}`);
      // The fragment may have changed while the request was out.
      if (location.hash !== shown) return;
      page.data = answer.status === 404 ? null : answer.data;
      renderSidebar();
      renderIssue(body, page.selected, page.issue, page.data);
    } else if (view === "overview") {
      const data = (await getJson(withStale("/api/overview"))).data;
      if (location.hash !== shown) return;
      page.data = data;
      renderSidebar();
      renderOverview(body, data);
    } else if (view === "operations") {
      await refreshOperations();
      if (location.hash !== shown) return;
      const { usage, budget } = operations;
      page.data = { error: (usage && usage.error) || (budget && budget.error) };
      renderSidebar();
      renderOperations(body);
    } else {
      await refreshList();
      if (location.hash !== shown) return;
      renderSidebar();
      renderList();
    }
    showError(page.sidebar.error || (page.data && page.data.error));
    live.className = "live";
    document.getElementById("refreshed").textContent =
      `Live · updated ${new Date().toLocaleTimeString()}`;
  } catch (error) {
    live.className = "live down";
    document.getElementById("refreshed").textContent = "Not answering";
    showError(`The dashboard is not answering: ${error.message}`);
  } finally {
    refreshing = false;
    if (again) refresh();
  }
}

document.getElementById("search").addEventListener("input", (event) => {
  page.query = event.target.value;
  renderSidebar();
});
document.addEventListener("keydown", (event) => {
  const typing = ["INPUT", "SELECT"].includes(document.activeElement.tagName);
  if (event.key === "/" && !typing) {
    event.preventDefault();
    document.getElementById("search").focus();
  }
});
for (const tab of document.querySelectorAll("#sidebar-tabs .tab")) {
  tab.addEventListener("click", () => {
    page.tab = tab.dataset.tab;
    for (const other of document.querySelectorAll("#sidebar-tabs .tab")) {
      other.classList.toggle("on", other === tab);
    }
    renderSidebar();
  });
}
for (const button of document.querySelectorAll("#scope button")) {
  button.addEventListener("click", () => {
    page.all = button.dataset.all === "1";
    for (const other of document.querySelectorAll("#scope button")) {
      other.classList.toggle("on", other === button);
    }
    page.list.cursors = [null];
    page.list.asOf = null;
    refresh();
  });
}
window.addEventListener("hashchange", () => {
  readFragment();
  page.data = null;
  document.querySelector("main").scrollTop = 0;
  refresh();
});
readFragment();
refresh();
setInterval(refresh, POLL_MS);
