import { getJSON, load, postJSON } from "./hops.js";

// The line above stays first: every view loads through load() and getJSON() (a write through
// postJSON), never a fetch of its own, so the page shows skeletons and "Starting…" while the
// app logs in or a model starts, and words with Retry after, never an exception.
// No build step and no CDN: the app runs air-gapped. Every URL is relative so
// the Hopsworks proxy mount works without the app knowing its prefix. Charts are
// Chart.js (static/vendor/), styled once by static/chart-theme.js. An agent's reply is
// Markdown, shown with renderMarkdown (marked and DOMPurify, also in static/vendor/).
export { getJSON, load, postJSON };
// The mode button, the tabs and the motion below run on every page that loads this file.

export function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

// An agent's reply is model output, so untrusted: marked turns its Markdown into HTML and
// DOMPurify removes scripts, event handlers, styles, images and forms before it reaches the
// page. Tables get the skeleton's table look and scroll in .table-wrap; code is .markdown pre.
export function renderMarkdown(element, text) {
  const html = marked.parse(String(text ?? ""), { async: false, gfm: true, breaks: true });
  const clean = DOMPurify.sanitize(html, {
    USE_PROFILES: { html: true },
    FORBID_TAGS: ["style", "img", "form", "input", "button", "textarea", "select"],
    FORBID_ATTR: ["style"],
    RETURN_DOM_FRAGMENT: true,
  });
  // A link opens in its own tab with no opener or referrer, so a click does not hand this
  // page to a URL the reply chose.
  for (const link of clean.querySelectorAll("a[href]")) {
    link.target = "_blank";
    link.rel = "noopener noreferrer";
  }
  for (const table of clean.querySelectorAll("table")) {
    const wrap = el("div", "table-wrap");
    table.replaceWith(wrap);
    wrap.append(table);
  }
  element.classList.add("markdown");
  element.replaceChildren(clean);
}

// Tabs (look.md, Components): a click selects a tab and shows the panel its aria-controls
// names; the arrow keys, Home and End move along the list. Listening on the document covers
// tabs written into the page later.
document.addEventListener("click", (event) => {
  const tab = event.target.closest?.('.tabs [role="tab"]');
  if (!tab) return;
  for (const other of tab.closest(".tabs").querySelectorAll('[role="tab"]')) {
    const selected = other === tab;
    other.setAttribute("aria-selected", String(selected));
    other.tabIndex = selected ? 0 : -1;
    const panel = document.getElementById(other.getAttribute("aria-controls"));
    if (panel) panel.hidden = !selected;
  }
});
document.addEventListener("keydown", (event) => {
  const tab = event.target.closest?.('.tabs [role="tab"]');
  if (!tab) return;
  const tabs = [...tab.closest(".tabs").querySelectorAll('[role="tab"]')];
  const last = tabs.length - 1;
  const at = tabs.indexOf(tab);
  const to = { ArrowRight: at === last ? 0 : at + 1, ArrowLeft: at === 0 ? last : at - 1, Home: 0, End: last }[event.key];
  if (to === undefined) return;
  event.preventDefault();
  tabs[to].focus();
  tabs[to].click();
});

// Colour mode (look.md, Modes): the system's choice until the mode button is clicked;
// the pick is kept in localStorage and applied by index.html before the first paint.
const root = document.documentElement;
const isDark = () => (root.dataset.theme ? root.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches);
function paintMode() {
  const button = document.getElementById("mode");
  if (button) button.textContent = isDark() ? "Light" : "Dark";
  window.hopsChart?.theme(isDark());
}
document.addEventListener("click", (event) => {
  if (!event.target.closest?.("#mode")) return;
  root.dataset.theme = isDark() ? "light" : "dark";
  try { localStorage.setItem("hops-theme", root.dataset.theme); } catch {}
  paintMode();
});
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", paintMode);
paintMode();

// A value in words, by its format: "number" (grouped), "percent" (a fraction: 0.42 is 42%),
// "decimal:<n>", "currency:<ISO code>", "date", "datetime" (a date with hours and minutes), or
// none (the value as it is, a number grouped). A value that is no date stays as it is.
export function format(value, spec = "") {
  if (value === null || value === undefined || value === "") return "";
  const [kind, arg] = String(spec).split(":");
  const n = Number(value);
  if (kind === "date" || kind === "datetime") {
    const at = new Date(value);
    if (Number.isNaN(at.getTime())) return String(value);
    return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", ...(kind === "datetime" && { timeStyle: "short" }) }).format(at);
  }
  if (!Number.isFinite(n) || typeof value === "boolean") return String(value);
  if (kind === "percent") return new Intl.NumberFormat(undefined, { style: "percent", maximumFractionDigits: 1 }).format(n);
  if (kind === "currency") return new Intl.NumberFormat(undefined, { style: "currency", currency: arg || "USD" }).format(n);
  if (kind === "decimal") return new Intl.NumberFormat(undefined, { minimumFractionDigits: Number(arg) || 0, maximumFractionDigits: Number(arg) || 0 }).format(n);
  if (typeof value === "string" && !kind) return value;
  return new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 }).format(n);
}

// A display figure (look.md, .display .figure): the value formatted, its currency sign, decimals
// and % wrapped in .unit spans, which wear the accent.
export function figure(element, value, spec = "") {
  const [kind, arg] = String(spec).split(":");
  const n = Number(value);
  element.title = format(value, spec);
  if (!Number.isFinite(n) || !["percent", "currency", "decimal"].includes(kind)) {
    element.textContent = element.title;
    return;
  }
  const options = kind === "percent" ? { style: "percent", maximumFractionDigits: 1 }
    : kind === "currency" ? { style: "currency", currency: arg || "USD" }
    : { minimumFractionDigits: Number(arg) || 0, maximumFractionDigits: Number(arg) || 0 };
  const unit = new Set(["currency", "decimal", "fraction", "percentSign"]);
  element.replaceChildren(...new Intl.NumberFormat(undefined, options).formatToParts(n).map((p) =>
    unit.has(p.type) ? el("span", "unit", p.value) : document.createTextNode(p.value)));
}

// Rows into a table body. A column is a key of the row or a function of it, or [that, a format
// spec]. A number is right-aligned (td.num); a function may return a node (a .badge, a .bar).
// With no rows the body holds `empty`, a sentence, across the table.
export function rowsTable(tbody, rows, columns, { empty = "Nothing yet" } = {}) {
  if (!rows.length) {
    const cell = el("td");
    cell.colSpan = columns.length;
    cell.append(el("p", "empty", empty));
    const row = el("tr");
    row.append(cell);
    tbody.replaceChildren(row);
    return;
  }
  tbody.replaceChildren(...rows.map((item) => {
    const row = el("tr");
    for (const column of columns) {
      const [pick, spec] = Array.isArray(column) ? column : [column];
      const value = typeof pick === "function" ? pick(item) : item[pick];
      const numeric = typeof value === "number" || ["number", "percent", "decimal", "currency"].includes(String(spec).split(":")[0]);
      const cell = el("td", numeric ? "num" : "");
      cell.append(value instanceof Node ? value : format(value, spec));
      row.append(cell);
    }
    return row;
  }));
}

// A value kept in this browser as JSON: store(key, fallback) reads it, store.set(key, value)
// writes it. The key carries the page's path, since every app behind one Hopsworks proxy shares
// an origin. With storage off or a value that is no JSON, a read gives the fallback.
export function store(key, fallback) {
  try {
    const kept = localStorage.getItem(`${location.pathname}:${key}`);
    return kept === null ? fallback : JSON.parse(kept);
  } catch {
    return fallback;
  }
}
store.set = (key, value) => {
  try { localStorage.setItem(`${location.pathname}:${key}`, JSON.stringify(value)); } catch {}
};

// A page published through Hopsable carries the host's "Made in Hopsable" mark; the page's own
// mark in its foot then goes, so there is one.
if (document.getElementById("hopsable-made")) {
  for (const mark of document.querySelectorAll(".foot .made")) mark.remove();
}

// Motion answers an action, never a load: app.css animates only under .acted.
for (const type of ["pointerdown", "keydown"]) {
  addEventListener(type, () => root.classList.add("acted"), { once: true });
}
