"use strict";
// The app shell: the sidebar of sections, the navbar of the shown section's
// tabs and actions, its title and description, and its secondary column.
// Each section adds itself with `addSection`, so a new view is one call: its
// sidebar entry, its navbar tabs and the fragments it routes. A section is
// an object with:
//   id, label, icon, order: its sidebar entry, in `order`; `bottom` puts it
//     under the others, beside the live indicator.
//   href: the fragment its entry opens.
//   count(): the number its entry shows, or null for none.
//   failing(): whether its entry shows a red dot.
//   route(path, params): whether a fragment is this section's; it reads the
//     section's state from it. The first section whose route takes it wins,
//     a `fallback` one only after every other; `#` alone opens the first.
//   tabs(): its navbar tabs, each { label, icon, href, on, failing }.
//   actions(): its navbar actions, nodes or "inbox" for the inbox tray.
//   title(), description(): its header; a null title hides it.
//   secondary(column): fills its secondary column; leave it out for none.
//   refresh(): reads its data; render(body): draws it; error(): its error.
// The page polls every `POLL_MS`: the sidebar's counts, the inbox and the
// health, then the shown section.
const POLL_MS = 5000;
const SECTIONS = [];
const page = { section: null, sidebar: null, all: false };

function addSection(section) {
  SECTIONS.push(section);
  SECTIONS.sort((a, b) => a.order - b.order);
}

function sectionCounts() {
  return page.sidebar && page.sidebar.counts ? page.sidebar.counts : {};
}

// The section the fragment names, which reads its own state from it.
function readRoute() {
  const raw = location.hash.slice(1);
  const at = raw.indexOf("?");
  const path = decodeURIComponent(at < 0 ? raw : raw.slice(0, at));
  const params = new URLSearchParams(at < 0 ? "" : raw.slice(at + 1));
  const ordered = [...SECTIONS.filter((section) => !section.fallback),
    ...SECTIONS.filter((section) => section.fallback)];
  page.section = ordered.find((section) => section.route(path, params)) || SECTIONS[0];
}

// The Open and All buttons, the navbar action of a list with finished items.
function scopeToggle(all, change) {
  return el("div", { class: "segmented", role: "group", "aria-label": "Scope" },
    ...[[false, "Open"], [true, "All"]].map(([value, label]) => el("button", {
      class: all === value ? "on" : "", text: label,
      onclick: () => change(value),
    })));
}

function navEntry(section) {
  const count = section.count ? section.count() : null;
  const failing = section.failing ? section.failing() : false;
  return el("a", {
    class: `nav-item${section === page.section ? " selected" : ""}` +
      `${failing ? " failing" : ""}`,
    href: section.href, title: section.label,
    "aria-current": section === page.section ? "page" : null,
  }, svgIcon(section.icon), el("span", { class: "nav-label", text: section.label }),
  count === null || count === undefined ? null :
    el("span", { class: "nav-count", text: String(count) }),
  el("span", { class: "alert-dot", "aria-hidden": "true" }));
}

function renderNav() {
  const top = SECTIONS.filter((section) => !section.bottom);
  const bottom = SECTIONS.filter((section) => section.bottom);
  document.getElementById("nav").replaceChildren(...top.map(navEntry));
  document.getElementById("nav-bottom").replaceChildren(...bottom.map(navEntry));
}

function renderNavbar() {
  const section = page.section;
  document.getElementById("navbar-tabs").replaceChildren(...section.tabs().map((tab) =>
    el("a", {
      class: `tab${tab.on ? " on" : ""}${tab.failing ? " failing" : ""}`,
      href: tab.href, "aria-current": tab.on ? "page" : null,
    }, tab.icon ? svgIcon(tab.icon) : null, tab.label)));
  const actions = section.actions ? section.actions() : [];
  document.getElementById("inbox").hidden = !actions.includes("inbox");
  document.getElementById("section-actions").replaceChildren(
    ...actions.filter((action) => action !== "inbox"));
}

function renderHeader() {
  const section = page.section;
  const title = section.title ? section.title() : section.label;
  document.getElementById("section-head").hidden = !title;
  document.getElementById("section-title").textContent = title || "";
  document.getElementById("section-description").textContent =
    section.description ? section.description() : "";
  const column = document.getElementById("secondary");
  column.hidden = !section.secondary;
  if (section.secondary) section.secondary(column);
  else column.replaceChildren();
}

function renderShell() {
  renderNav();
  renderNavbar();
  renderHeader();
}

function showError(message) {
  const banner = document.getElementById("banner");
  banner.replaceChildren(message ? el("div", { class: "banner", text: message }) : "");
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
  const section = page.section;
  const shown = location.hash;
  try {
    page.sidebar = (await getJson(`/api/sidebar${page.all ? "?all=1" : ""}`)).data;
    refreshHealth();
    await refreshInbox();
    await section.refresh();
    // The fragment may have changed while a request was out.
    if (location.hash !== shown || section !== page.section) return;
    renderShell();
    section.render(document.getElementById("body"));
    showError(page.sidebar.error || (section.error ? section.error() : null));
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

// Settings: where Wonka's configuration lives, until the page can show it.
addSection({
  id: "settings", label: "Settings", icon: "settings", order: 1000, bottom: true,
  href: "#settings",
  route: (path) => path === "settings",
  tabs: () => [{ label: "Settings", icon: "settings", href: "#settings", on: true }],
  description: () => "Wonka's settings, which this read-only page does not change.",
  refresh: async () => {},
  render: (body) => {
    body.replaceChildren(el("div", { class: "block" },
      el("p", { text: "Wonka reads its settings from its config.toml, and each " +
        "repository's from its .wonka.yaml. Run wonka doctor to check them." })));
  },
});

// Ctrl K: find repositories, issues and pull requests by name or title.
const palette = { results: [], at: 0, timer: null, asked: "" };

function openPalette(open) {
  document.getElementById("palette").hidden = !open;
  if (!open) return;
  const input = document.getElementById("palette-input");
  input.value = "";
  palette.results = [];
  renderPalette();
  input.focus();
}

async function searchPalette(query) {
  palette.asked = query;
  const words = query.toLowerCase();
  const repositories = (page.sidebar ? page.sidebar.entries : [])
    .filter((entry) => entry.label.toLowerCase().includes(words)).slice(0, 5)
    .map((entry) => ({ kind: "Repository", label: entry.label, where: entry.state,
      href: `#${encodeURIComponent(entry.id)}` }));
  const q = encodeURIComponent(query);
  const [pulls, issues] = await Promise.all([
    getJson(`/api/pull-requests?view=all&limit=5&q=${q}`),
    getJson(`/api/issues?status=all&limit=5&q=${q}`),
  ]);
  if (palette.asked !== query) return;
  palette.results = [
    ...repositories,
    ...pulls.data.pull_requests.map((row) => ({ kind: "Pull request",
      label: `#${row.number} ${row.title || ""}`, where: row.slug,
      href: issueFragment(row.slug, row.issue) })),
    ...issues.data.issues.map((card) => ({ kind: "Issue",
      label: `#${card.number} ${card.title || ""}`, where: card.slug,
      href: issueFragment(card.slug, card.number) })),
  ];
  palette.at = 0;
  renderPalette();
}

function renderPalette() {
  const list = document.getElementById("palette-results");
  const query = document.getElementById("palette-input").value.trim();
  if (!palette.results.length) {
    list.replaceChildren(el("div", { class: "empty", text: query ?
      "Nothing matches." : "Type to find a repository, issue or pull request." }));
    return;
  }
  list.replaceChildren(...palette.results.map((item, index) => el("a", {
    class: `palette-item${index === palette.at ? " on" : ""}`, href: item.href,
    onclick: () => openPalette(false),
  }, el("span", { class: "kind", text: item.kind }),
  el("span", { class: "label", text: item.label }),
  el("span", { class: "where", text: item.where }))));
}

function startPalette() {
  const input = document.getElementById("palette-input");
  input.addEventListener("input", () => {
    clearTimeout(palette.timer);
    const query = input.value.trim();
    palette.asked = query;
    if (!query) {
      palette.results = [];
      renderPalette();
      return;
    }
    palette.timer = setTimeout(() => searchPalette(query).catch(() => {}), 200);
  });
  input.addEventListener("keydown", (event) => {
    const count = palette.results.length;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (!count) return;
      palette.at = (palette.at + (event.key === "ArrowDown" ? 1 : count - 1)) % count;
      renderPalette();
    } else if (event.key === "Enter" && count) {
      location.hash = palette.results[palette.at].href;
      openPalette(false);
    }
  });
  document.getElementById("search-open").addEventListener("click", () => openPalette(true));
  document.getElementById("palette").addEventListener("click", (event) => {
    if (event.target.id === "palette") openPalette(false);
  });
  document.addEventListener("keydown", (event) => {
    const typing = ["INPUT", "SELECT", "TEXTAREA"].includes(document.activeElement.tagName);
    if ((event.key === "k" && (event.ctrlKey || event.metaKey)) ||
      (event.key === "/" && !typing)) {
      event.preventDefault();
      openPalette(true);
    } else if (event.key === "Escape" && !document.getElementById("palette").hidden) {
      openPalette(false);
    }
  });
}

// The collapse button folds the sidebar to its icons, and the page keeps it.
function startCollapse() {
  const layout = document.getElementById("layout");
  const button = document.getElementById("collapse");
  const apply = (collapsed) => {
    layout.classList.toggle("collapsed", collapsed);
    button.title = collapsed ? "Expand the sidebar" : "Collapse the sidebar";
    button.setAttribute("aria-label", button.title);
    button.setAttribute("aria-expanded", String(!collapsed));
  };
  apply(localStorage.getItem("wonka.sidebar") === "collapsed");
  button.addEventListener("click", () => {
    const collapsed = !layout.classList.contains("collapsed");
    localStorage.setItem("wonka.sidebar", collapsed ? "collapsed" : "open");
    apply(collapsed);
  });
}

// The theme button switches light and night; the page's head set the first one.
function startTheme() {
  const root = document.documentElement;
  const button = document.getElementById("theme");
  const apply = (theme) => {
    root.dataset.theme = theme;
    const next = theme === "night" ? "light" : "night";
    button.replaceChildren(svgIcon(theme === "night" ? "sun" : "moon", 15));
    button.title = `Switch to ${next} mode`;
    button.setAttribute("aria-label", button.title);
  };
  apply(root.dataset.theme === "night" ? "night" : "light");
  button.addEventListener("click", () => {
    const theme = root.dataset.theme === "night" ? "light" : "night";
    localStorage.setItem("wonka.theme", theme);
    apply(theme);
  });
}

// Every section's script has run by now, so each has added itself.
document.addEventListener("DOMContentLoaded", () => {
  document.getElementById("collapse").append(svgIcon("collapse"));
  startTheme();
  document.getElementById("search-open").prepend(svgIcon("search", 15));
  startPalette();
  startCollapse();
  window.addEventListener("hashchange", () => {
    readRoute();
    document.querySelector("main").scrollTop = 0;
    refresh();
  });
  readRoute();
  refresh();
  setInterval(refresh, POLL_MS);
});
