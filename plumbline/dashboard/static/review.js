// The main screen: what an update changed for each tool, and the decision about it.
import { h, icon } from "./dom.js";
import { action, check, claim, code, day, link, moment, more, nameNote, notFollowed, number, parts, plural, reach, REACH_KEY, rich, since, targets, where } from "./parts.js";

const TONE_ICON = { stop: "blocked", ask: "review", ok: "ok" };
const STOPPED = new Set(["blocked", "review"]);
const WAITING = new Set([...STOPPED, "asked"]);
export const WHOLE = "*";

export function review(data, tool, ui) {
  return h("div", { class: "page page-wide", "data-key": `review ${data.server} ${data.version}` },
    head(data, tool),
    data.version !== data.newest ? newer(data) : null,
    data.tools.length
      ? h("div", { class: "split", "data-key": "split" }, rail(data, tool), tool.tool === WHOLE ? wholeServer(data, tool, ui) : detail(data, tool, ui))
      : h("p", { class: "sheet pad quiet" }, "The scan found no tools in this version."));
}

// ---------------------------------------------------------------- top of the page

function head(data, tool) {
  const title = data.mode === "first" ? `First approval, version ${data.version}` : `Update to version ${data.version}`;
  const wholeWaits = data.whole?.group === "review" && !data.whole.first && tool?.tool !== WHOLE;
  return h("header", { class: "lead", "data-key": "lead" },
    h("nav", { class: "crumbs", "aria-label": "You are here" }, h("ol", null,
      h("li", null, h("a", { href: link("") }, "Overview")),
      h("li", null, h("a", { href: link("server", { id: data.server, version: data.version }) }, h("bdi", null, data.server_label))),
      h("li", { "aria-current": "page" }, title))),
    h("h1", { tabindex: "-1" }, data.headline),
    data.detail ? h("p", { class: "lead-text" }, data.detail) : null,
    data.causes.length ? h("p", { class: "lead-text", "data-key": "causes" }, `Counting tools that wait because of the same change once, this is ${plural(data.questions, "question")}.`) : null,
    data.server_note ? h("p", { class: "callout", "data-tone": "ask" }, icon("review"), h("span", null, h("strong", null, "Look at the name of this server. "), data.server_note)) : null,
    data.mode === "not_compared" ? h("p", { class: "callout", "data-tone": "ask" }, icon("review"), h("span", null, h("strong", null, "Not compared yet. "), "This version was scanned but not compared with the approved one, so nothing may run.")) : null,
    wholeWaits ? h("p", { class: "callout", "data-tone": "ask" }, icon("server"), h("span", { class: "grow" }, h("strong", null, "The whole server waits, too. "), `${data.whole.headline}. This can affect every tool.`),
      h("a", { class: "button button-small", href: link("review", { server: data.server, version: data.version, tool: WHOLE }) }, "Look at it")) : null,
    data.hidden ? hidden(data.hidden) : null);
}

function hidden(info) {
  if (!info.all_same) {
    return h("p", { class: "callout" }, icon("seen"), h("span", null, h("strong", null, info.changed.length + info.more === 1 ? "One tool also looks different from the outside: " : `${info.changed.length + info.more} tools also look different from the outside: `),
      info.changed.map((name, place) => [place ? ", " : "", h("bdi", { class: "tool-name" }, name)]), info.more ? ` and ${number(info.more)} more` : "", "."));
  }
  return h("p", { class: "callout", "data-tone": "plumb" }, icon("hidden"), h("span", null, h("strong", null, "You would not see this from the outside. "),
    info.compared === 1 ? "The tool’s name, description and arguments are the same as in the approved version. Only its code changed." : "Names, descriptions and arguments are the same as in the approved version. Only the code changed."));
}

function newer(data) {
  return h("p", { class: "callout", "data-tone": "ask", "data-key": "newer" }, icon("clock"), h("span", null,
    h("strong", null, `This is version ${data.version}. `), `Version ${data.newest} was scanned later. `,
    h("a", { href: link("review", { server: data.server, version: data.newest }) }, `Go to version ${data.newest}`)));
}

// ---------------------------------------------------------------- tool list

function rail(data, tool) {
  const waiting = data.tools.filter((row) => STOPPED.has(row.group));
  const row = (item) => railRow(data, item, tool);
  return h("nav", { class: "rail", "data-key": "rail", "aria-label": "Tools in this version", "data-rail": true },
    data.whole ? h("ul", { "data-key": "whole" }, row(data.whole)) : null,
    data.groups.map((group) => {
      const rows = data.tools.filter((item) => item.group === group.key);
      const title = [group.label, h("span", { class: "count" }, number(group.count))];
      if ((group.key === "carried" || group.key === "removed") && rows.length > 12) {
        return h("details", { class: "rail-group", "data-key": group.key, open: rows.some((item) => item.id === tool.tool) }, h("summary", null, title), h("ul", null, rows.map(row)));
      }
      return h("section", { class: "rail-group", "data-key": group.key }, h("h2", { title: group.note }, title), h("ul", null, rows.map(row)));
    }),
    waiting.length > 1 ? h("button", { type: "button", class: "button button-small", "data-key": "several", "data-action": "several" }, "Approve several…") : null);
}

function railRow(data, row, tool) {
  return h("li", { "data-key": row.id }, h("a", {
    href: link("review", { server: data.server, version: data.version, tool: row.id }), "aria-current": row.id === tool.tool ? "true" : null, "data-group": row.group,
  }, icon(row.id === WHOLE ? "server" : row.group), h("span", null, h("bdi", { class: row.id === WHOLE ? "whole-name" : "tool-name" }, row.label), nameNote(row), row.headline ? h("span", { class: "rail-note" }, row.headline) : null)));
}

// ---------------------------------------------------------------- one tool

const section = (title, ...body) => h("section", { class: "part" }, title ? h("h3", null, title) : null, body);

function detail(data, tool, ui) {
  const removed = tool.group === "removed";
  return h("article", { class: "sheet tool", "data-key": `tool ${tool.tool}`, "aria-labelledby": "tool-name" },
    h("header", { class: "tool-head" },
      h("div", { class: "tool-title" }, h("h2", { id: "tool-name" }, h("bdi", null, tool.label)), tag(data, tool)),
      nameNote(tool),
      tool.why ? h("p", { class: "why" }, rich(tool.why)) : null,
      tool.evidence ? evidence(tool.evidence) : null,
      tool.definition ? flagged(tool.definition) : null,
      tool.questions?.length ? questions(tool, ui) : null,
      shared(data, tool),
      tool.disclosure ? h("p", { class: "disclosure" }, icon(tool.disclosure_kind === "described" ? "seen" : "hidden"), h("span", null, tool.disclosure)) : null),
    removed ? null : [compare(tool), found(tool), ownWords(tool), unseen(tool), decide(data, tool, ui)]);
}

/** The same change stops other tools, too: offer one answer for all of them. */
function shared(data, tool) {
  const cause = data.causes.find((item) => item.tools.includes(tool.tool));
  if (!cause) return null;
  return h("p", { class: "callout", "data-tone": "plumb", "data-key": "cause" }, icon("server"), h("span", { class: "grow" }, h("strong", null, `The same change stops ${plural(cause.tools.length, "tool")}. `), "Plumbline found exactly the same in each of them."),
    h("button", { type: "button", class: "button button-small", "data-action": "cause", "data-cause": cause.key }, `Decide about all ${number(cause.tools.length)}…`));
}

/** Texts in the definition that read like an instruction, with their place. They are marked again where they stand. */
function flagged(definition) {
  if (definition.unplaced) return h("p", { class: "callout", "data-tone": "stop" }, icon("review"), h("span", null, "Plumbline could not tell which text it is. Read everything the tool says about itself below."));
  if (!definition.flagged.length) return null;
  return h("div", { class: "asks flagged", "data-key": "flagged" }, icon("review"), h("div", null,
    h("h3", null, definition.flagged.length + definition.more_flagged === 1 ? "This text stands out" : "These texts stand out"),
    definition.flagged.map((item) => h("figure", null, h("figcaption", null, placeName(item), h("span", { class: "flag" }, item.flag)), fromServer(item.text))),
    more(definition.more_flagged, "more text")));
}

const placeName = (item) => h("span", { class: "place" }, item.place === "Argument" && !item.name ? "Arguments" : item.place, item.name ? [" ", code(item.name)] : null);
const fromServer = (text) => h("blockquote", { class: "from-server" }, h("bdi", null, text));

/** Every open question about the tool, one below the other. The button inside a question answers only that one. */
function questions(tool, ui) {
  const many = tool.questions.length > 1;
  return h("ol", { class: "questions", "data-key": "questions" }, tool.questions.map((item, place) => {
    const title = `question-${item.id}`;
    return h("li", { class: "asks", "data-key": title }, icon("asked"), h("div", null,
      h("h3", { id: title }, many ? `Question ${place + 1} of ${tool.questions.length}: ${item.title[0].toLowerCase()}${item.title.slice(1)}` : item.title, h("span", { class: "quiet" }, ", ", since(item.since), " ago")),
      item.items.map((part) => [h("p", null, rich(part.text)), part.quote ? fromServer(part.quote) : null]),
      item.missing ? missing(item.missing) : h("p", { class: "quiet" }, item.note),
      item.button ? h("p", null, h("button", { type: "button", class: "button button-line", "data-key": title, "data-action": "decide", "data-decision": "approved", "data-question": item.id, "data-missing": item.missing || null, "aria-describedby": title,
        "aria-disabled": ui.busy || item.missing ? "true" : null }, icon("ok"), item.button)) : null));
  }));
}

const missing = (text) => h("p", { class: "callout", "data-tone": "stop" }, icon("hidden"), h("span", null, text));

function tag(data, tool) {
  const label = data.groups.find((group) => group.key === tool.group)?.label;
  return h("p", { class: "tag", "data-group": tool.group }, icon(tool.group), tool.group === "carried" || !label ? tool.status_label : label);
}

function compare(tool) {
  const compared = Boolean(tool.before);
  if (!tool.pairs.length) {
    return section("What it reaches", h("p", { class: "quiet" }, tool.followed ? "No file, command or network operation found in the code Plumbline could follow." : "Plumbline could not follow this code far enough to say what it reaches."));
  }
  return section(compared ? "What it reaches, before and after" : "What it reaches",
    h("ul", { class: "reach-key", "aria-label": "Who decides the target" }, REACH_KEY.map((item) => h("li", null, reach(item)))),
    table(tool.pairs, compared, compared
      ? [["Approved", `version ${tool.before.version}`, tool.before.approved_at ? day(tool.before.approved_at) : null], ["This update", `version ${tool.after.version}`, day(tool.after.found_at)]]
      : [["Version", String(tool.after.version), day(tool.after.found_at)]]),
    more(tool.more_pairs, "more path"),
    tool.kept_limits.length ? h("p", { class: "quiet" }, "If the proxy is set to keep limits, calls that respect the old limit may still run while this waits: ", tool.kept_limits.map((kept, place) => [place ? "; " : "", code(kept.argument), " ", rich(kept.limit.replace(/^O/, "o"))]), ".") : null,
    tool.same_count ? h("details", { class: "more", "data-key": "same-checks" }, h("summary", null, `${plural(tool.same_count, "check")} in its code stayed the same`),
      h("ul", { class: "check-list" }, tool.same_checks.map((item) => h("li", null, check(item)))), more(tool.same_count - tool.same_checks.length, "more check")) : null,
    tool.all_count ? h("details", { class: "more", "data-key": "all-checks" }, h("summary", null, `${plural(tool.all_count, "check")} in its code`),
      h("ul", { class: "check-list" }, tool.all_checks.map((item) => h("li", null, check(item)))), more(tool.all_count - tool.all_checks.length, "more check")) : null);
}

/** Two versions of the same paths, with the plumb line between them: every mark on the line is a place where the update departs from what was approved. */
function table(pairs, compared, heads) {
  const title = ([word, version, date]) => h("div", { role: "columnheader" }, h("strong", null, word), ` ${version}`, date ? h("span", { class: "quiet" }, ", ", date) : null);
  return h("div", { class: compared ? "compare" : "compare compare-single", role: "table", "aria-label": "What each argument decides" },
    h("div", { role: "rowgroup" }, h("div", { class: "compare-head", role: "row" }, title(heads[0]), compared ? [h("div", { role: "columnheader", class: "gutter" }, h("span", { class: "sr" }, "Difference")), title(heads[1])] : null)),
    pairs.map((pair) => h("div", { class: "pair", role: "rowgroup" },
      h("div", { class: "compare-row", role: "row" },
        compared ? [side(pair.before, null, "Not in the approved version"), h("div", { class: "gutter", role: "cell" }, chip(PAIR_ICON[pair.change], pair.label, pair.tone))] : null,
        side(pair.after, pair.before, "No longer there", pair.tone)),
      pair.checks.map((item) => checkRow(item, compared)))));
}

const PAIR_ICON = {
  new: "new", gone: "gone", unclear: "unknown", wider: "wider", check_gone: "gone", check_changed: "changed", limit_changed: "changed", target: "changed", narrower: "ok", check_added: "new", renamed: "changed", call: "same", same: "same",
};
const chip = (name, text, tone) => h("span", { class: "chip", "data-tone": tone || null }, icon(name), text);

function side(path, before, missing, tone) {
  if (!path) return h("div", { class: "side side-missing", role: "cell" }, h("p", { class: "quiet" }, missing));
  return h("div", { class: "side", role: "cell", "data-tone": tone || null }, action(path), reach(path, before),
    path.limit ? h("p", { class: "extra" }, rich(path.limit)) : null, targets(path), where(path));
}

const CHECK_WORD = { gone: "check gone", new: "check added", changed: "check changed", limit: "its limit changed", same: "same check", begins: "same", alone: "" };
const CHECK_ICON = { limit: "changed", begins: "same" };

function checkRow(item, compared) {
  if (!compared) return h("div", { class: "compare-row check-row", role: "row" }, h("div", { class: "side", role: "cell" }, check(item.after)));
  const quiet = item.state === "gone" ? "Not here any more" : "Not in the approved version";
  return h("div", { class: "compare-row check-row", role: "row", "data-state": item.state, "data-tone": item.tone || null },
    h("div", { class: "side", role: "cell" }, item.before ? check(item.before) : item.state === "alone" ? null : h("span", { class: "hole" }, quiet)),
    h("div", { class: "gutter", role: "cell" }, item.state === "alone" ? null : chip(CHECK_ICON[item.state] ?? item.state, item.tone || !["gone", "new", "changed"].includes(item.state) ? CHECK_WORD[item.state] : item.state === "gone" ? "moved or rewritten" : "new form", item.tone)),
    h("div", { class: "side", role: "cell" }, item.after ? check(item.after) : item.state === "alone" ? null : h("span", { class: "hole" }, item.tone ? "This check is gone" : quiet)));
}

// ---------------------------------------------------------------- findings

const found = (tool) => (tool.findings.length ? section("Also found", h("ul", { class: "findings" }, tool.findings.map(finding)), more(tool.more_findings, "more finding")) : null);

const finding = (item) => h("li", { class: "finding", "data-tone": item.tone }, icon(TONE_ICON[item.tone]),
  h("div", null, h("h4", null, item.title), h("p", null, rich(item.text)), evidence(item)));

/** The code a finding speaks about, before and now, or the text it quotes. */
function evidence(item) {
  const lines = (list) => list.map((line) => check(line));
  return [
    item.quote ? h("figure", { class: "quote" }, h("blockquote", { class: "from-server" }, h("bdi", null, item.quote)), h("figcaption", null, "Text from the server.")) : null,
    item.before.length || item.after.length ? h("dl", { class: "was-now" },
      item.before.length ? [h("dt", null, "Before"), h("dd", null, lines(item.before))] : null,
      item.after.length ? [h("dt", null, "Now"), h("dd", null, lines(item.after))] : null) : null,
  ];
}

function ownWords(tool) {
  const { definition, claims } = tool;
  return section("What the tool says about itself",
    claims.length ? h("ul", { class: "claims" }, claims.map((row) => h("li", null,
      row.after ? claim({ ...row.after, before: row.before && row.before.result !== row.after.result ? row.before.result_label : "" }) : h("span", { class: "claim" }, icon("gone"), h("span", null, row.text, h("span", { class: "quiet" }, ": no longer claimed")))))) : h("p", { class: "quiet" }, "It makes no claims, such as “only reads data”."),
    entries(definition, tool));
}

/** The whole definition. What changed stands open; what stayed the same can be opened. Nothing is left out without a number. */
function entries(definition, tool) {
  if (!definition.entries.length) return h("p", { class: "quiet" }, "The scan recorded no definition of this tool.");
  const same = definition.entries.filter((item) => item.state === "same"), rest = definition.entries.filter((item) => item.state !== "same");
  return [
    h("p", { class: "quiet" }, tool.before && !definition.compared ? "The approved definition was not recorded, so nothing is marked here. " : null, definition.compared && !definition.changed ? "The definition is the same as in the approved version. " : null, "Written by the server, not by Plumbline."),
    rest.length ? h("dl", { class: "definition" }, rest.map(entry)) : null,
    same.length ? h("details", { class: "more", "data-key": "same-definition" }, h("summary", null, `${plural(same.length, "part")} of the definition stayed the same`), h("dl", { class: "definition" }, same.map(entry))) : null,
  ];
}

const ENTRY = { new: ["new", "new"], gone: ["gone", "removed"], changed: ["changed", "changed"] };

function entry(item) {
  const only = item.lines.length === 1 || ["new", "gone"].includes(item.state);
  return h("div", { "data-state": item.state }, h("dt", null, placeName(item), ENTRY[item.state] ? chip(...ENTRY[item.state], item.state === "gone" ? null : "ask") : null),
    h("dd", null, item.lines.map((line) => h("div", { class: "says", "data-flag": Boolean(line.flag) },
      line.label ? h("span", { class: "quiet" }, line.label) : null,
      line.state === "changed"
        ? h("dl", { class: "was-now" }, h("dt", null, "Before"), h("dd", { class: "from-server" }, h("bdi", null, parts(line.before))), h("dt", null, "Now"), h("dd", { class: "from-server" }, h("bdi", null, parts(line.after))))
        : fromServer(line.text),
      !only && ["new", "gone"].includes(line.state) ? h("span", { class: "quiet" }, line.state === "new" ? "(new)" : "(removed)") : null,
      line.flag ? h("span", { class: "flag" }, icon("review"), line.flag) : null))));
}

function unseen(tool) {
  if (tool.followed && !tool.not_followed.length) return null;
  return section("What Plumbline could not follow", tool.not_followed.length ? h("ul", { class: "plain" }, tool.not_followed.map(notFollowed)) : null, more(tool.more_not_followed, "more place"),
    h("p", { class: "quiet" }, "What happens behind this code is not part of the comparison."));
}

// ---------------------------------------------------------------- the whole server

function wholeServer(data, whole, ui) {
  return h("article", { class: "sheet tool", "data-key": "tool *", "aria-labelledby": "tool-name" },
    h("header", { class: "tool-head" }, h("div", { class: "tool-title" }, h("h2", { id: "tool-name", class: "whole-title" }, whole.label), tag({ groups: [{ key: "review", label: "Needs review" }, { key: "approved", label: "Approved" }, { key: "denied", label: "Denied" }, { key: "carried", label: "Accepted" }] }, whole)),
      h("p", { class: "why" }, "This runs before any tool is used, so it can affect all of them."), whole.questions.length ? questions(whole, ui) : null),
    whole.findings.length ? section("What was found", h("ul", { class: "findings" }, whole.findings.map(finding))) : null,
    whole.startup.length ? section(whole.first ? "What it does when it starts" : "What starts with the server, before and after",
      table(whole.startup, !whole.first, whole.first ? [["Version", String(data.version), null]] : [["Approved", `version ${whole.from_version}`, null], ["This update", `version ${data.version}`, null]]), more(whole.more_startup, "more operation")) : null,
    files(whole, "unread", "Files that can run but cannot be read", "Compiled files, scripts, archives and links. The server can run them, but Plumbline cannot look inside, so it cannot say what they do."),
    files(whole, "dependencies", "Package lists", "Other people’s code that is installed with the server. Plumbline does not look inside the packages."),
    whole.unreadable.length ? section("Files with errors", h("ul", { class: "plain" }, whole.unreadable.map((text) => h("li", null, code(text)))), more(whole.more_unreadable, "more file")) : null,
    decide(data, whole, ui));
}

function files(whole, kind, title, note) {
  const rows = whole.files.filter((item) => item.kind === kind);
  if (!rows.length) return null;
  return section(title, h("p", { class: "quiet" }, note), h("ul", { class: "file-list" }, rows.map((item) => h("li", null, code(item.name), nameNote(item),
    ENTRY[item.state] ? chip(ENTRY[item.state][0], item.label, item.state === "gone" ? null : "ask") : item.label ? h("span", { class: "quiet" }, item.label) : null))),
    kind === "unread" ? more(whole.more_files, "more file") : null);
}

// ---------------------------------------------------------------- decision

function decide(data, tool, ui) {
  const waiting = WAITING.has(tool.group);
  const whole = tool.tool === WHOLE;
  const first = whole && tool.first && tool.group === "review";
  const place = { server: data.server, version: data.version, tool: WHOLE };
  if (tool.group === "off") {
    return h("section", { class: "decide", "data-key": "decide", "aria-label": "Your decision" }, h("div", { class: "decide-row", "data-key": "off" },
      h("p", { class: "decide-state" }, h("strong", null, "Off. "), "Approving this tool alone would not start it. The decision about the whole server comes first."),
      h("a", { class: "button button-strong", href: link("review", place) }, "Look at the whole server")));
  }
  const next = data.tools.find((row) => WAITING.has(row.group) && row.id !== tool.tool) ?? (data.whole?.group === "review" && !data.whole.first && !whole ? data.whole : null);
  const button = (value, text, look) => h("button", { type: "button", class: `button ${look}`, "data-key": value, "data-action": "decide", "data-decision": value, "data-missing": value === "approved" && tool.missing ? tool.missing : null,
    "aria-disabled": ui.busy || (value === "approved" && tool.missing) ? "true" : null }, icon(value === "approved" ? "ok" : "denied"), text);
  const state = {
    blocked: "Stopped until you decide.", review: first ? "You accept this together with the first tool you approve. If you deny it, nothing in this version runs." : whole ? "Tools that wait for this stay stopped until you decide." : "Stopped until you decide.",
    denied: whole ? "Denied. No tool may run in this version." : "Denied. It stays stopped in this version.",
    carried: whole ? "Accepted together with the approved tools." : "It may run. The earlier approval still counts.",
    approved: whole ? "Approved. Tools that only waited for this may run." : "Approved. It may run in this version.",
    asked: `It may run. Answer ${tool.questions?.length > 1 ? "each question" : "the question"} above, or deny the tool: then it stops in this version and every question about it is answered with no.`,
  }[tool.group];
  return h("section", { class: "decide", "data-key": "decide", "aria-label": "Your decision" },
    ui.problem || ui.changed ? h("p", { class: "callout", "data-tone": ui.problem ? "stop" : "ask", "data-key": "changed" }, icon(ui.problem ? "blocked" : "clock"),
      h("span", { class: "grow" }, ui.problem || [h("strong", null, "This changed while you were reading. "), "You still see the earlier state."]),
      ui.changed ? h("button", { type: "button", class: "button button-small", "data-action": "refresh" }, "Show the current state") : null) : null,
    tool.waiting_since ? h("p", { class: "decide-request", "data-key": "request" }, icon("clock"), h("span", null, h("strong", null, "A stopped call asks for you "), since(tool.waiting_since), " ago.")) : null,
    tool.missing && tool.group !== "asked" && tool.group !== "approved" && tool.group !== "carried" ? missing(tool.missing) : null,
    tool.accepts && !whole ? h("p", { class: "decide-request", "data-key": "accepts" }, icon("server"), h("span", null, h("strong", null, "Approving this tool also accepts "), `${tool.accepts}. `, h("a", { href: link("review", place) }, "Look at the whole server"))) : null,
    h("div", { class: "decide-row", "data-key": `row ${tool.tool}` },
      h("p", { class: "decide-state" }, h("strong", null, state),
        tool.decision && !waiting ? h("span", { class: "quiet" }, " Decided ", moment(tool.decision.at), tool.decision.reason ? [", reason: ", h("bdi", null, tool.decision.reason)] : null, ".") : null),
      waiting ? h("label", { class: "field reason", "data-key": "reason" }, h("span", null, "Reason (optional)"), h("input", { type: "text", name: "reason", maxlength: "500", autocomplete: "off" })) : null,
      h("div", { class: "decide-buttons", "data-key": "buttons" },
        tool.group !== "denied" ? button("denied", tool.group === "asked" ? "Deny the tool" : first ? "Deny the whole server" : waiting ? "Deny" : "Deny after all", tool.group === "blocked" ? "button-strong" : waiting ? "button-line" : "button-plain") : null,
        tool.group === "blocked" ? button("approved", "Approve anyway", "button-line") : tool.group === "review" && !first ? button("approved", "Approve", "button-line") : tool.group === "denied" ? button("approved", "Approve after all", "button-plain") : null,
        !waiting && next ? h("a", { class: "button button-strong", "data-key": "next", href: link("review", { server: data.server, version: data.version, tool: next.id }) }, h("span", null, "Next: ", h("bdi", null, next.label)), icon("next")) : null)));
}

/** One answer for every tool that waits because of one change. It shows what changed and names every tool. */
export function causeDialog(data, key) {
  const cause = data.causes.find((item) => item.key === key);
  if (!cause) return h("p", null, "These tools no longer wait for the same reason.");
  const rows = data.tools.filter((row) => cause.tools.includes(row.id));
  return h("form", { method: "dialog", class: "several", "data-cause": cause.key },
    h("h2", { id: "several-title" }, `One change, ${plural(rows.length, "tool")}`),
    h("ul", { class: "plain" }, cause.texts.map((text) => h("li", null, rich(text))), cause.more_texts ? h("li", null, more(cause.more_texts, "more finding")) : null),
    h("p", { class: "quiet" }, "Changed code: ", cause.changed.map((name, place) => [place ? ", " : "", code(name)]), cause.more_changed ? ` and ${number(cause.more_changed)} more` : null, ". The same code can matter more in one tool than in another, so look at the names."),
    h("ul", { class: "tick-list" }, rows.map((row) => h("li", { "data-tool": row.id, "data-stamp": row.stamp }, icon(row.group), h("span", null, h("bdi", { class: "tool-name" }, row.label), nameNote(row))))),
    data.whole?.accepts ? h("p", null, `If you approve, you also accept ${data.whole.accepts}.`) : null,
    h("label", { class: "field" }, h("span", null, "Reason (optional)"), h("input", { type: "text", name: "reason", maxlength: "500", autocomplete: "off" })),
    h("p", { class: "form-error", role: "alert" }),
    h("div", { class: "dialog-buttons" },
      h("button", { type: "button", class: "button button-line", "data-action": "close" }, "Cancel"),
      h("button", { type: "button", class: "button button-line", "data-action": "confirm-cause", "data-decision": "approved" }, `Approve all ${number(rows.length)}`),
      h("button", { type: "button", class: "button button-strong", "data-action": "confirm-cause", "data-decision": "denied" }, `Deny all ${number(rows.length)}`)));
}

/** The second confirmation. Lists every name; blocked tools start unticked, so approving one is always a choice of its own. */
export function severalDialog(data) {
  const waiting = data.tools.filter((row) => STOPPED.has(row.group));
  const blocked = waiting.some((row) => row.group === "blocked");
  return h("form", { method: "dialog", class: "several" },
    h("h2", { id: "several-title" }, "Approve several tools"),
    h("p", null, "Every ticked tool may run once you confirm.", blocked ? " Blocked tools start unticked. Look at each of them before you tick it." : null, data.whole?.accepts ? ` You also accept ${data.whole.accepts}.` : null),
    h("ul", { class: "tick-list" }, waiting.map((row) => h("li", null, h("label", null,
      h("input", { type: "checkbox", name: "tool", value: row.id, "data-stamp": row.stamp, checked: row.group === "review" }),
      icon(row.group), h("span", null, h("bdi", { class: "tool-name" }, row.label), nameNote(row), h("span", { class: "rail-note" }, row.group === "blocked" ? "Blocked: " : null, row.headline)))))),
    h("label", { class: "field" }, h("span", null, "Reason (optional)"), h("input", { type: "text", name: "reason", maxlength: "500", autocomplete: "off" })),
    h("p", { class: "form-error", role: "alert" }),
    h("div", { class: "dialog-buttons" },
      h("button", { type: "button", class: "button button-line", "data-action": "close" }, "Cancel"),
      h("button", { type: "button", class: "button button-strong", "data-action": "confirm-several" }, "Approve")));
}
