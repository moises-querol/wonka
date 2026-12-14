"use strict";
// The page reads only the JSON API; every view the sidebar opens has a route.
const POLL_MS = 5000;
const STATS = [
  ["all", "Issues", () => true],
  ["running", "Running", (card) => rowState(card) === "running"],
  ["failed", "Failed", (card) => rowState(card) === "failed"],
  ["pull_requests", "Open pull requests", (card) => card.status === "pr_open"],
];
// The fragment names a repository, as `#acme/widgets`, or one of its issues,
// as `#acme/widgets/issues/7`.
const ISSUE_FRAGMENT = /^(.+)\/issues\/(\d+)$/;
const page = {
  all: false,
  tab: "all",
  query: "",
  stat: "all",
  selected: "",
  issue: null,
  sidebar: null,
  view: null,
};

function readFragment() {
  const fragment = decodeURIComponent(location.hash.slice(1));
  const match = ISSUE_FRAGMENT.exec(fragment);
  page.selected = match ? match[1] : fragment;
  page.issue = match ? Number(match[2]) : null;
}

function issueFragment(slug, number) {
  return `#${encodeURIComponent(slug)}/issues/${number}`;
}

// Open an issue's page as a new history entry, so back returns to the list.
function openIssue(number) {
  location.hash = issueFragment(page.selected, number);
}

async function getJson(route) {
  const separator = route.includes("?") ? "&" : "?";
  const response = await fetch(`${route}${page.all ? separator + "all=1" : ""}`);
  if (!response.ok && response.status !== 404) {
    throw new Error(`${route} answered ${response.status}`);
  }
  return { status: response.status, data: await response.json() };
}

// A row opens its issue's page, unless the click was on one of its links.
function rowClick(card) {
  return (event) => {
    if (!event.target.closest("a")) openIssue(card.number);
  };
}

function issueRow(card) {
  const state = rowState(card);
  const here = issueFragment(page.selected, card.number);
  if (card.error) {
    return el("div", { class: "row failed open", onclick: rowClick(card) },
      el("div", { class: "issue" },
        el("div", { class: "title" }, icon("failed"),
          el("a", { href: here, text: `Issue #${card.number}` }),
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
        el("span", { class: "number", text: `#${card.number}` }),
        link(card.url, { class: "out", text: "↗", title: "Open on GitHub" })),
      meta),
    trace(card),
    el("div", {}, el("span", { class: `badge ${state}`, text: card.status })),
    el("div", { class: "updated", text: ago(card.updated_at) }));
}

function showError(message) {
  const banner = document.getElementById("banner");
  banner.replaceChildren(message ? el("div", { class: "banner", text: message }) : "");
}

function select(id) {
  page.stat = "all";
  if (page.issue !== null) {
    location.hash = `#${encodeURIComponent(id)}`;
    return;
  }
  page.selected = id;
  history.replaceState(null, "", `#${encodeURIComponent(id)}`);
  refresh();
}

function renderSidebar() {
  const list = document.getElementById("sidebar");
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
    onclick: (event) => {
      event.preventDefault();
      select(entry.id);
    },
  },
    el("div", { class: "line" }, icon(entry.state),
      el("span", { class: "name", text: entry.label }),
      el("span", { class: "count", text: `# ${entry.issues}` })),
    el("div", { class: "when" }, clock(),
      el("span", { text: entry.updated_at ? `Updated ${ago(entry.updated_at)}` : "" })))));
}

function renderView() {
  const body = document.getElementById("body");
  const entries = page.sidebar ? page.sidebar.entries : [];
  const entry = entries.find((item) => item.id === page.selected);
  if (!entry || !page.view) {
    body.replaceChildren(el("div", { class: "empty",
      text: entries.length ? "Choose a repository." :
        "Wonka has not taken an issue yet. Its issues appear here as it works." }));
    return;
  }
  const cards = page.view.issues || [];
  const withUrl = cards.find((card) => /^https?:\/\//.test(card.url));
  const home = withUrl ? withUrl.url.replace(/\/issues\/\d+$/, "") : null;
  const subtitle = el("p", { class: "subtitle" },
    `${plural(entry.issues, "issue")}${page.all ? "" : " open"}`,
    entry.updated_at ? ` · updated ${ago(entry.updated_at)}` : "",
    home ? " · " : "", home ? link(home, { text: "open on GitHub ↗" }) : null);
  const heading = el("div", { class: "heading" },
    el("h1", { text: entry.label.replace("/", " / ") }),
    el("span", { class: "status-badge", title: `Repository ${entry.state}` },
      el("span", { class: "label", text: "wonka" }),
      el("span", { class: entry.state, text: entry.state })));
  const filter = STATS.find(([key]) => key === page.stat)[2];
  const stats = el("div", { class: "stats" }, ...STATS.map(([key, label, test]) =>
    el("button", {
      class: `stat${key === page.stat ? " on" : ""}`,
      onclick: () => { page.stat = key; renderView(); },
    },
      el("span", { class: "label", text: label }),
      el("span", { class: "value", text: String(cards.filter(test).length) }))));
  const shown = cards.filter(filter);
  const table = el("div", { class: "table" },
    el("div", { class: "row head" },
      el("div", { text: "Issue" }), el("div", { text: "Steps" }),
      el("div", { text: "Status" }), el("div", { class: "updated", text: "Last update" })),
    ...(shown.length ? shown.map(issueRow) : [el("div", { class: "empty",
      text: cards.length ? "No issue matches this filter." : page.all ? "No issues." :
        "No open issues. Choose All to show merged and closed ones." })]));
  body.replaceChildren(heading, subtitle, stats, table);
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
  try {
    page.sidebar = (await getJson("/api/sidebar")).data;
    await refreshInbox();
    const entries = page.sidebar.entries;
    if (page.issue !== null) {
      const shown = page.issue;
      const route = `/api/issues/${page.selected}/${page.issue}`;
      const answer = await fetch(route);
      if (!answer.ok && answer.status !== 404) {
        throw new Error(`${route} answered ${answer.status}`);
      }
      const data = await answer.json();
      // The fragment may have changed while the request was out.
      if (page.issue !== shown) return;
      page.view = answer.status === 404 ? null : data;
      showError(page.sidebar.error || (page.view && page.view.error));
      renderSidebar();
      renderIssue(document.getElementById("body"), page.selected, page.issue, page.view);
    } else {
      if (entries.length && !entries.some((entry) => entry.id === page.selected)) {
        page.selected = entries[0].id;
      }
      const entry = entries.find((item) => item.id === page.selected);
      const view = entry ? await getJson(entry.route) : null;
      page.view = view && view.status !== 404 ? view.data : null;
      showError(page.sidebar.error || (page.view && page.view.error));
      renderSidebar();
      renderView();
    }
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
  if (event.key === "/" && document.activeElement.tagName !== "INPUT") {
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
    refresh();
  });
}
window.addEventListener("hashchange", () => {
  readFragment();
  page.view = null;
  document.querySelector("main").scrollTop = 0;
  refresh();
});
readFragment();
refresh();
setInterval(refresh, POLL_MS);
