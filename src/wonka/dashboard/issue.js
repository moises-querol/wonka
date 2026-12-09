"use strict";
// One issue's page: its header, then tabs for its timeline, plan, outcome,
// conversation, settings, earlier attempt and raw log. Log and plan text is
// always set as text, never as HTML.
const ISSUE_TABS = [
  ["timeline", "Timeline"],
  ["plan", "Plan"],
  ["outcome", "Outcome"],
  ["conversation", "Conversation"],
  ["settings", "Settings"],
  ["earlier", "Earlier attempt"],
  ["raw", "Raw log"],
];
const issueView = {
  key: null, // `<slug>#<number>` of the issue shown, to reset the rest on a new one
  tab: "timeline",
  open: new Set(), // the keys of the folds a person opened
  shown: null, // the JSON last rendered, so a poll that changed nothing keeps the DOM
};

function duration(seconds) {
  if (seconds === null || seconds === undefined) return "";
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const rest = Math.round(seconds % 60);
  if (hours) return `${hours}h ${minutes}m`;
  if (minutes) return `${minutes}m ${rest}s`;
  return `${rest}s`;
}

function number(value) {
  return Number(value || 0).toLocaleString();
}

function tokenText(tokens) {
  if (!tokens) return "";
  const parts = [`${number(tokens.input)} in`];
  if (tokens.cache_read) parts.push(`${number(tokens.cache_read)} cache read`);
  if (tokens.cache_write) parts.push(`${number(tokens.cache_write)} cache write`);
  parts.push(`${number(tokens.output)} out`);
  return parts.join(" · ");
}

function shown(value) {
  if (value === null || value === undefined || value === "") return false;
  return !(Array.isArray(value) && !value.length);
}

function valueText(value) {
  if (typeof value === "boolean") return value ? "yes" : "no";
  if (Array.isArray(value) && value.every((item) => typeof item !== "object")) {
    return value.join(", ");
  }
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

// A list of label and value pairs, leaving out those with no value.
function facts(pairs) {
  const rows = pairs.filter(([, value]) => shown(value));
  if (!rows.length) return null;
  return el("dl", { class: "facts" }, ...rows.flatMap(([label, value]) => [
    el("dt", { text: label }),
    el("dd", {}, value instanceof Node ? value : document.createTextNode(valueText(value))),
  ]));
}

// A block of text kept as it is, such as test output or a report.
function pre(text) {
  return el("pre", { class: "text", text });
}

// A fold that stays open or closed across the page's polls.
function fold(key, summary, body, cls) {
  const node = el("details", { class: `fold${cls ? ` ${cls}` : ""}` },
    el("summary", {}, ...[].concat(summary)));
  if (issueView.open.has(key)) node.open = true;
  node.addEventListener("toggle", () => {
    if (node.open) issueView.open.add(key);
    else issueView.open.delete(key);
  });
  let filled = false;
  const fill = () => {
    if (filled || !node.open) return;
    filled = true;
    for (const child of [].concat(body())) if (child) node.append(child);
  };
  node.addEventListener("toggle", fill);
  fill();
  return node;
}

function section(title, ...children) {
  const kept = children.filter(Boolean);
  if (!kept.length) return null;
  return el("section", { class: "block" }, el("h2", { text: title }), ...kept);
}

function meta(...parts) {
  return el("span", { class: "fold-meta", text: parts.filter(Boolean).join(" · ") });
}

function textFold(key, label, text) {
  if (!shown(text)) return null;
  return fold(key, el("span", { text: label }), () => pre(text), "inner");
}

function table(head, rows) {
  if (!rows.length) return null;
  return el("table", { class: "grid" },
    el("thead", {}, el("tr", {}, ...head.map((cell) => el("th", { text: cell })))),
    el("tbody", {}, ...rows.map((row) => el("tr", {}, ...row.map((cell) =>
      el("td", {}, cell instanceof Node ? cell : document.createTextNode(
        cell === null || cell === undefined ? "" : valueText(cell))))))));
}

function criteriaTable(criteria) {
  return table(["", "Criterion", "Evidence"], (criteria || []).map((item) => [
    icon(item.met ? "passed" : "failed"), item.criterion, item.evidence]));
}

// The parts every agent entry has: limits, requests, settings and tool calls.
function agentDetail(key, entry) {
  const settings = entry.settings || {};
  const requests = entry.requests || [];
  const calls = entry.tool_calls || [];
  return [
    facts([
      ["Started", entry.started_at], ["Finished", entry.finished_at],
      ["Time", duration(entry.seconds)], ["Tokens", tokenText(entry.tokens)],
      ["Profile", settings.profile], ["Effort", settings.effort],
      ["Step limit", entry.max_steps],
      ["Stopped by", entry.limit ? `the ${entry.limit} limit` : null],
      ["Retries", entry.retries],
    ]),
    requests.length ? fold(`${key}/requests`, [el("span", { text: "Requests" }),
      meta(plural(requests.length, "request"))], () => table(
      ["#", "Input", "Cache read", "Cache write", "Output", "Seconds", "Failed"],
      requests.map((request, index) => [index + 1, request.input, request.cache_read,
        request.cache_write, request.output, request.seconds, request.failed])),
    "inner") : null,
    calls.length ? fold(`${key}/tools`, [el("span", { text: "Tool calls" }),
      meta(plural(calls.length, "call"))], () => el("ol", { class: "calls" },
      ...calls.map((call) => toolCall(call))), "inner") : null,
  ];
}

function toolCall(call) {
  const { tool, turn, error, calls, ...args } = call;
  const node = el("li", { class: error ? "failed" : "" },
    el("code", { text: tool || "?" }));
  if (calls) node.append(` × ${calls}`);
  if (Object.keys(args).length) node.append(" ", el("span", { class: "args",
    text: JSON.stringify(args) }));
  if (turn) node.append(el("span", { class: "fold-meta", text: ` turn ${turn}` }));
  if (error) node.append(el("span", { class: "why", text: " failed" }));
  return node;
}

function testsDetail(key, tests) {
  if (!tests) return null;
  return [
    facts([["Exit code", tests.exit_code === null ? "none" : tests.exit_code],
      ["Time", duration(tests.seconds)]]),
    textFold(`${key}/output`, "Output tail", tests.output_tail),
  ];
}

function stepState(state) {
  return el("span", { class: `badge ${state}`, text: STATE_WORDS[state] || state });
}

function roundFold(key, round, trace, label) {
  const state = trace ? trace.state : "not_reached";
  const review = round.review;
  return fold(key, [icon(state === "not_reached" ? "idle" : state),
    el("span", { class: "fold-title", text: label }),
    meta(round.model, round.outcome, tokenText(round.tokens), duration(round.seconds)),
    trace && trace.tests ? el("span", { class: "fold-meta" }, " tests ",
      stepState(trace.tests), " review ", stepState(trace.review)) : null,
  ], () => [
    textFold(`${key}/input`, "Input", round.input),
    textFold(`${key}/report`, "Report", round.report),
    section("Tests", ...[].concat(testsDetail(key, round.tests))),
    review ? section(`Review${review.reused ? " (reused)" : ""}`,
      facts([["Model", review.model], ["Passed", review.passed]]),
      criteriaTable(review.criteria),
      ...agentDetail(`${key}/review`, review)) : null,
    section("Agent", ...agentDetail(key, round)),
  ]);
}

function codeSteps(key, steps) {
  return (steps || []).map((step, index) => fold(`${key}/${index}`, [
    icon(step.exit_code === 0 ? "passed" : "failed"),
    el("span", { class: "fold-title", text: step.step }),
    meta(step.command.join(" "), duration(step.seconds)),
  ], () => [
    facts([["Command", step.command.join(" ")], ["Image", step.image],
      ["Exit code", step.exit_code === null ? "none" : step.exit_code],
      ["Timed out", step.timed_out], ["Error", step.error],
      ["Started", step.started_at], ["Finished", step.finished_at]]),
    textFold(`${key}/${index}/output`, "Output tail", step.output_tail),
  ]));
}

function planningFolds(key, entries) {
  return (entries || []).map((entry, index) => fold(`${key}/${index}`, [
    icon(entry.finished_at ? (entry.limit ? "failed" : "passed") : "running"),
    el("span", { class: "fold-title", text: `Planning ${index + 1}` }),
    meta(entry.model, tokenText(entry.tokens), duration(entry.seconds)),
  ], () => [facts([["Model", entry.model]]), ...agentDetail(`${key}/${index}`, entry)]));
}

function runPart(run, trace, index) {
  const key = `run/${index}`;
  const state = trace ? trace.state : "not_reached";
  const rounds = run.rounds.map((round, number) => roundFold(`${key}/round/${number}`,
    round, trace && trace.rounds[number], `Round ${round.round}`));
  if (run.refactor) {
    const refactor = trace && trace.refactor;
    rounds.push(roundFold(`${key}/refactor`, run.refactor, refactor, "Refactor"));
  }
  const rebase = (run.rebase || []).map((step, number) => fold(`${key}/rebase/${number}`, [
    icon(step.resolved ? "passed" : "failed"),
    el("span", { class: "fold-title", text: `Rebase ${step.commit.slice(0, 7)}` }),
    meta(step.subject, `attempt ${step.attempt}`, step.model),
  ], () => [
    facts([["Commit", step.commit], ["Subject", step.subject], ["Files", step.files],
      ["Attempt", step.attempt], ["Model", step.model], ["Resolved", step.resolved]]),
    textFold(`${key}/rebase/${number}/report`, "Report", step.report),
    ...agentDetail(`${key}/rebase/${number}`, step),
  ]));
  const calls = (run.model_calls || []).map((call) => [call.purpose, call.model,
    tokenText(call.tokens), duration(call.seconds),
    [call.settings && call.settings.profile, call.settings && call.settings.effort]
      .filter(Boolean).join(" · "), call.started_at, call.finished_at]);
  const planned = run.planned;
  return el("section", { class: `run-card ${state}` },
    el("div", { class: "run-head" }, icon(state === "not_reached" ? "idle" : state),
      el("strong", { text: `Run ${run.run}` }),
      meta(run.trigger, run.outcome, tokenText(run.tokens), duration(run.seconds),
        run.started_at ? `started ${ago(run.started_at)}` : "")),
    run.error || run.failure ? el("p", { class: "why",
      text: [run.error, run.failure].filter(Boolean).join(" · ") }) : null,
    facts([["Started", run.started_at], ["Finished", run.finished_at],
      ["Updated from", run.updated_from],
      ["Merge queue removal", run.merge_queue_removal],
      ["CI failures", run.ci_failures],
      ["Baseline", run.baseline ? duration(run.baseline.seconds) ||
        run.baseline.started_at || "started" : null]]),
    run.tests ? section("Run tests", ...[].concat(testsDetail(`${key}/tests`, run.tests)))
      : null,
    planned ? fold(`${key}/planned`, el("span", { text: "Planned change" }), () => facts([
      ["Type", planned.type], ["Size", planned.size], ["Steps", planned.steps],
      ["Files named", planned.named], ["Files created", planned.created],
      ["Modules", planned.modules], ["Documentation", planned.documentation]]),
    "inner") : null,
    calls.length ? fold(`${key}/calls`, [el("span", { text: "Model calls" }),
      meta(plural(calls.length, "call"))], () => table(
      ["Purpose", "Model", "Tokens", "Time", "Settings", "Started", "Finished"], calls),
    "inner") : null,
    el("div", { class: "rounds" }, ...rounds, ...rebase),
    lessonList(run.lessons),
    filedIssues(run.issues));
}

function lessonList(lessons) {
  if (!lessons || !lessons.length) return null;
  return section("Lessons learned", el("ul", { class: "plain" }, ...lessons.map((item) =>
    el("li", {}, el("span", { class: "badge", text: item.kind }), " ",
      document.createTextNode(item.lesson)))));
}

function filedIssues(issues) {
  if (!issues || !issues.length) return null;
  return section("Issues it asked to file", ...issues.map((item, index) =>
    fold(`filed/${item.title}/${index}`, [
      el("span", { class: "badge", text: item.kind }),
      el("span", { class: "fold-title", text: item.title }),
      item.url ? link(item.url, { class: "out", text: "↗" }) : meta("not filed yet"),
    ], () => pre(item.body), "inner")));
}

function pullRequestPart(log) {
  const queue = log.merge_queue;
  const pull = log.pull_request;
  return section("Pull request",
    facts([
      ["Pull request", pull ? link(pull.url, { text: `#${pull.number}` }) : null],
      ["Draft state", log.draft_state], ["Draft state asked", log.draft_pending],
      ["Head commit", log.head_commit], ["CI reviewed commit", log.ci_reviewed_commit],
      ["Squashed", log.squashed], ["Merge refused", log.merge_refused],
    ]),
    queue ? section("Merge queue",
      facts([["Queued now", queue.queued], ["Queued heads", queue.heads],
        ["Fix asked", queue.fix], ["Taken out by a person", queue.manual]]),
      table(["Removed head", "Reason"], queue.removals.map((item) =>
        [item.head, item.reason]))) : null);
}

function outcomePart(log, runs) {
  const merged = log.merged;
  const planned = [...(runs || [])].reverse().map((run) => run.planned).find(Boolean);
  const issues = (runs || []).flatMap((run) => run.issues || []);
  return [
    section("Acceptance criteria", criteriaTable(log.criteria),
      facts([["Reviewed tree", log.reviewed && log.reviewed.tree]])),
    planned || merged || log.measured ? section("Planned against merged",
      table(["", "Planned", "Merged"], [
        ["Size", planned ? planned.size : "", log.measured ?
          `${log.measured.size} (at ${log.measured.commit.slice(0, 7)})` : ""],
        ["Modules", planned ? planned.modules : "", merged ? merged.modules : ""],
        ["Files", planned ? planned.named : "", merged ? merged.changed : ""],
        ["New files", planned ? planned.created : "", merged ? merged.added : ""],
        ["Documentation", planned ? planned.documentation : "",
          merged ? merged.documentation : ""],
        ["Lines", "", merged ? `+${merged.additions} −${merged.deletions}` : ""],
      ])) : null,
    lessonList(log.merged_lessons),
    filedIssues(issues),
    section("Closing", facts([["Issue closed", log.issue_closed],
      ["Closed as done", log.closed_as_done]])),
    pullRequestPart(log),
  ];
}

function conversationPart(log) {
  const waiting = log.waiting || {};
  return [
    section("Waiting for a person", facts([
      ["Why", waiting.phase], ["Next", waiting.next_step],
      ["Situation", waiting.situation], ["Since", waiting.since],
    ])),
    section("/wonka commands", table(["Kind", "Command", "Outcome"],
      (log.commands || []).map((item) => [item.kind, item.command, item.outcome]))),
    section("Review comments", table(["Kind", "Updated", "Action"],
      (log.addressed_comments || []).map((item) => [item.kind, item.updated_at,
        item.action]))),
    section("State", facts([
      ["Status labels", log.status_labels], ["Notice", log.notice],
      ["Cancelled", log.cancelled], ["Runs on its own", log.bot_runs],
      ["Stopped on its own", log.bot_stop], ["Retry after run", log.retry_after_run],
    ])),
  ];
}

function settingsPart(log) {
  const settings = log.settings;
  return [
    section("Branches", facts([
      ["Branch", log.branch], ["Base branch", log.base],
      ["Base lines reported", log.base_reported], ["Fresh branch", log.fresh_branch],
      ["Repository", log.repository], ["Candidate repositories", log.candidates],
      ["Repository file reported", log.repository_file_reported],
    ])),
    settings ? section("Settings",
      facts([["File", settings.file || "none"], ["Notes", settings.notes],
        ["Errors", settings.errors]]),
      table(["Setting", "Value", "From"], Object.entries(settings.values || {}).map(
        ([name, item]) => [name, item.value, item.source])),
      table(["Folder", "Toolchain", "Image", "From"], (settings.toolchains || []).map(
        (item) => [item.folder, item.toolchain, item.image, item.source]))) : null,
  ];
}

// The issue-level parts of the log; the earlier attempt shows the same.
function stateFacts(log) {
  const step = log.last_step || {};
  return facts([["Status", log.status], ["Updated", log.updated_at],
    ["Last step", step.step], ["Last step error", step.error],
    ["Last step started", step.started_at], ["Last step finished", step.finished_at],
    ["Last step time", duration(step.seconds)]]);
}

function attemptParts(log, runs, key) {
  return [
    stateFacts(log),
    section("Planning", ...planningFolds(`${key}/planning`, log.planning)),
    section("Setup steps", ...codeSteps(`${key}/code`, log.code_steps)),
    ...outcomePart(log, runs),
    ...conversationPart(log),
    ...settingsPart(log),
  ];
}

function timeline(data) {
  const log = data.log;
  const trace = data.card.trace;
  return [
    stateFacts(log),
    section("Planning", ...planningFolds("planning", log.planning)),
    section("Setup steps", ...codeSteps("code", log.code_steps)),
    ...log.runs.map((run, index) => runPart(run, trace && trace.runs[index], index)),
    pullRequestPart(log),
  ];
}

function planPart(data) {
  if (!data.plan) return [];
  const plan = data.plan;
  return [
    plan.refusal ? el("div", { class: "notice failed" },
      el("strong", { text: "The planning agent refused this issue. " }),
      document.createTextNode(plan.refusal)) : null,
    plan.preamble.trim() ? pre(plan.preamble) : null,
    ...plan.sections.map((part) => el("section", { class: "block" },
      el("h2", { text: part.title }), pre(part.body))),
  ];
}

// The raw log as folds: each object and list folds, its values set as text.
function rawValue(key, value, label) {
  if (value !== null && typeof value === "object") {
    const entries = Array.isArray(value) ? value.map((item, index) => [index, item])
      : Object.entries(value);
    const size = Array.isArray(value) ? `[${value.length}]` : `{${entries.length}}`;
    return fold(key, [el("span", { class: "raw-key", text: label }),
      el("span", { class: "fold-meta", text: size })],
    () => el("div", { class: "raw-body" }, ...entries.map(([name, item]) =>
      rawValue(`${key}/${name}`, item, String(name)))), "raw");
  }
  return el("div", { class: "raw-leaf" }, el("span", { class: "raw-key", text: label }),
    el("span", { class: `raw-value ${value === null ? "null" : typeof value}`,
      text: JSON.stringify(value) }));
}

function issueHeader(slug, number, data) {
  const card = data ? data.card : null;
  const state = card ? rowState(card) : "idle";
  const title = card && card.title ? card.title : `Issue ${number}`;
  const subtitle = el("p", { class: "subtitle" });
  const add = (...parts) => {
    if (subtitle.childNodes.length) subtitle.append(" · ");
    subtitle.append(...parts);
  };
  if (card && card.current_step) add(`step: ${card.current_step}`);
  if (card && card.step_error) add(el("span", { class: "why", text: card.step_error }));
  if (card) add(link(card.url, { text: "issue ↗" }));
  if (card && card.pull_request_url) add(link(card.pull_request_url,
    { text: "pull request ↗" }));
  if (data && data.log && data.log.branch) add(`branch ${data.log.branch}`);
  if (data && data.totals) {
    add(`${tokenText(data.totals.tokens)} tokens`);
    add(`${duration(data.totals.seconds)} of work`);
  }
  if (card && card.updated_at) add(`updated ${ago(card.updated_at)}`);
  return [
    el("a", { class: "back", href: `#${encodeURIComponent(slug)}`, text: `← ${slug}` }),
    el("div", { class: "heading" },
      el("h1", { text: title }),
      el("span", { class: "number", text: `#${number}` }),
      card && card.status ? el("span", { class: "status-badge" },
        el("span", { class: "label", text: "wonka" }),
        el("span", { class: state === "idle" ? "label" : state, text: card.status }))
        : null,
      el("span", { class: "spacer" }),
      // Actions on the issue go here.
      el("div", { class: "actions", id: "issue-actions" })),
    subtitle,
    card ? conditionBadges(card.pull_request_condition) : null,
    card && card.trace ? trace(card) : null,
  ];
}

function issueTabs(data, show) {
  const tabs = ISSUE_TABS.filter(([key]) => key !== "earlier" ||
    (data.log && data.log.superseded_work));
  if (!tabs.some(([key]) => key === issueView.tab)) issueView.tab = "timeline";
  return el("div", { class: "issue-tabs" }, ...tabs.map(([key, label]) =>
    el("button", {
      class: `tab${key === issueView.tab ? " on" : ""}`,
      onclick: () => {
        issueView.tab = key;
        show();
      },
    }, label)));
}

function issueTab(data) {
  const log = data.log;
  const missing = (what) => [el("div", { class: "empty", text: what })];
  switch (issueView.tab) {
    case "plan":
      return data.plan ? planPart(data) : missing(data.plan_error);
    case "raw":
      return data.raw_log ? [rawValue("raw", data.raw_log, "log")]
        : missing(data.log_error || "No log is stored.");
    case "earlier":
      return attemptParts(log.superseded_work, [], "earlier");
    default:
      break;
  }
  if (!log) return missing(data.log_error);
  if (issueView.tab === "outcome") return outcomePart(log, log.runs);
  if (issueView.tab === "conversation") return conversationPart(log);
  if (issueView.tab === "settings") return settingsPart(log);
  return timeline(data);
}

// Render the issue's page into `body`; `data` is null when there is no issue.
function renderIssue(body, slug, number, data) {
  const key = `${slug}#${number}`;
  if (issueView.key !== key) {
    issueView.key = key;
    issueView.tab = "timeline";
    issueView.open.clear();
    issueView.open.add("raw");
    issueView.shown = null;
  }
  const json = JSON.stringify(data) + issueView.tab;
  if (json === issueView.shown) return;
  issueView.shown = json;
  if (!data) {
    body.replaceChildren(...issueHeader(slug, number, null).filter(Boolean), el("div",
      { class: "empty", text: `The store holds no issue ${slug}#${number}.` }));
    return;
  }
  const notices = [data.log_error, data.plan_error].filter(Boolean).map((text) =>
    el("div", { class: "notice", text }));
  const show = () => renderIssue(body, slug, number, data);
  body.replaceChildren(...issueHeader(slug, number, data).filter(Boolean), ...notices,
    issueTabs(data, show),
    el("div", { class: "issue-body" }, ...issueTab(data).filter(Boolean)));
}
