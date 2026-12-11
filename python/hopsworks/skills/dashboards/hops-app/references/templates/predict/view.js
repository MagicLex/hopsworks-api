import { el, figure, format, getJSON, load } from "./app.js";

// The predict template (hops-app references/templates.md): a form of the model's inputs beside
// its answer as an object on the stage, and this session's answers under them. Two routes:
//   api/schema  -> { action, fields: [{ name, label, type: "number" | "select" | "text",
//                    options?, min?, max?, step?, value }], result: { label, format?, max? }, model }
//   api/predict?<name>=<value>&...  -> { value, class?, band?: "low" | "mid" | "high",
//                    reasons?: [{ label, value }] }
// The first screen answers the schema's default inputs, so it opens on a real result.
const $ = (id) => document.getElementById(id);
let schema;
const history = [];

function field(f) {
  const label = el("label");
  label.append(el("span", "", f.label));
  let input;
  if (f.type === "select") {
    input = el("select");
    input.append(...f.options.map((o) => Object.assign(el("option", "", String(o)), { value: o })));
  } else {
    input = el("input");
    input.type = f.type === "number" ? "number" : "text";
    for (const key of ["min", "max", "step"]) if (f[key] !== undefined) input[key] = f[key];
    if (f.type === "number" && f.step === undefined) input.step = "any";
  }
  input.name = f.name;
  input.required = true;
  input.value = f.value ?? "";
  label.append(input);
  return label;
}

function share(value) {
  const max = schema.result.max ?? (schema.result.format === "percent" ? 1 : null);
  return max ? Math.max(0, Math.min(1, value / max)) : null;
}

function show(answer) {
  const sheet = $("result");
  $("result-label").textContent = schema.result.label;
  figure($("value"), answer.value, schema.result.format);
  $("class").textContent = answer.class ?? " ";
  const part = share(answer.value);
  $("fill").parentElement.parentElement.hidden = part === null;
  $("fill").style.width = `${(part ?? 0) * 100}%`;
  $("fill").className = `fill ${answer.band === "high" ? "high" : answer.band === "mid" ? "mid" : ""}`;
  const reasons = answer.reasons ?? [];
  const top = Math.max(...reasons.map((r) => Math.abs(r.value)), 1e-9);
  $("reasons").replaceChildren(...reasons.map((r) => {
    const li = el("li");
    const track = el("div", "track");
    const fill = el("div", `fill ${r.value < 0 ? "down" : ""}`);
    fill.style.width = `${(Math.abs(r.value) / top) * 100}%`;
    track.append(fill);
    li.append(el("span", "", r.label), track, el("span", "num", `${r.value > 0 ? "+" : ""}${format(r.value, "decimal:2")}`));
    li.title = r.value < 0 ? "Lowers the result" : "Raises the result";
    return li;
  }));
  // The answer rises into place after a click, never on the first load (app.css, .acted).
  sheet.classList.remove("swap");
  void sheet.offsetWidth;
  sheet.classList.add("swap");
}

function drawHistory() {
  const head = el("tr");
  for (const f of schema.fields) head.append(el("th", f.type === "number" ? "num" : "", f.label));
  head.append(el("th", "num", schema.result.label));
  $("head").replaceChildren(head);
  if (!history.length) {
    const td = el("td", "empty", "No predictions yet.");
    td.colSpan = schema.fields.length + 1;
    const tr = el("tr");
    tr.append(td);
    return $("history").replaceChildren(tr);
  }
  $("history").replaceChildren(...history.map((h, i) => {
    const tr = el("tr", "clickable");
    tr.tabIndex = 0;
    tr.setAttribute("aria-selected", String(i === 0));
    for (const f of schema.fields) tr.append(el("td", f.type === "number" ? "num" : "", f.type === "number" ? format(Number(h.inputs[f.name]), "number") : h.inputs[f.name]));
    tr.append(el("td", "num", format(h.answer.value, schema.result.format)));
    tr.dataset.index = i;
    return tr;
  }));
}

// A past answer goes back on the stage and its inputs back in the form.
function reopen(row) {
  const h = history[Number(row.dataset.index)];
  for (const [name, value] of Object.entries(h.inputs)) $("form").elements[name].value = value;
  for (const tr of $("history").children) tr.setAttribute("aria-selected", String(tr === row));
  show(h.answer);
}
$("history").addEventListener("click", (event) => {
  const row = event.target.closest("tr.clickable");
  if (row) reopen(row);
});
$("history").addEventListener("keydown", (event) => {
  const row = event.target.closest("tr.clickable");
  if (!row) return;
  const to = { ArrowDown: row.nextElementSibling, ArrowUp: row.previousElementSibling, Enter: row }[event.key];
  if (!to) return;
  event.preventDefault();
  to.focus();
  reopen(to);
});

async function predict() {
  const inputs = Object.fromEntries(new FormData($("form")));
  const answer = await getJSON(`api/predict?${new URLSearchParams(inputs)}`);
  history.unshift({ inputs, answer });
  history.length = Math.min(history.length, 50);
  show(answer);
  drawHistory();
}

$("form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const go = $("go");
  go.disabled = true;
  $("result").setAttribute("aria-busy", "true");
  try {
    await predict();
  } catch (error) {
    $("class").textContent = error.message;
  } finally {
    go.disabled = false;
    $("result").removeAttribute("aria-busy");
  }
});

load($("fields"), async () => {
  schema = await getJSON("api/schema");
  $("fields").replaceChildren(...schema.fields.map(field));
  $("go").textContent = schema.action || "Predict";
  $("model").textContent = schema.model ? `Model: ${schema.model}` : "";
  drawHistory();
  await predict();
}, 4);
