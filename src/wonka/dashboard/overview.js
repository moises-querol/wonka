"use strict";
// The Overview section, `#overview`: counts across every repository, the
// oldest failed and stale issues, and a sortable table of repositories. Each
// count links to the list of the issues it counts.
const OVERVIEW_STATS = [
  ["running", "Running", "running"],
  ["failed", "Failed", "failed"],
  ["waiting", "Waiting for a person", "running"],
  ["pull_requests", "Open pull requests", "passed"],
  ["merged_today", "Merged today", "passed"],
  ["merged_week", "Merged this week", "passed"],
  ["stale", "Stale", "failed"],
  ["checks_failing", "Checks failing", "failed"],
  ["changes_requested", "Changes requested", "failed"],
  ["conflicts", "Conflicts", "failed"],
  ["ready", "Ready to merge", "passed"],
];
const overviewSort = { key: "slug", down: false };

function staleWords(seconds) {
  if (seconds % 3600 === 0) return plural(seconds / 3600, "hour");
  if (seconds % 60 === 0) return plural(seconds / 60, "minute");
  return plural(seconds, "second");
}

function countLink(count, fragment, title) {
  return el("a", { class: `count-link${count ? "" : " zero"}`, href: fragment,
    title, text: String(count) });
}

function summaryRow(row) {
  return el("div", { class: "summary-row" },
    el("a", { class: "title", href: issueFragment(row.slug, row.number),
      text: row.title || `Issue ${row.number}`, title: row.title || "" }),
    el("span", { class: "where", text: `${row.slug} #${row.number}` }),
    conditionBadges(row.pull_request_condition) || el("span"),
    el("span", { class: "since", title: row.updated_at, text: ago(row.updated_at) }));
}

function oldestPanel(title, rows, status, empty) {
  return el("div", { class: "block oldest" },
    el("div", { class: "panel-head" }, el("h2", { text: title }),
      el("a", { href: listFragment("", status), text: "All →" })),
    rows.length ? el("div", {}, ...rows.map(summaryRow)) :
      el("div", { class: "muted", text: empty }));
}

function sortedRepositories(rows) {
  const { key, down } = overviewSort;
  const value = (row) => key === "slug" ? row.slug :
    key === "updated_at" ? row.updated_at || "" : row.counts[key];
  return [...rows].sort((a, b) => {
    const [x, y] = [value(a), value(b)];
    const order = x < y ? -1 : x > y ? 1 : 0;
    return (down ? -order : order) || a.slug.localeCompare(b.slug);
  });
}

function repositoryTable(body, data) {
  const columns = [["slug", "Repository"], ["open", "Open"],
    ...OVERVIEW_STATS.map(([key, label]) => [key, label]), ["updated_at", "Last update"]];
  const header = el("div", { class: "repo-row head" }, ...columns.map(([key, label]) => {
    const on = overviewSort.key === key;
    return el("button", {
      class: `sort-head${on ? " on" : ""}`,
      "aria-sort": on ? (overviewSort.down ? "descending" : "ascending") : "none",
      text: `${label}${on ? (overviewSort.down ? " ↓" : " ↑") : ""}`,
      onclick: () => {
        overviewSort.down = on ? !overviewSort.down : key !== "slug";
        overviewSort.key = key;
        renderOverview(body, data);
      },
    });
  }));
  const rows = sortedRepositories(data.repositories).map((row) =>
    el("div", { class: `repo-row ${row.state}` },
      el("div", { class: "name" }, icon(row.state),
        el("a", { href: `#${encodeURIComponent(row.slug)}`, text: row.slug })),
      countLink(row.counts.open, listFragment(row.slug, ""), "Open issues"),
      ...OVERVIEW_STATS.map(([key, label]) =>
        countLink(row.counts[key], listFragment(row.slug, key), label)),
      el("div", { class: "updated", text: ago(row.updated_at) })));
  return el("div", { class: "table repo-table" }, header, ...(rows.length ? rows :
    [el("div", { class: "empty", text: "No repository has issues in the store yet." })]));
}

function renderOverview(body, data) {
  if (!data) return;
  const counts = data.counts;
  const repositories = data.repositories.length;
  const subtitle = el("p", { class: "subtitle",
    text: `${repositories} ${repositories === 1 ? "repository" : "repositories"} · ` +
      `${plural(counts.open, "open issue")} · ${plural(counts.issues, "issue")} in all` });
  const stats = el("div", { class: "stats" },
    ...OVERVIEW_STATS.map(([key, label, state]) => el("a", {
      class: `stat ${counts[key] ? state : ""}`,
      href: listFragment("", key),
      title: key === "stale" ?
        `Running issues with no update for ${staleWords(data.stale_after)}` : label,
    },
      el("span", { class: "label", text: label }),
      el("span", { class: "value", text: String(counts[key]) }))));
  const oldest = el("div", { class: "oldest-panels" },
    oldestPanel("Oldest failed", data.oldest_failed, "failed", "No issue failed."),
    oldestPanel(`Stale: no update for ${staleWords(data.stale_after)}`,
      data.oldest_stale, "stale", "No running issue is stale."));
  body.replaceChildren(subtitle, stats, oldest,
    el("h2", { class: "section-title", text: "Repositories" }),
    repositoryTable(body, data));
}

const overviewView = { data: null };
addSection({
  id: "overview", label: "Overview", icon: "overview", order: 40,
  href: "#overview",
  route: (path) => path === "overview",
  tabs: () => [{ label: "Overview", icon: "overview", href: "#overview", on: true }],
  description: () => "Every repository at a glance: what is running, failed, " +
    "waiting or merged, and the oldest issues that need a look.",
  refresh: async () => {
    overviewView.data = (await getJson(withStale("/api/overview"))).data;
  },
  render: (body) => renderOverview(body, overviewView.data),
  error: () => overviewView.data && overviewView.data.error,
});
