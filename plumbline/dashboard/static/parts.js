// Small pieces shared by the views.
import { h, icon } from "./dom.js";

export const link = (view, params = {}) => {
  const query = new URLSearchParams(Object.entries(params).filter(([, value]) => value !== undefined && value !== null && value !== ""));
  return `#/${view}${query.size ? `?${query}` : ""}`;
};

const DATE = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short", year: "numeric" });
const MOMENT = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const CLOCK = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" });
const FULL = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "medium" });

function time(iso, format) {
  const date = new Date(iso ?? NaN);
  return Number.isNaN(date.getTime()) ? h("span", null, "unknown time") : h("time", { datetime: iso, title: FULL.format(date) }, format(date));
}
export const day = (iso) => time(iso, (date) => DATE.format(date));
export const moment = (iso) => time(iso, (date) => MOMENT.format(date));
export const clock = (iso) => time(iso, (date) => CLOCK.format(date));
export const since = (iso) => time(iso, (date) => {
  const seconds = Math.max(0, Math.round((Date.now() - date) / 1000));
  if (seconds < 60) return `${seconds} s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h`;
  return `${Math.floor(seconds / 86400)} days`;
});

export const number = (value) => Number(value).toLocaleString("en");
export const plural = (count, one, many = `${one}s`) => `${number(count)} ${count === 1 ? one : many}`;

export function lead(title, detail, crumbs = []) {
  return h("header", { class: "lead", "data-key": "lead" },
    crumbs.length ? h("nav", { class: "crumbs", "aria-label": "You are here" }, h("ol", null, crumbs.map(([text, href]) => h("li", null, h("a", { href }, text))))) : null,
    h("h1", { tabindex: "-1" }, title),
    detail ? h("p", { class: "lead-text" }, detail) : null);
}

export function empty(title, ...body) {
  return h("div", { class: "empty" }, h("h2", null, title), body);
}

/** Code from a server. bdi keeps right-to-left text from reordering what stands next to it. */
export const code = (...children) => h("code", null, h("bdi", null, children));

/** Plumbline's own sentences put names from the server in backticks; those become code. */
export const rich = (text) => String(text).split(/`([^`]*)`/).map((piece, place) => (place % 2 ? code(piece) : piece));

export const parts = (items) => items.map((item) => (item.changed ? h("mark", null, item.text) : item.text));

/** Three steps of how much the caller decides. A step gained since the approved version stands out. */
export function reach(side, before) {
  const steps = { fixed: 1, limited: 2, open: 3 };
  const now = steps[side.reach], was = before && steps[before.reach];
  const fill = (step) => (now === undefined ? "unknown" : step > now ? "off" : was && step > was ? "gained" : "on");
  return h("p", { class: "reach" },
    h("span", { class: "meter", "aria-hidden": "true" }, [1, 2, 3].map((step) => h("i", { "data-fill": fill(step) }))),
    h("strong", null, side.reach_label), h("span", { class: "quiet" }, side.reach_note));
}

export const REACH_KEY = [
  { reach: "fixed", reach_label: "Fixed", reach_note: "not up to the caller" },
  { reach: "limited", reach_label: "Limited", reach_note: "the caller, within a check" },
  { reach: "open", reach_label: "Open", reach_note: "the caller, freely" },
  { reach: "unknown", reach_label: "Unknown", reach_note: "not clear" },
];

export function check(item) {
  return h("span", { class: "check" }, h("span", { class: "check-label" }, item.label), " ", item.code ? code(item.parts ? parts(item.parts) : item.code) : null);
}

/** A name with hidden or look-alike letters. The page never lets such a name stand alone. */
export const nameNote = (item) => (item.note ? h("span", { class: "name-note" }, icon("review"), item.note) : null);

export const notFollowed = (item) => h("li", null, item.label ? h("span", { class: "quiet" }, `${item.label}: `) : null, code(item.code));

export const more = (count, one) => (count > 0 ? h("p", { class: "quiet" }, `${plural(count, one)} not shown.`) : null);

export function claim(item) {
  return h("span", { class: "claim", "data-result": item.result },
    icon({ verified: "ok", violated: "no", unverifiable: "unknown" }[item.result]), h("span", null, item.text, h("span", { class: "quiet" }, `: ${item.result_label}`), item.before ? h("span", { class: "quiet before" }, ` (before: ${item.before})`) : null));
}

/** What one path does, in words, for example: name decides which file is read. */
export const action = (side) => h("p", { class: "action" }, rich(side.text));

export function where(side) {
  if (!side.call && !side.places.length) return null;
  return h("p", { class: "where" }, side.call ? code(side.call) : null, side.places.length ? `${side.call ? " in " : "In "}${side.places.join(", ")}` : null, side.more_places ? ` and ${side.more_places} more` : null);
}

export function targets(side) {
  if (!side.targets.length) return null;
  return h("p", { class: "extra" }, h("span", { class: "quiet" }, "Target: "), side.targets.map((target, place) => [place ? ", " : "", rich(target)]), side.more_targets ? ` and ${side.more_targets} more` : null);
}
