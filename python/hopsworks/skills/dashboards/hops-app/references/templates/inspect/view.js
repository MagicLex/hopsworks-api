import { el, format, getJSON, load } from "./app.js";

// The inspect template (hops-app references/templates.md): records on the left, the selected
// record's inspector on the right (hops-design references/complex-ui.md). Two routes:
//   api/records?q=&filter=  -> { columns: [{ key, label, num?, format? }], rows: [{ id, .. }],
//                                total, filter?: { label, options: [..] } }
//   api/record?id=          -> { title, status?: { text, tone?: "ok" | "bad" },
//                                sections: [{ title, props: [{ label, value, format?, id? }] }],
//                                series?: { finding, unit, label, labels: [..], values: [..], format? },
//                                source? }
// The selected id is kept in the address (#id), so a reload or a shared link opens it.
const { hopsChart } = window;
const $ = (id) => document.getElementById(id);
let records = { columns: [], rows: [], total: 0 };
let sort = { key: null, dir: 0 };
let timer;

const selectedId = () => decodeURIComponent(location.hash.slice(1));

function drawHead() {
  const head = el("tr");
  for (const c of records.columns) {
    const th = el("th", c.num ? "num" : "");
    if (sort.key === c.key && sort.dir) th.setAttribute("aria-sort", sort.dir > 0 ? "ascending" : "descending");
    const button = el("button", "sort", c.label);
    button.type = "button";
    button.dataset.key = c.key;
    th.append(button);
    head.append(th);
  }
  $("head").replaceChildren(head);
}

function drawRows() {
  drawHead();
  let rows = records.rows;
  if (sort.key && sort.dir) {
    const num = records.columns.find((c) => c.key === sort.key)?.num;
    rows = [...rows].sort((a, b) => (num ? Number(a[sort.key]) - Number(b[sort.key])
      : String(a[sort.key] ?? "").localeCompare(String(b[sort.key] ?? ""))) * sort.dir);
  }
  const trs = rows.map((r) => {
    const tr = el("tr", "clickable");
    tr.tabIndex = -1;
    tr.dataset.id = r.id;
    tr.setAttribute("aria-selected", String(String(r.id) === selectedId()));
    for (const c of records.columns) {
      const td = el("td", c.num ? "num" : "", format(r[c.key], c.format));
      td.title = td.textContent;
      tr.append(td);
    }
    return tr;
  });
  if (!trs.length) {
    const td = el("td", "empty", $("search").value ? "No records match the search." : "No records yet.");
    td.colSpan = records.columns.length || 1;
    trs.push(el("tr"));
    trs[0].append(td);
  }
  $("rows").replaceChildren(...trs);
  const total = Math.max(records.total ?? 0, records.rows.length);
  $("count").textContent = records.rows.length === total ? `${format(total, "number")} records`
    : `${format(records.rows.length, "number")} of ${format(total, "number")}`;
}

function drawFilter(f) {
  $("filter-wrap").hidden = !f;
  if (!f || $("filter").options.length) return;
  $("filter-label").textContent = f.label;
  $("filter").replaceChildren(...f.options.map((o) => Object.assign(el("option", "", o), { value: o })));
}

function loadRecords() {
  const params = new URLSearchParams({ q: $("search").value.trim(), filter: $("filter").value });
  return load($("rows"), async () => {
    records = await getJSON(`api/records?${params}`);
    drawFilter(records.filter);
    drawRows();
    // The first record opens when none is chosen, so the inspector never starts empty.
    if (!selectedId() && records.rows.length) select(String(records.rows[0].id), false);
  }, 8);
}

function drawRecord(r) {
  $("title").textContent = r.title;
  $("status").replaceChildren();
  if (r.status) $("status").append(el("span", `status ${r.status.tone === "bad" ? "high" : ""}`, r.status.text));
  $("sections").replaceChildren(...(r.sections ?? []).map((s) => {
    const details = el("details");
    details.open = true;
    details.append(el("summary", "", s.title));
    const dl = el("dl", "props");
    for (const p of s.props) {
      const kind = String(p.format ?? "").split(":")[0];
      dl.append(el("dt", "", p.label), el("dd", p.id ? "id" : kind && kind !== "date" ? "num" : "", format(p.value, p.format)));
    }
    details.append(dl);
    return details;
  }));
  const s = r.series;
  $("series-fig").hidden = !s?.values?.length;
  if (s?.values?.length) {
    $("series-fig").querySelector(".finding").textContent = s.finding;
    $("series-fig").querySelector(".unit").textContent = s.unit;
    hopsChart.draw($("series"), {
      type: "line",
      data: { labels: s.labels, datasets: [{ label: s.label, data: s.values, fill: true }] },
      options: { plugins: { hopsLabels: { format: (v) => format(v, s.format) }, tooltip: { callbacks: { label: (c) => format(c.raw, s.format) } } } },
    });
  }
  $("source").textContent = r.source ? `Source: ${r.source}` : "";
}

function select(id, focus = true) {
  if (!id) return;
  history.replaceState(null, "", `#${encodeURIComponent(id)}`);
  for (const tr of $("rows").querySelectorAll("tr.clickable")) {
    const on = tr.dataset.id === id;
    tr.setAttribute("aria-selected", String(on));
    if (on && focus) tr.focus({ preventScroll: false });
  }
  load($("sections"), async () => drawRecord(await getJSON(`api/record?id=${encodeURIComponent(id)}`)), 6);
}

$("rows").addEventListener("click", (event) => {
  const row = event.target.closest("tr.clickable");
  if (row) select(row.dataset.id);
});
$("head").addEventListener("click", (event) => {
  const key = event.target.closest(".sort")?.dataset.key;
  if (!key) return;
  const first = records.columns.find((c) => c.key === key)?.num ? -1 : 1;
  sort = sort.key !== key ? { key, dir: first } : sort.dir === first ? { key, dir: -first } : { key: null, dir: 0 };
  drawRows();
});
// The search is the server's: typed text waits 250 ms, then the list reloads, kept and dimmed.
$("search").addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(loadRecords, 250); });
$("filter").addEventListener("change", loadRecords);

// Up and Down (or K and J) move the selection and the inspector follows; / goes to the search,
// Escape clears it.
document.addEventListener("keydown", (event) => {
  if (event.target.matches("input, select, textarea")) {
    if (event.key === "Escape" && event.target === $("search")) {
      event.target.value = "";
      loadRecords();
      event.target.blur();
    }
    return;
  }
  if (event.key === "/") {
    event.preventDefault();
    $("search").focus();
    return;
  }
  const move = { ArrowDown: 1, j: 1, ArrowUp: -1, k: -1 }[event.key];
  if (!move) return;
  const rows = [...$("rows").querySelectorAll("tr.clickable")];
  if (!rows.length) return;
  event.preventDefault();
  const at = rows.findIndex((tr) => tr.dataset.id === selectedId());
  const next = rows[Math.max(0, Math.min(rows.length - 1, at + move))];
  select(next.dataset.id);
});

loadRecords();
if (selectedId()) select(selectedId(), false);
