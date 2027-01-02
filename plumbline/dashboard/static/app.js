// Routing, refreshing and decisions. What the views look like is in views.js and review.js.
import { h, icon, morph } from "./dom.js";
import { clock, empty, link, plural } from "./parts.js";
import { causeDialog, review, severalDialog, WHOLE } from "./review.js";
import { activity, overview, results, server } from "./views.js";

const EVERY = 3000;
const TOKEN = document.querySelector('meta[name="plumbline-token"]').content;
const main = document.getElementById("main");
const dialog = document.getElementById("several");
const words = document.getElementById("words");
const live = document.getElementById("live");
const announcer = document.getElementById("announce");

const ui = { busy: false, changed: false, problem: "", limit: 100 };   // what belongs to this reader, not to the store
let route = { view: "", params: {} };
let shown = null;        // { view, data } on the screen now
let reading = null;      // the tool on the screen, exactly as it was sent
let renew = false;       // show the newest state of that tool, even if it changed
let turn = 0;            // answers that arrive after a newer question are dropped
let timer = 0;
let checkedAt = null;

class Problem extends Error {
  constructor(status, message) {
    super(message || "The dashboard gave no reason.");
    this.status = status;
  }
}

// ---------------------------------------------------------------- talking to the server

const answers = new Map();

async function get(path, params = {}) {
  const url = `/api/${path}?${new URLSearchParams(params)}`;
  const known = answers.get(url);
  const response = await fetch(url, { cache: "no-store", headers: known ? { "If-None-Match": known.tag } : {} });
  if (response.status === 304) return known.data;
  const data = await response.json();
  if (!response.ok) throw new Problem(response.status, data.error);
  answers.delete(url);
  answers.set(url, { tag: response.headers.get("ETag"), data });
  if (answers.size > 40) answers.delete(answers.keys().next().value);
  return data;
}

async function decide(decision, tools, reason, { confirmed = false, question = null, cause = null } = {}) {
  const { server: serverId, version } = shown.data.review;
  const response = await fetch("/api/decide", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Plumbline-Token": TOKEN },
    body: JSON.stringify({ server: serverId, version, decision, tools, reason, confirmed, question, cause }),
  });
  const data = await response.json();
  if (!response.ok) throw new Problem(response.status, data.error);
  return data.saved;
}

// ---------------------------------------------------------------- views

const VIEWS = {
  "": { name: "Overview", load: () => get("overview"), draw: overview, title: (data) => (data.totals.waiting ? `${data.totals.waiting} waiting` : "Overview") },
  server: { name: "Overview", load: (params) => get("server", { server: params.id ?? "", ...(params.version ? { version: params.version } : {}) }), draw: server, title: (data) => data.label },
  review: { name: "Overview", load: loadReview, draw: (data) => review(data.review, data.tool, ui), title: (data) => `${data.review.server_label}, version ${data.review.version}` },
  activity: { name: "Activity", load: (params) => get("activity", { ...params, limit: ui.limit }), draw: activity, title: () => "Activity" },
  results: { name: "Results", load: () => get("results"), draw: results, title: () => "Results" },
};

function readRoute() {
  const [, view, query] = /^#\/([a-z]*)(?:\?(.*))?$/.exec(location.hash) ?? [null, "", ""];
  return { view: view in VIEWS ? view : "", params: Object.fromEntries(new URLSearchParams(query ?? "")) };
}

async function loadReview(params) {
  const place = { server: params.server ?? "", version: params.version ?? "" };
  const data = await get("review", place);
  const whole = data.whole;
  const row = whole && (params.tool === WHOLE || (!params.tool && (whole.group === "denied" || (whole.group === "review" && !whole.first)))) ? whole : data.tools.find((item) => item.id === params.tool) ?? data.tools[0];
  if (!row) return { review: data, tool: null };
  const same = reading && reading.server === data.server && reading.version === data.version && reading.tool.tool === row.id;
  if (same && !renew && reading.tool.stamp !== row.stamp) {
    ui.changed = true;       // never swap the evidence under someone who is reading it
    return { review: data, tool: reading.tool };
  }
  const tool = row.id === WHOLE ? { ...whole, tool: WHOLE } : await get("tool", { ...place, tool: row.id });
  return { review: data, tool, fresh: true };
}

async function load(arrived = false) {
  const mine = ++turn;
  const asked = route;
  const view = VIEWS[asked.view];
  try {
    const data = await view.load(asked.params);
    if (mine !== turn) return;
    if (data.fresh) {
      reading = { server: data.review.server, version: data.review.version, tool: data.tool };
      ui.changed = false;
      renew = false;
      if (!asked.params.tool) {      // a decision reorders the list; the address keeps this tool on the screen
        asked.params.tool = data.tool.tool;
        history.replaceState(null, "", link("review", asked.params));
      }
    }
    const same = shown?.view === asked.view && shown.data === data && main.firstElementChild.dataset.key !== "problem";
    shown = { view: asked.view, data };
    checkedAt = new Date().toISOString();
    connection(true);
    if (!same || asked.view === "") draw(view.draw(data));      // the overview shows how long calls have been waiting
    document.title = `${view.title(data)} · Plumbline`;
  } catch (error) {
    if (mine !== turn) return;
    if (error instanceof Problem) {
      connection(true);
      if (arrived || !shown) draw(h("div", { class: "page", "data-key": "problem" }, empty("This page cannot be shown", h("p", null, error.message), h("p", null, h("a", { href: link("") }, "Go to the overview")))));
      else connection(false, error.message);
    } else {
      connection(false, "The dashboard server does not answer.");
      if (arrived || !shown) draw(h("div", { class: "page", "data-key": "problem" }, empty("No connection", h("p", null, "The dashboard server does not answer. Is it still running in the terminal? This page keeps trying."))));
    }
  }
}

function draw(tree) {
  const focused = document.activeElement;
  morph(main.firstElementChild, tree);
  for (const select of main.querySelectorAll("select[data-value]")) if (select !== focused) select.value = select.dataset.value;
  // The button that was just pressed is gone: go on from the same place instead of the top of the page.
  if (focused && focused !== document.body && !focused.isConnected) (main.querySelector(".decide .button-strong") ?? main.querySelector(".decide .button") ?? main.querySelector("h1"))?.focus({ preventScroll: true });
}

function redraw() {
  if (shown) draw(VIEWS[shown.view].draw(shown.data));
}

function connection(works, message = "") {
  const text = works ? [h("span", null, "Live", h("span", { class: "live-time" }, ", checked ", clock(checkedAt)))] : [h("span", null, message, checkedAt ? [" State of ", clock(checkedAt), "."] : null)];
  if ((live.dataset.state === "lost") === works) announce(works ? "Connected again." : message);
  live.dataset.state = works ? "ok" : "lost";
  live.replaceChildren(...text.flat());
}

function announce(text) {
  announcer.textContent = text;
}

async function tick() {
  clearTimeout(timer);
  if (!document.hidden) await load();
  timer = setTimeout(tick, EVERY);
}

// ---------------------------------------------------------------- moving around

async function arrive() {
  const before = route;
  route = readRoute();
  const samePlace = before.view === route.view && ["id", "server", "version"].every((key) => route.view === "activity" || before.params[key] === route.params[key]);
  ui.problem = "";
  ui.limit = 100;
  if (before.params.tool !== route.params.tool || !samePlace) renew = true;
  for (const item of document.querySelectorAll("[data-nav]")) {
    if (item.dataset.nav === VIEWS[route.view].name) item.setAttribute("aria-current", "page");
    else item.removeAttribute("aria-current");
  }
  await load(true);
  if (!samePlace) {
    window.scrollTo(0, 0);
    main.querySelector("h1")?.focus({ preventScroll: true });
  } else if (route.view === "review") {
    showTool();
  }
}

/** After choosing a tool in the list, its first lines must be on the screen. */
function showTool() {
  const article = main.querySelector("article.tool");
  if (!article) return;
  const { top } = article.getBoundingClientRect();
  if (top < 56 || top > window.innerHeight * 0.7) window.scrollBy(0, top - 72);
  announce(`${reading?.tool.label}: ${main.querySelector(".tool-title .tag")?.textContent ?? ""}`);
}

const ACTIONS = {
  async decide(button) {
    if (ui.busy) return;
    const { tool } = reading;
    const reason = main.querySelector('.decide input[name="reason"]')?.value ?? "";
    const question = button.dataset.question ? Number(button.dataset.question) : null;
    if (button.dataset.missing) {        // the button stays reachable, so everybody can find out why it does nothing
      announce(button.dataset.missing);
      return;
    }
    ui.busy = true;
    ui.problem = "";
    redraw();
    try {
      await decide(button.dataset.decision, [{ tool: tool.tool, stamp: tool.stamp }], reason, { question });
      announce(question === null ? `${tool.label} is ${button.dataset.decision}.` : "This question is answered.");
      renew = true;
    } catch (error) {
      ui.problem = error instanceof Problem ? error.message : "The dashboard server does not answer. Nothing was saved.";
      announce(ui.problem);
    }
    ui.busy = false;
    redraw();                // loading can fail, too; the answer must be on the screen either way
    await load();
  },
  several(button) {
    button.focus();      // closing the dialog then returns to this button in every browser
    dialog.replaceChildren(severalDialog(shown.data.review));
    countTicks();
    dialog.showModal();
  },
  async "confirm-several"(button) {
    const ticked = [...dialog.querySelectorAll('input[name="tool"]:checked')].map((box) => ({ tool: box.value, stamp: box.dataset.stamp }));
    button.disabled = true;
    try {
      const saved = await decide("approved", ticked, dialog.querySelector('input[name="reason"]').value, { confirmed: true });
      dialog.close();
      announce(`${plural(saved.length, "tool")} approved.`);
      renew = true;
      await load();
    } catch (error) {
      dialog.querySelector(".form-error").textContent = error instanceof Problem ? error.message : "The dashboard server does not answer. Nothing was saved.";
      button.disabled = false;
      await load();
    }
  },
  cause(button) {
    button.focus();
    dialog.replaceChildren(causeDialog(shown.data.review, button.dataset.cause));
    dialog.showModal();
  },
  async "confirm-cause"(button) {
    const form = dialog.querySelector("form");
    const tools = [...form.querySelectorAll("[data-tool]")].map((item) => ({ tool: item.dataset.tool, stamp: item.dataset.stamp }));
    const buttons = form.querySelectorAll('[data-action="confirm-cause"]');
    for (const item of buttons) item.disabled = true;
    try {
      const saved = await decide(button.dataset.decision, tools, form.querySelector('input[name="reason"]').value, { confirmed: true, cause: form.dataset.cause });
      dialog.close();
      announce(`${plural(saved.length, "tool")} ${button.dataset.decision}.`);
      renew = true;
    } catch (error) {
      form.querySelector(".form-error").textContent = error instanceof Problem ? error.message : "The dashboard server does not answer. Nothing was saved.";
      for (const item of buttons) item.disabled = false;
    }
    await load();
  },
  close: (button) => button.closest("dialog").close(),
  words: () => words.showModal(),
  refresh() {
    renew = true;
    ui.problem = "";
    load();
  },
  older() {
    ui.limit = Math.min(2000, ui.limit + 200);
    load();
  },
  theme() {
    const root = document.documentElement;
    const dark = root.dataset.theme ? root.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
    root.dataset.theme = dark ? "light" : "dark";
    try {
      localStorage.setItem("plumbline-theme", root.dataset.theme);
    } catch { /* the choice then lasts until the page is closed */ }
  },
};

function countTicks() {
  const count = dialog.querySelectorAll('input[name="tool"]:checked').length;
  const button = dialog.querySelector('[data-action="confirm-several"]');
  if (!button) return;
  button.textContent = count ? `Approve ${count === 1 ? "this tool" : `these ${plural(count, "tool")}`}` : "Tick at least one tool";
  button.disabled = !count;
}

document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-action]");
  if (button) ACTIONS[button.dataset.action](button);
  if (event.target.closest(".skip")) {
    event.preventDefault();
    main.querySelector("h1")?.focus();
  }
});
document.addEventListener("submit", (event) => event.preventDefault());
document.addEventListener("change", (event) => {
  if (event.target.matches("[data-filter]")) {
    const params = { ...route.params, [event.target.name]: event.target.value };
    if (event.target.name === "server") delete params.tool;
    location.hash = link("activity", params);
  }
  if (dialog.contains(event.target)) countTicks();
});
document.addEventListener("keydown", (event) => {
  const list = event.target.closest?.(".rail");
  const step = { ArrowDown: 1, ArrowUp: -1, Home: -Infinity, End: Infinity }[event.key];
  if (!list || step === undefined || event.target.nodeName !== "A") return;
  const links = [...list.querySelectorAll("a")].filter((item) => item.offsetParent !== null);
  const next = links[Math.max(0, Math.min(links.length - 1, links.indexOf(event.target) + step))];
  event.preventDefault();
  next.focus();
  if (list.dataset.rail !== undefined) next.click();
});
window.addEventListener("hashchange", arrive);
document.addEventListener("visibilitychange", () => { if (!document.hidden) tick(); });

document.querySelector('[data-action="theme"]').prepend(icon("theme"));
arrive().then(() => { timer = setTimeout(tick, EVERY); });
