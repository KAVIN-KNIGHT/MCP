// Builds and updates the page. Text from servers only ever becomes text nodes or plain attributes:
// there is no function here that takes HTML, and the page's security policy would refuse it anyway.

const SVG = "http://www.w3.org/2000/svg";

export function h(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props ?? {})) {
    if (value === null || value === undefined || value === false) continue;
    if (name === "vars") {
      for (const [key, item] of Object.entries(value)) node.style.setProperty(key, item);
    } else if (/^(on|style$|src)/i.test(name) || (name === "href" && !value.startsWith("#"))) {
      throw new Error(`Not allowed here: ${name}`);
    } else {
      node.setAttribute(name, value === true ? "" : String(value));
    }
  }
  node.append(...flat(children));
  return node;
}

function flat(children) {
  return children.flat(Infinity).filter((child) => child !== null && child !== undefined && child !== false && child !== "");
}

// ---------------------------------------------------------------- icons

// Every state has its own outline, so it can be told apart without colour.
const ICONS = {
  blocked: [["path", { d: "M6.5 1.8h7l4.7 4.7v7l-4.7 4.7h-7l-4.7-4.7v-7z", class: "fill" }], ["path", { d: "M6 10h8", class: "glyph" }]],
  review: [["path", { d: "M10 2.2 18.4 17H1.6z", class: "fill" }], ["path", { d: "M10 7.6v4.2M10 14.4v.1", class: "glyph" }]],
  approved: [["circle", { cx: 10, cy: 10, r: 8.2, class: "fill" }], ["path", { d: "m6.2 10.3 2.6 2.6 5-5.4", class: "glyph" }]],
  carried: [["circle", { cx: 10, cy: 10, r: 7.6, class: "line" }], ["path", { d: "m6.6 10.2 2.3 2.3 4.5-4.8", class: "line" }]],
  denied: [["circle", { cx: 10, cy: 10, r: 7.6, class: "line" }], ["path", { d: "M4.8 15.2 15.2 4.8", class: "line" }]],
  off: [["circle", { cx: 10, cy: 10, r: 7.6, class: "line" }], ["path", { d: "M4.8 15.2 15.2 4.8", class: "line" }]],
  asked: [["circle", { cx: 10, cy: 10, r: 8.2, class: "fill" }], ["path", { d: "M10 5.6V10l2.8 2", class: "glyph" }]],
  removed: [["circle", { cx: 10, cy: 10, r: 7.6, class: "line dashed" }], ["path", { d: "M6.6 10h6.8", class: "line" }]],
  hidden: [["path", { d: "M2 10s3-5.2 8-5.2S18 10 18 10s-3 5.2-8 5.2S2 10 2 10zM10 12.3a2.3 2.3 0 1 0 0-4.6 2.3 2.3 0 0 0 0 4.6zM3.6 16.6 16.4 3.4", class: "line" }]],
  seen: [["path", { d: "M2 10s3-5.2 8-5.2S18 10 18 10s-3 5.2-8 5.2S2 10 2 10zM10 12.3a2.3 2.3 0 1 0 0-4.6 2.3 2.3 0 0 0 0 4.6z", class: "line" }]],
  server: [["path", { d: "M3 4h14v5H3zM3 11h14v5H3zM6 6.5h.1M6 13.5h.1", class: "line" }]],
  next: [["path", { d: "m8 4.5 5.5 5.5L8 15.5", class: "line" }]],
  gone: [["path", { d: "M4.5 10h11", class: "line" }]],
  new: [["path", { d: "M10 4.5v11M4.5 10h11", class: "line" }]],
  changed: [["path", { d: "M4 7.5h11m-3-3 3 3-3 3M16 13H5", class: "line" }]],
  wider: [["path", { d: "M3.5 10h12m-4.5-4.5L15.5 10 11 14.5", class: "line" }]],
  same: [["path", { d: "M5 7.8h10M5 12.2h10", class: "line" }]],
  unknown: [["path", { d: "M7.2 7.6a2.8 2.8 0 1 1 4.2 2.5c-.9.5-1.4 1-1.4 2M10 14.8v.1", class: "line" }]],
  ok: [["path", { d: "m4.5 10.5 3.6 3.6 7.4-8.2", class: "line" }]],
  no: [["path", { d: "m5.2 5.2 9.6 9.6M14.8 5.2l-9.6 9.6", class: "line" }]],
  theme: [["circle", { cx: 10, cy: 10, r: 7.6, class: "line" }], ["path", { d: "M10 2.4a7.6 7.6 0 0 1 0 15.2z", class: "fill" }]],
  clock: [["circle", { cx: 10, cy: 10, r: 7.6, class: "line" }], ["path", { d: "M10 5.8V10l2.8 2", class: "line" }]],
};

export function icon(name) {
  const svg = document.createElementNS(SVG, "svg");
  for (const [key, value] of Object.entries({ class: `icon icon-${name}`, viewBox: "0 0 20 20", "aria-hidden": "true", focusable: "false" })) svg.setAttribute(key, value);
  for (const [tag, props] of ICONS[name]) {
    const part = document.createElementNS(SVG, tag);
    for (const [key, value] of Object.entries(props)) part.setAttribute(key, value);
    svg.append(part);
  }
  return svg;
}

// ---------------------------------------------------------------- updating in place

const keyOf = (node) => (node.nodeType === Node.ELEMENT_NODE ? node.getAttribute("data-key") : null);

/** Make `from` look like `to` while keeping its nodes, so focus, scrolling, typed text and opened parts stay as they are. */
export function morph(from, to) {
  if (from.nodeType !== to.nodeType || from.nodeName !== to.nodeName || keyOf(from) !== keyOf(to)) {
    from.replaceWith(to);
    return;
  }
  if (from.nodeType === Node.TEXT_NODE) {
    if (from.data !== to.data) from.data = to.data;
    return;
  }
  const mine = (name) => name === "open" && (from.nodeName === "DETAILS" || from.nodeName === "DIALOG");   // the reader opened it
  for (const { name } of [...from.attributes]) if (!to.hasAttribute(name) && !mine(name)) from.removeAttribute(name);
  for (const { name, value } of [...to.attributes]) {
    if (from.getAttribute(name) === value || mine(name)) continue;
    if (name === "style") from.style.cssText = value;    // the security policy allows this way, not setAttribute
    else from.setAttribute(name, value);
  }
  const keyed = new Map([...from.childNodes].filter(keyOf).map((node) => [keyOf(node), node]));
  let cursor = from.firstChild;
  for (const next of [...to.childNodes]) {
    const key = keyOf(next);
    const match = key ? keyed.get(key) : cursor && !keyOf(cursor) && cursor.nodeName === next.nodeName ? cursor : null;
    if (!match || match.nodeName !== next.nodeName) {
      from.insertBefore(next, cursor);
      continue;
    }
    if (match === cursor) cursor = cursor.nextSibling;
    else from.insertBefore(match, cursor);
    morph(match, next);
  }
  while (cursor) {
    const rest = cursor.nextSibling;
    cursor.remove();
    cursor = rest;
  }
}
