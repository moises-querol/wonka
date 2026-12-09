"use strict";
// The inbox: the issues of every repository that wait for a person, in the
// navbar's tray and in the Inbox section, `#inbox`. The page's poll refreshes
// it; it reads only `/api/inbox`, which ignores the page's scope.
const inbox = { data: null, open: false };

async function refreshInbox() {
  const response = await fetch("/api/inbox");
  if (!response.ok) throw new Error(`/api/inbox answered ${response.status}`);
  inbox.data = await response.json();
  renderInbox();
}

// Text with `code` spans, as the status comment words its next step.
function withCode(text) {
  const node = el("span");
  text.split("`").forEach((part, index) => {
    if (part) node.append(index % 2 ? el("code", { text: part }) : part);
  });
  return node;
}

function waited(since) {
  const span = ago(since);
  if (!span) return "";
  return span === "just now" ? "waiting a moment" : `waiting ${span.replace(/ ago$/, "")}`;
}

function inboxEntry(entry) {
  const here = `#${encodeURIComponent(entry.slug)}/issues/${entry.number}`;
  const answer = entry.url === entry.issue_url ? "Answer on the issue ↗" :
    "Answer on the pull request ↗";
  return el("div", { class: "inbox-entry" },
    el("div", { class: "line" },
      el("span", { class: "where", text: `${entry.slug} #${entry.number}` }),
      el("span", { class: "since", title: entry.since, text: waited(entry.since) })),
    el("a", { class: "title", href: here, text: entry.title || `Issue ${entry.number}`,
      onclick: () => toggleInbox(false) }),
    el("div", { class: "phase", text: entry.phase }),
    el("div", { class: "next" }, el("strong", { text: "Next: " }), withCode(entry.next_step)),
    link(entry.url, { class: "answer", text: answer }));
}

function renderInbox() {
  const entries = inbox.data ? inbox.data.entries : [];
  const count = document.getElementById("inbox-count");
  count.hidden = !entries.length;
  count.textContent = entries.length > 99 ? "99+" : String(entries.length);
  const button = document.getElementById("inbox-button");
  button.title = entries.length ?
    `${plural(entries.length, "issue")} waiting for a person` : "No issue waits for a person";
  button.setAttribute("aria-expanded", String(inbox.open));
  button.classList.toggle("on", inbox.open);
  const panel = document.getElementById("inbox-panel");
  panel.hidden = !inbox.open;
  if (!inbox.open) return;
  const error = inbox.data && inbox.data.error;
  panel.replaceChildren(...[
    el("div", { class: "inbox-head" }, el("strong", { text: "Waiting for a person" }),
      el("span", { class: "muted", text: entries.length ? String(entries.length) : "" })),
    error ? el("div", { class: "notice", text: error }) : null,
    entries.length ? el("div", { class: "inbox-list" }, ...entries.map(inboxEntry)) :
      el("div", { class: "empty", text: "No issue waits for a person." }),
  ].filter(Boolean));
}

function toggleInbox(open) {
  inbox.open = open === undefined ? !inbox.open : open;
  renderInbox();
}

document.getElementById("inbox-button").addEventListener("click", () => toggleInbox());
document.addEventListener("click", (event) => {
  if (inbox.open && !event.target.closest("#inbox")) toggleInbox(false);
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && inbox.open) toggleInbox(false);
});

addSection({
  id: "inbox", label: "Inbox", icon: "inbox", order: 30,
  href: "#inbox",
  count: () => sectionCounts().waiting,
  route: (path) => path === "inbox",
  tabs: () => [{ label: "Waiting for a person", icon: "inbox", href: "#inbox", on: true }],
  description: () => "The issues Wonka cannot go on with until a person answers, " +
    "oldest first.",
  refresh: async () => {},
  render: (body) => {
    const entries = inbox.data ? inbox.data.entries : [];
    body.replaceChildren(entries.length ?
      el("div", { class: "inbox-page" }, ...entries.map(inboxEntry)) :
      el("div", { class: "empty", text: "No issue waits for a person." }));
  },
  error: () => inbox.data && inbox.data.error,
});
