// Overview, server, activity and results.
import { h, icon } from "./dom.js";
import { action, check, claim, clock, code, day, empty, lead, link, moment, more, nameNote, notFollowed, number, plural, reach, rich, since, targets, where } from "./parts.js";

const page = (key, ...children) => h("div", { class: "page", "data-key": key }, children);

// ---------------------------------------------------------------- overview

export function overview(data) {
  if (!data.servers.length) {
    return page("overview", empty("No servers yet",
      h("p", null, "Scan a local Python MCP server from the terminal. It is read as text and never started."),
      h("p", null, code("plumbline scan path/to/server"))));
  }
  return page("overview",
    lead(data.headline, data.detail),
    data.requests.length ? h("section", { class: "sheet requests", "data-key": "requests", "aria-labelledby": "requests" },
      h("h2", { id: "requests" }, icon("clock"), data.requests.length === 1 ? "One question waits for your answer" : `${number(data.requests.length)} questions wait for your answer`),
      h("ul", null, data.requests.map(request))) : null,
    h("section", { class: "sheet servers", "data-key": "servers", "aria-labelledby": "servers" },
      h("div", { class: "sheet-head" }, h("h2", { id: "servers" }, plural(data.servers.length, "server")), split_key()),
      h("ul", null, data.servers.map(serverRow))));
}

function request(item) {
  return h("li", { "data-key": `request ${item.id}`, "data-group": item.group },
    icon(item.group),
    h("div", { class: "grow" }, h("p", null, h("bdi", { class: "tool-name" }, item.tool_label), h("span", { class: "quiet" }, " on ", h("bdi", null, item.server_label))), h("p", { class: "quiet" }, rich(item.why))),
    h("p", { class: "quiet nowrap" }, "asked ", since(item.since), " ago"),
    h("a", { class: "button button-strong", href: link("review", { server: item.server, version: item.version, tool: item.tool }) }, "Look at it"));
}

const SPLIT = [["running", "may run"], ["review", "need review"], ["blocked", "blocked"], ["denied", "denied"]];
const split_key = () => h("ul", { class: "split-key" }, SPLIT.map(([key, label]) => h("li", { "data-part": key }, h("i", { "aria-hidden": "true" }), label)));

/** One bar per server: how its tools divide. The words beside it carry the same numbers. */
function splitBar(counts) {
  const sizes = { running: counts.approved + counts.carried, blocked: counts.blocked, review: counts.stopped - counts.blocked, denied: counts.denied };
  const shown = SPLIT.filter(([key]) => sizes[key]);
  return h("div", { class: "split-cell" },
    h("div", { class: "split-bar", "aria-hidden": "true" }, shown.map(([key]) => h("i", { "data-part": key, vars: { "--size": sizes[key] } }))),
    h("p", null, shown.length ? shown.map(([key, label], place) => [place ? ", " : "", h("strong", null, number(sizes[key])), ` ${label}`]) : "No tools"));
}

function serverRow(row) {
  const waiting = row.counts.stopped > 0;
  return h("li", { "data-key": row.id, "data-state": row.state },
    h("div", { class: "server-name" }, icon({ waiting: row.counts.blocked ? "blocked" : "review", new: row.counts.blocked ? "blocked" : "review", denied: "denied", running: "approved" }[row.state]),
      h("div", null, h("a", { href: link("server", { id: row.id }) }, h("bdi", null, row.label)), h("p", { class: "quiet" }, row.state_label), nameNote(row))),
    splitBar(row.counts),
    h("p", { class: "quiet server-version" }, `Version ${row.version}`, h("br"), "found ", day(row.found_at)),
    waiting ? h("a", { class: "button button-line", href: link("review", { server: row.id, version: row.version }) }, row.state === "new" ? "Review tools" : "Review update")
      : h("a", { class: "button button-plain", href: link("server", { id: row.id }) }, "Open"));
}

// ---------------------------------------------------------------- one server

export function server(data) {
  const waiting = data.counts.stopped;
  const isNewest = data.version === data.newest;
  return h("div", { class: "page page-wide", "data-key": `server ${data.id}` },
    lead(h("bdi", null, data.label), isNewest ? `${data.state_label}. ${plural(data.tools, "tool")} in version ${data.version}.` : `You are looking at version ${data.version}. The newest is version ${data.newest}.`, [["Overview", link("")]]),
    waiting ? h("p", { class: "callout", "data-tone": "ask", "data-key": "waiting" }, icon("review"), h("span", { class: "grow" }, h("strong", null, isNewest ? `${plural(waiting, "tool")} ${waiting === 1 ? "waits" : "wait"} for a decision.` : `${plural(waiting, "tool")} in this version ${waiting === 1 ? "was" : "were"} never decided.`)),
      h("a", { class: "button button-strong", href: link("review", { server: data.id, version: data.version }) }, "Review")) : null,
    h("div", { class: "split", "data-key": "split" }, timeline(data), h("div", null, toolTable(data), startup(data))));
}

function timeline(data) {
  const names = { waiting: "review", approved: "approved", carried: "carried", none: "denied" };
  return h("nav", { class: "rail timeline", "data-key": "timeline", "aria-label": "Versions" },
    h("h2", null, "Versions"),
    h("ol", null, data.timeline.map((row) => h("li", { "data-key": `v${row.version}`, "data-state": row.state },
      icon(names[row.state]),
      h("a", { href: link("server", { id: data.id, version: row.version }), "aria-current": row.shown ? "true" : null },
        h("strong", null, `Version ${row.version}`), row.newest ? h("span", { class: "quiet" }, " newest") : null,
        h("span", { class: "rail-note" }, row.summary),
        h("span", { class: "rail-note" }, "found ", moment(row.found_at)))))),
    h("p", { class: "quiet small" }, "Every version stays stored, so an update is always compared with what was approved."));
}

function toolTable(data) {
  return h("section", { class: "sheet tools", "data-key": "tools", "aria-labelledby": "tools" },
    h("div", { class: "sheet-head" }, h("h2", { id: "tools" }, `What each tool can do in version ${data.version}`)),
    data.rows.length ? [
      h("div", { class: "tool-row tool-row-head", "aria-hidden": "true" }, h("span", null, "Tool"), h("span", null, "Who decides the target"), h("span", null, "Claims"), h("span", null, "Decision")),
      h("ul", null, data.rows.map(toolRow))] : h("p", { class: "quiet" }, "The scan found no tools in this version."));
}

function toolRow(row) {
  return h("li", { "data-key": row.id }, h("details", null,
    h("summary", { class: "tool-row" },
      h("span", { class: "tool-cell" }, icon("next"), icon(row.group), h("span", null, h("bdi", { class: "tool-name" }, row.label), nameNote(row))),
      h("span", { class: "targets" }, row.targets.length ? row.targets.map((item) => h("span", { class: "target" }, meter(item), h("span", null, h("strong", null, item.reach_label), `: can ${item.can}`))) : row.unknown_calls ? null : h("span", { class: "quiet" }, row.followed ? "No sensitive operation found" : "Could not be followed"),
        row.unknown_calls ? h("span", { class: "quiet" }, `${row.targets.length ? "and " : ""}${plural(row.unknown_calls, "call")} Plumbline does not know`) : null),
      h("span", null, row.claims.length ? together(row.claims).map(claim) : h("span", { class: "quiet" }, "None")),
      h("span", null, h("strong", null, row.status_label), row.decision ? h("span", { class: "quiet block" }, `${row.decision.label} for version ${row.decision.version}, `, day(row.decision.at)) : h("span", { class: "quiet block" }, "No decision yet"))),
    toolMore(row)));
}

/** Claims with the same result on one line: Only reads data, does not use the network: the code agrees. */
function together(claims) {
  const groups = Map.groupBy ? Map.groupBy(claims, (item) => item.result) : claims.reduce((map, item) => map.set(item.result, [...(map.get(item.result) ?? []), item]), new Map());
  return [...groups.values()].map((items) => ({ ...items[0], text: items.map((item, place) => (place ? item.text[0].toLowerCase() + item.text.slice(1) : item.text)).join(", ") }));
}

const meter = (side) => reach(side).firstChild;

const paths = (rows) => h("ul", { class: "path-list" }, rows.map((side) => h("li", null, action(side), reach(side),
  side.limit ? h("p", { class: "extra" }, rich(side.limit)) : null,
  targets(side),
  side.checks.map((item) => h("p", { class: "extra" }, check(item))),
  where(side))));

function toolMore(row) {
  return h("div", { class: "tool-more" },
    row.decision?.reason ? h("p", null, h("span", { class: "quiet" }, "Reason given: "), h("bdi", null, row.decision.reason)) : null,
    h("div", { class: "columns" },
      h("section", null, h("h3", null, "What it reaches"),
        row.paths.length ? paths(row.paths) : h("p", { class: "quiet" }, "No file, command or network operation found in the code Plumbline could follow."), more(row.more_paths, "more path")),
      h("section", null, h("h3", null, "Checks in its code"), row.checks.length ? h("ul", { class: "check-list" }, row.checks.map((item) => h("li", null, check(item)))) : h("p", { class: "quiet" }, "None found."), more(row.more_checks, "more check"),
        row.not_followed.length ? [h("h3", null, "What Plumbline could not follow"), h("ul", { class: "plain" }, row.not_followed.map(notFollowed))] : null,
        h("h3", null, "Its own description"), h("blockquote", { class: "from-server" }, h("bdi", null, row.description || "No description")))));
}

function startup(data) {
  if (!data.startup.length && !data.unreadable.length && !data.unread.length) return null;
  return h("section", { class: "sheet startup", "data-key": "startup" },
    data.startup.length ? [h("h2", null, "Runs when the server starts, before any tool"), paths(data.startup)] : null,
    data.unreadable.length ? [h("h2", null, "Files that could not be read"), h("ul", { class: "plain" }, data.unreadable.map((text) => h("li", null, code(text)))), more(data.more_unreadable, "more file")] : null,
    data.unread.length ? [h("h2", null, "Files that can run but are not code Plumbline can read"), h("ul", { class: "plain" }, data.unread.map((text) => h("li", null, code(text)))), more(data.more_unread, "more file")] : null);
}

// ---------------------------------------------------------------- activity

const DECISION_ICON = { ALLOW: "approved", REVIEW: "review", BLOCK: "blocked" };

export function activity(data) {
  const filtered = Object.keys(data.filters).length > 0;
  if (!data.looked_at) {
    return page("activity", empty("No activity yet", h("p", null, "Calls appear here when a client talks to a server through the proxy. A scan alone does not create any."), h("p", null, code("plumbline run --server-id NAME -- COMMAND"))));
  }
  return page("activity",
    lead("Activity", "What went through the proxy, newest first. Arguments are only logged by name, type and size."),
    filters(data, filtered),
    h("div", { class: "facts", "data-key": "facts" }, tile("Tool calls", number(data.calls.total)), tile("Allowed", number(data.calls.allowed)), tile("Stopped", number(data.calls.stopped)), tile("Held", number(data.calls.held)), latency(data.latency)),
    h("section", { class: "sheet events", "data-key": "events", "aria-labelledby": "events" },
      h("div", { class: "sheet-head" }, h("h2", { id: "events" }, data.matching > data.events.length ? `Newest ${number(data.events.length)} of ${number(data.matching)} events` : plural(data.matching, "event")),
        data.at_limit ? h("p", { class: "quiet" }, `Looks at the newest ${number(data.looked_at)} events.`) : null),
      data.events.length ? eventTable(data) : h("p", { class: "quiet pad" }, "No event matches these filters. ", h("a", { href: link("activity") }, "Clear the filters")),
      data.matching > data.events.length ? h("p", { class: "pad" }, h("button", { type: "button", class: "button button-line", "data-action": "older" }, "Show more")) : null),
    data.sessions.length ? sessions(data) : null);
}

const tile = (label, value, note) => h("div", { class: "tile" }, h("p", { class: "tile-label" }, label), h("p", { class: "tile-value" }, value), note ? h("p", { class: "quiet" }, note) : null);

function filters(data, filtered) {
  const names = { server: "Server", tool: "Tool", decision: "Decision", reason: "Reason" };
  return h("form", { class: "filters", "data-key": "filters", "aria-label": "Filters" },
    Object.entries(names).map(([key, label]) => h("label", { class: "field" }, h("span", null, label),
      h("select", { name: key, "data-filter": key, "data-value": data.filters[key] ?? "" }, h("option", { value: "" }, "All"), data.options[key].map((item) => h("option", { value: item.value }, item.label))))),
    data.filters.session ? h("p", { class: "field" }, h("span", null, "Session"), h("span", { class: "chip" }, "One session only")) : null,
    filtered ? h("a", { class: "button button-plain", href: link("activity") }, "Clear") : null);
}

const ms = (value) => `${value < 10 ? value.toFixed(2) : value.toFixed(0)} ms`;

function latency(data) {
  if (!data.count) return tile("Time added per call", "–", "Not measured");
  const most = Math.max(...data.bins.map((bin) => bin.count));
  const name = (bin) => (bin.to === null ? `${bin.from} ms or more` : bin.from === 0 ? `under ${bin.to} ms` : `${bin.from} to ${bin.to} ms`);
  return h("figure", { class: "tile tile-wide" },
    h("div", null, h("p", { class: "tile-label" }, "Time added per call"), h("p", { class: "tile-value" }, ms(data.median)), h("p", { class: "quiet" }, `Median. 95% of calls: ${ms(data.p95)} or less.`)),
    h("div", { class: "histogram", role: "img", "aria-label": `Time added, ${plural(data.count, "call")}: ${data.bins.filter((bin) => bin.count).map((bin) => `${name(bin)}: ${bin.count}`).join(", ")}` },
      data.bins.map((bin) => h("span", { title: `${name(bin)}: ${plural(bin.count, "call")}`, "data-empty": !bin.count }, h("i", { vars: { "--share": most ? bin.count / most : 0 } }), h("b", null, bin.from))),
      h("small", null, "ms")));
}

function eventTable(data) {
  return h("div", { class: "scroll", tabindex: "0", role: "region", "aria-labelledby": "events" }, h("table", null,
    h("thead", null, h("tr", null, ["Time", "Tool", "What happened", "Decision", "Why", "Time added"].map((name) => h("th", { scope: "col", class: name === "Time added" ? "num" : null }, name)))),
    h("tbody", null, data.events.map((event) => h("tr", { "data-key": event.key, "data-decision": event.decision },
      h("td", { class: "nowrap" }, clock(event.at), h("span", { class: "quiet block" }, day(event.at))),
      h("td", null, event.tool_label ? h("bdi", { class: "tool-name" }, event.tool_label) : null, h("span", { class: "quiet block" }, h("bdi", null, event.server_label), event.version === null ? "" : `, version ${event.version}`)),
      h("td", null, event.what, event.details.length ? h("details", { class: "more" }, h("summary", null, "Details"), h("dl", { class: "arguments" }, event.details.map(([name, value]) => [h("dt", null, code(name)), h("dd", null, h("bdi", null, value))]))) : null),
      h("td", null, h("span", { class: "tag", "data-decision": event.decision }, icon(DECISION_ICON[event.decision]), event.decision_label), event.outcome ? h("span", { class: "quiet block" }, event.outcome) : null, event.unasked ? h("span", { class: "quiet block" }, "without asking") : null),
      h("td", null, h("ul", { class: "plain" }, event.reasons.map((text) => h("li", null, rich(text))))),
      h("td", { class: "num" }, event.waited ? h("span", { class: "quiet" }, `waited ${event.ms < 1000 ? "under 1" : Math.round(event.ms / 1000)} s`) : event.ms ? ms(event.ms) : "–"))))));
}

function sessions(data) {
  return h("section", { class: "sheet sessions", "data-key": "sessions", "aria-labelledby": "sessions" },
    h("div", { class: "sheet-head" }, h("h2", { id: "sessions" }, "Sessions"), h("p", { class: "quiet" }, "One session is one run of the proxy.")),
    h("div", { class: "scroll", tabindex: "0", role: "region", "aria-labelledby": "sessions" }, h("table", null,
      h("thead", null, h("tr", null, ["Started", "Server", "Calls", "Allowed", "Not allowed", ""].map((name) => h("th", { scope: "col", class: /Calls|llowed/.test(name) ? "num" : null }, name || h("span", { class: "sr" }, "Filter"))))),
      h("tbody", null, data.sessions.map((row) => h("tr", { "data-key": row.id, "aria-current": data.filters.session === row.id ? "true" : null },
        h("td", { class: "nowrap" }, moment(row.started)), h("td", null, h("bdi", null, row.server_label)),
        h("td", { class: "num" }, number(row.calls)), h("td", { class: "num" }, number(row.allowed)), h("td", { class: "num" }, number(row.stopped)),
        h("td", null, h("a", { href: link("activity", { session: row.id }) }, "Show its events"))))))));
}

// ---------------------------------------------------------------- results

export function results(data) {
  if (!data.reports.length) {
    return page("results", empty("No results yet", h("p", null, "Evaluation reports appear here once there are JSON files in the folder ", code(data.folder), " where the dashboard was started.")));
  }
  return page("results",
    lead("Results", "Numbers from the evaluation reports, exactly as they stand in the files."),
    data.reports.map(report), more(data.left_out, "more file"));
}

function report(item) {
  return h("section", { class: "sheet report", "data-key": item.file },
    h("div", { class: "sheet-head" }, h("h2", null, item.title), h("p", { class: "quiet" }, code(item.file), " written ", moment(item.written_at))),
    item.question ? h("p", { class: "report-question" }, item.question) : null,
    item.problem ? h("p", { class: "callout", "data-tone": "ask" }, icon("review"), item.problem) : null,
    item.status.length ? h("div", { class: "callout", "data-tone": "ask" }, icon("review"), h("div", null, item.status.map((text) => h("p", null, text)))) : null,
    item.chart ? bars(item.chart) : null,
    item.reading ? h("div", { class: "report-notes" }, h("h3", null, "How to read this"), h("p", null, item.reading)) : null,
    item.facts.length ? h("dl", { class: "report-facts" }, item.facts.map(([name, value]) => h("div", null, h("dt", null, name), h("dd", null, cell(value))))) : null,
    tables(item),
    item.notes.map((note) => h("div", { class: "report-notes" }, h("h3", null, note.title), h("ul", null, note.lines.map((line) => h("li", null, line))))),
    item.technical.length ? h("details", { class: "report-technical", "data-key": "technical" }, h("summary", null, "How this was made"), h("dl", { class: "arguments" }, item.technical.map(([name, value]) => [h("dt", null, name), h("dd", null, value.text)]))) : null);
}

function tables(item) {
  if (!item.tables.length) return null;
  const list = h("div", { class: "report-tables" }, item.tables.map((table, place) => h("details", { "data-key": `${place} ${table.title}`, open: table.open },
    h("summary", null, table.title || "Table", h("span", { class: "quiet" }, ` ${plural(table.total, "row")}`)), grid(table), more(table.left_out, "more row"))),
    item.more_tables ? h("p", { class: "quiet pad" }, `${plural(item.more_tables, "more table")} in the file.`) : null);
  return item.chart && item.tables.length > 4 ? h("details", { class: "report-all", "data-key": "all" }, h("summary", null, `All numbers, ${plural(item.tables.length, "table")}`), list) : list;
}

/** One row per method, one column of bars per measure, all from 0 to 100%. Plumbline stands out, the others are there to compare with. */
function bars(chart) {
  const goal = (measure) => (measure.better === "more" ? "more is better" : "less is better");
  return h("div", { class: "bars", role: "table", "aria-label": "Methods compared", vars: { "--measures": chart.measures.length } },
    h("div", { class: "bars-row bars-head", role: "row" }, h("span", { role: "columnheader" }, "Method"),
      chart.measures.map((measure) => h("span", { role: "columnheader" }, h("strong", null, measure.title), h("span", { class: "quiet block" }, goal(measure), measure.target_text ? `; ${measure.target_text}` : null)))),
    chart.rows.map((row) => h("div", { class: "bars-row", role: "row", "data-main": row.main }, h("span", { role: "rowheader" }, row.name),
      row.cells.map((item, place) => h("span", { role: "cell", class: "bars-cell", "data-title": chart.measures[place].title }, bar(item, chart.measures[place].target), h("span", null, h("strong", null, item.percent ?? "–"), h("span", { class: "quiet" }, ` ${item.text}`), item.interval ? h("span", { class: "quiet block" }, item.interval) : null))))),
    h("p", { class: "quiet small" }, "A thin line shows the 95% interval.", chart.measures.some((measure) => measure.target !== null) ? " A dashed line shows the target set in the plan." : null));
}

function bar(item, target = null) {
  return h("span", { class: "rate-bar", "aria-hidden": "true", vars: { "--rate": item.rate ?? 0, "--low": item.low ?? 0, "--high": item.high ?? 0, "--target": target ?? 0 } },
    h("i"), item.low === undefined ? null : h("b"), target === null ? null : h("u"));
}

function grid(table) {
  return h("div", { class: "scroll", tabindex: "0", role: "region", "aria-label": table.title || "Table" }, h("table", null,
    table.columns.some(Boolean) ? h("thead", null, h("tr", null, table.columns.map((name, column) => h("th", { scope: "col", class: table.rows.some((row) => row[column]?.number) ? "num" : null }, name)))) : null,
    h("tbody", null, table.rows.map((row) => h("tr", null, row.map((item, column) => h(column ? "td" : "th", { scope: column ? null : "row", class: item.number ? "num" : null }, cell(item))))))));
}

/** A rate shows its share, its count and its interval. */
function cell(item) {
  if (item.rate === undefined) return h("span", { class: item.empty ? "quiet" : null }, item.text);
  return h("span", { class: "rate", title: item.interval ? `95% interval${item.over ? ` over ${item.over}` : ""}: ${item.interval}` : null }, bar(item),
    h("span", null, h("strong", null, item.percent), item.text ? h("span", { class: "quiet" }, ` ${item.text}`) : null, item.interval ? h("span", { class: "quiet block" }, item.interval) : null));
}
