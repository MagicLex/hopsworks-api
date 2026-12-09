// The skeleton's data loading, never edited: an edit of the app copies the skeleton's current
// file over it. A route answers 502, 503 or 504 while the app logs in or a model deployment
// starts. getJSON asks again after each wait, the band shows "Starting…" meanwhile, and only
// then fails, with a short message: the cause is in the app's log, never on the page.

const WAITS = [1, 2, 3, 5, 8, 13]; // seconds, about half a minute in all
const NOT_READY = new Set([502, 503, 504]);
let waiting = 0;
const sleep = (seconds) => new Promise((resolve) => setTimeout(resolve, seconds * 1000));

async function failure(response) {
  const body = response ? await response.json().catch(() => ({})) : {};
  // A 4xx or a 503 carries the app's own words; anything else is a fault for the log.
  const words = typeof body.detail === "string" && (response.status < 500 || response.status === 503);
  const error = new Error(words ? body.detail : response ? "Could not load this. Try again." : "No connection to the app.");
  // Still starting after the retries is a wait, not a fault: shown muted, never in red.
  error.waiting = !response || NOT_READY.has(response.status);
  return error;
}

async function send(path, init, retries) {
  let counted = false;
  try {
    for (let attempt = 0; ; attempt += 1) {
      const response = await fetch(path, init).catch(() => null);
      if (response?.ok) return response.json();
      if (attempt >= retries || (response && !NOT_READY.has(response.status))) throw await failure(response);
      if (!counted) {
        counted = true;
        waiting += 1;
        document.body.dataset.starting = "";
      }
      await sleep(Math.max(WAITS[attempt], Number(response?.headers.get("Retry-After")) || 0));
    }
  } finally {
    if (counted && --waiting === 0) delete document.body.dataset.starting;
  }
}

export function getJSON(path) {
  return send(path, { headers: { Accept: "application/json" } }, WAITS.length);
}

// A write is sent once: a retry could save it twice.
export function postJSON(path, body) {
  return send(path, {
    method: "POST",
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    body: JSON.stringify(body),
  }, 0);
}

// Loads one view: `render` fetches with getJSON and fills `target`. The first load shows
// skeleton lines; a reload keeps the content, dimmed. After the retries, a short error and Retry.
export async function load(target, render, lines = 3) {
  const table = target.closest("table");
  const wrap = (...nodes) => {
    if (target.tagName !== "TBODY") return nodes;
    const cell = make("td");
    cell.colSpan = table.querySelectorAll("thead th").length || 1;
    cell.append(...nodes);
    const row = make("tr");
    row.append(cell);
    return [row];
  };
  if (target.dataset.loaded === undefined) {
    target.replaceChildren(...wrap(...Array.from({ length: lines }, () => make("div", "loading"))));
  } else {
    target.setAttribute("aria-busy", "true");
  }
  try {
    await render();
    target.dataset.loaded = "";
  } catch (error) {
    const retry = make("button", "retry", "Retry");
    retry.type = "button";
    retry.addEventListener("click", () => load(target, render, lines));
    const message = make("p", error.waiting ? "empty" : "error", error.message);
    message.append(retry);
    target.replaceChildren(...wrap(message));
  } finally {
    target.removeAttribute("aria-busy");
  }
}

function make(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}
