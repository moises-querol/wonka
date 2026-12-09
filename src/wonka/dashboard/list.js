"use strict";
// The Issues section: `#issues?status=failed` lists every repository's issues,
// `#acme/widgets` one repository's, and `#acme/widgets/issues/7` opens an
// issue. A list's `status`, `q` and `sort` ride in its fragment's query. Its
// secondary column lists the repositories, each with its state's colored
// edge.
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
const issues = {
  view: "list",
  selected: "",
  issue: null,
  data: null,
  // The secondary column's tab and filter.
  tab: "all",
  query: "",
  // The list's filters, its cursors (the first page's is null), and the
  // `as_of` of its last full answer, which a poll asks for changes since.
  list: { status: "", q: "", sort: "-updated", pr: "", cursors: [null], asOf: null },
};

// Read an Issues fragment: `issues`, a repository, or an issue of one. Any
// path no other section takes is a repository's.
function readIssues(path, params) {
  const match = ISSUE_FRAGMENT.exec(path);
  issues.issue = match ? Number(match[2]) : null;
  issues.view = match ? "issue" : "list";
  issues.selected = match ? match[1] : path === "issues" ? "" : path;
  if (path === "issues") issues.selected = params.get("repository") || "";
  issues.data = null;
  shownList = "";
  issueView.shown = null;
  issues.list = {
    status: params.get("status") || "",
    q: params.get("q") || "",
    sort: params.get("sort") || "-updated",
    pr: prFilter(params),
    cursors: [null],
    asOf: null,
  };
  return true;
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

// The status a list asks for: its own, or open or all issues by the scope.
function listStatus() {
  return issues.list.status || (page.all ? "all" : "open");
}

function listRoute(extra) {
  const params = new URLSearchParams({ status: listStatus(), sort: issues.list.sort });
  if (issues.list.q) params.set("q", issues.list.q);
  if (issues.list.pr) params.set(...issues.list.pr.split("="));
  if (STALE_AFTER) params.set("stale_after", STALE_AFTER);
  for (const [key, value] of Object.entries(extra || {})) {
    if (value === null || value === undefined) params.delete(key);
    else params.set(key, value);
  }
  const base = issues.selected ? `/api/repositories/${issues.selected}` : "/api/issues";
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
  const where = issues.selected ? null : el("span", { class: "number", text: card.slug });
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

// Change the list's filters in place, keeping one history entry per view.
function setList(changes) {
  Object.assign(issues.list, changes, { cursors: [null], asOf: null });
  history.replaceState(null, "",
    listFragment(issues.selected, issues.list.status, issues.list.q, issues.list.sort,
      issues.list.pr));
  refresh();
}

function statKey(key) {
  return key === "issues" ? "" : key;
}

function listToolbar() {
  const search = el("input", { type: "search", placeholder: "Filter by title",
    value: issues.list.q, autocomplete: "off", "aria-label": "Filter by title" });
  let timer = null;
  search.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(() => setList({ q: search.value.trim() }), 300);
  });
  const sort = choice(SORTS, issues.list.sort, "Sort", (value) => setList({ sort: value }));
  const pr = choice(PULL_REQUEST_FILTERS, issues.list.pr, "Pull request",
    (value) => setList({ pr: value }));
  return el("div", { class: "toolbar" },
    el("label", { class: "search filter" }, search), pr, sort);
}

function pager(data) {
  const at = issues.list.cursors.length - 1;
  const turn = (change) => () => {
    change();
    issues.list.asOf = null;
    refresh();
  };
  const newer = el("button", { class: "page-button", text: "← Previous",
    onclick: turn(() => issues.list.cursors.pop()) });
  newer.disabled = at === 0;
  const older = el("button", { class: "page-button", text: "Next →",
    onclick: turn(() => issues.list.cursors.push(data.cursor)) });
  older.disabled = !data.cursor;
  return el("div", { class: "pager" }, newer,
    el("span", { class: "muted", text: `Page ${at + 1}` }), older);
}

function renderList(body) {
  const data = issues.data;
  if (!data) {
    body.replaceChildren(el("div", { class: "empty",
      text: `No issues of ${issues.selected} are in the store.` }));
    return;
  }
  const entry = (page.sidebar ? page.sidebar.entries : [])
    .find((item) => item.id === issues.selected);
  const title = issues.selected ? issues.selected.replace("/", " / ") : "All repositories";
  const heading = el("div", { class: "heading" }, el("h2", { class: "list-title", text: title }));
  if (entry) {
    heading.append(el("span", { class: "status-badge", title: `Repository ${entry.state}` },
      el("span", { class: "label", text: "wonka" }),
      el("span", { class: entry.state, text: entry.state })));
  }
  const cards = data.issues || [];
  const withUrl = cards.find((card) => /^https?:\/\//.test(card.url));
  const home = issues.selected && withUrl ? withUrl.url.replace(/\/issues\/\d+$/, "") : null;
  const subtitle = el("p", { class: "subtitle" },
    plural(data.counts.issues, "issue"),
    entry && entry.updated_at ? ` · updated ${ago(entry.updated_at)}` : "",
    home ? " · " : "", home ? link(home, { text: "open on GitHub ↗" }) : null);
  const current = issues.list.status;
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
      text: issues.list.q || issues.list.pr || current ? "No issue matches this filter." :
        page.all ? "No issues." :
        "No open issues. Choose All to show merged and closed ones." })]));
  body.replaceChildren(...[heading, subtitle, stats, filter, listToolbar(), rows,
    data.cursor || issues.list.cursors.length > 1 ? pager(data) : null].filter(Boolean));
}

// A list's poll asks only for issues saved, or whose pull request was learned
// of, since its last answer, in any status, and reads its page again only
// when one was or a count moved, as one does when an issue goes stale.
async function refreshList() {
  if (issues.data && issues.list.asOf) {
    const changed = (await getJson(listRoute({
      status: "all", sort: null, q: null, checks: null, review: null, mergeable: null,
      limit: 1, since: issues.list.asOf,
    }))).data;
    const moved = JSON.stringify(changed.counts) !== JSON.stringify(issues.data.counts);
    if (!changed.error && !changed.issues.length && !moved) return;
  }
  const cursor = issues.list.cursors[issues.list.cursors.length - 1];
  const answer = await getJson(listRoute({ cursor }));
  issues.data = answer.status === 404 ? null : answer.data;
  issues.list.asOf = issues.data ? issues.data.as_of : null;
}


// The secondary column: every repository, or the running ones, by name.
const repositoryFilter = el("input", { type: "search", placeholder: "Filter repositories",
  autocomplete: "off", "aria-label": "Filter repositories" });
repositoryFilter.addEventListener("input", () => {
  issues.query = repositoryFilter.value;
  renderRepositories(document.getElementById("secondary"));
});

function renderRepositories(column) {
  const entries = page.sidebar ? page.sidebar.entries : [];
  const running = entries.filter((entry) => entry.state === "running");
  const tabs = el("div", { class: "tabs" }, ...[["all", `Repositories (${entries.length})`],
    ["running", `Running (${running.length})`]].map(([key, label]) => el("button", {
    class: `tab${issues.tab === key ? " on" : ""}`, text: label,
    onclick: () => {
      issues.tab = key;
      renderRepositories(column);
    },
  })));
  const query = issues.query.toLowerCase();
  const shown = (issues.tab === "running" ? running : entries)
    .filter((entry) => entry.label.toLowerCase().includes(query));
  const every = el("a", { class: `entry every${issues.selected ? "" : " selected"}`,
    href: "#issues" }, el("div", { class: "line" },
    el("span", { class: "name", text: "All repositories" }),
    el("span", { class: "count", text: `# ${page.all ? sectionCounts().issues || 0 :
      sectionCounts().open || 0}` })));
  const list = !shown.length ? [el("div", { class: "empty", text: !entries.length ?
    "No repository has issues in the store yet." :
    issues.tab === "running" && !query ? "Nothing is running now." :
    "No repository matches." })] : shown.map((entry) => el("a", {
    class: `entry ${entry.state}${entry.id === issues.selected ? " selected" : ""}`,
    href: `#${encodeURIComponent(entry.id)}`,
    title: `${entry.label}: ${entry.state}`,
  },
  el("div", { class: "line" }, icon(entry.state),
    el("span", { class: "name", text: entry.label }),
    el("span", { class: "count", text: `# ${entry.issues}` })),
  el("div", { class: "when" }, clock(),
    el("span", { text: entry.updated_at ? `Updated ${ago(entry.updated_at)}` : "" }))));
  column.replaceChildren(tabs, el("label", { class: "search filter" }, repositoryFilter),
    el("div", { class: "entries" }, every, ...list));
}

let shownList = "";
addSection({
  id: "issues", label: "Issues", icon: "issues", order: 20, fallback: true,
  href: "#issues",
  count: () => page.all ? sectionCounts().issues : sectionCounts().open,
  route: (path, params) => path !== "" && readIssues(path, params),
  tabs: () => [
    { label: "Issues", icon: "issues", on: issues.view === "list",
      href: issues.selected ? `#${encodeURIComponent(issues.selected)}` : "#issues" },
    ...issues.view === "issue" ? [{ label: `Issue #${issues.issue}`, icon: "issue",
      on: true, href: issueFragment(issues.selected, issues.issue) }] : [],
  ],
  actions: () => [scopeToggle(page.all, (all) => {
    page.all = all;
    issues.list.cursors = [null];
    issues.list.asOf = null;
    refresh();
  }), "inbox"],
  title: () => issues.view === "issue" ? null : "Issues",
  description: () => "What Wonka does on each issue, step by step: choose a " +
    "repository to see only its issues.",
  secondary: renderRepositories,
  refresh: async () => {
    if (issues.view === "list") {
      await refreshList();
      return;
    }
    const answer = await getJson(`/api/issues/${issues.selected}/${issues.issue}`);
    issues.data = answer.status === 404 ? null : answer.data;
  },
  render: (body) => {
    if (issues.view === "issue") {
      shownList = "";
      renderIssue(body, issues.selected, issues.issue, issues.data);
      return;
    }
    // Drawn again only when it changed, so typing in its search box goes on.
    const shown = JSON.stringify([location.hash, page.all, issues.data,
      page.sidebar && page.sidebar.entries]);
    if (shown === shownList && body.childNodes.length) return;
    shownList = shown;
    renderList(body);
  },
  error: () => issues.data && issues.data.error,
});
