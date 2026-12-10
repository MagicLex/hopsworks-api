import { el, figure, format, getJSON, load } from "./app.js";

// The board template (hops-app references/templates.md): one route, api/board, answers the whole
// page in the shape below, and this file draws it. Change the route's queries and the page's
// words; keep the shape, or extend it and draw the new part here.
//   { filter?: { label, options: [..], value },
//     headline: { label, value, format?, parts?: [{ label, value }] },
//     stats: [{ label, value, format?, tone?: "accent" | "danger", title? }],
//     trend: { finding, unit, label, labels: [..], values: [..], format?, note?: { index, text } },
//     breakdown: { finding, unit, label, labels: [..], values: [..], focus?, format? },
//     table: { columns: [{ key, label, num?, format? }], rows: [{..}], total },
//     source }
const { hopsChart } = window;
const $ = (id) => document.getElementById(id);
let table = { columns: [], rows: [], total: 0 };
let sort = { key: null, dir: 0 };

function chartState(canvas, kind, text) {
  const box = canvas.parentElement;
  box.querySelector(".empty, .error")?.remove();
  canvas.hidden = Boolean(text);
  if (text) box.append(el("p", kind, text));
}

function drawChart(id, part, type) {
  const canvas = $(id);
  const fig = canvas.closest("figure");
  fig.querySelector(".finding").textContent = part?.finding || " ";
  fig.querySelector(".unit").textContent = part?.unit || " ";
  if (!part?.values?.length) return chartState(canvas, "empty", "No data yet.");
  chartState(canvas, "empty", "");
  const dataset = { label: part.label, data: part.values };
  if (type === "bar") dataset.backgroundColor = hopsChart.colours(part.labels, part.focus);
  else dataset.fill = true;
  hopsChart.draw(canvas, {
    type,
    labelHeader: part.labelHeader || "",
    data: { labels: part.labels, datasets: [dataset] },
    options: {
      plugins: {
        hopsLabels: { format: (v) => format(v, part.format) },
        ...(part.note ? { hopsNote: part.note } : {}),
        tooltip: { callbacks: { label: (c) => format(c.raw, part.format) } },
      },
    },
  });
}

function drawHeadline(h) {
  $("headline-label").textContent = h.label;
  figure($("headline"), h.value, h.format);
  const parts = h.parts ?? [];
  $("split").hidden = $("parts").hidden = !parts.length;
  $("split").setAttribute("aria-label", parts.map((p) => `${p.label} ${format(p.value, h.format)}`).join(", "));
  $("split").replaceChildren(...parts.map((p) => Object.assign(el("i"), { style: `flex: ${Math.max(p.value, 0)}` })));
  $("parts").replaceChildren(...parts.map((p) => {
    const part = el("div");
    part.append(el("span", "", p.label), el("b", "", format(p.value, h.format)));
    return part;
  }));
}

function drawStats(stats) {
  $("stats").replaceChildren(...stats.map((s) => {
    const stat = el("div", "stat");
    const value = el("div", `value ${s.tone ?? ""}`, format(s.value, s.format));
    value.title = s.title ?? value.textContent;
    stat.append(el("div", "label", s.label), value);
    return stat;
  }));
}

function shownRows() {
  const q = $("search").value.trim().toLowerCase();
  let rows = q ? table.rows.filter((r) => table.columns.some((c) => String(r[c.key] ?? "").toLowerCase().includes(q))) : table.rows;
  if (sort.key && sort.dir) {
    const num = table.columns.find((c) => c.key === sort.key)?.num;
    rows = [...rows].sort((a, b) => {
      const x = a[sort.key], y = b[sort.key];
      const d = num ? Number(x) - Number(y) : String(x ?? "").localeCompare(String(y ?? ""));
      return d * sort.dir;
    });
  }
  return rows;
}

function drawTable() {
  const head = el("tr");
  for (const c of table.columns) {
    const th = el("th", c.num ? "num" : "");
    if (sort.key === c.key && sort.dir) th.setAttribute("aria-sort", sort.dir > 0 ? "ascending" : "descending");
    const button = el("button", "sort", c.label);
    button.type = "button";
    button.dataset.key = c.key;
    th.append(button);
    head.append(th);
  }
  $("head").replaceChildren(head);
  const rows = shownRows();
  const trs = rows.map((r) => {
    const tr = el("tr");
    for (const c of table.columns) {
      const td = el("td", c.num ? "num" : "", format(r[c.key], c.format));
      td.title = td.textContent;
      tr.append(td);
    }
    return tr;
  });
  if (!rows.length) {
    const td = el("td", "empty", $("search").value ? "No records match the search." : "No records yet.");
    td.colSpan = table.columns.length || 1;
    trs.push(el("tr"));
    trs[0].append(td);
  }
  $("rows").replaceChildren(...trs);
  const shown = rows.length, total = Math.max(table.total ?? 0, table.rows.length);
  $("count").textContent = shown === total ? `${format(total, "number")} records` : `${format(shown, "number")} of ${format(total, "number")}`;
}

$("head").addEventListener("click", (event) => {
  const key = event.target.closest(".sort")?.dataset.key;
  if (!key) return;
  // Three states: none, then the first direction, then the other.
  const first = table.columns.find((c) => c.key === key)?.num ? -1 : 1;
  sort = sort.key !== key ? { key, dir: first } : sort.dir === first ? { key, dir: -first } : { key: null, dir: 0 };
  drawTable();
});
$("search").addEventListener("input", drawTable);
$("search").addEventListener("keydown", (event) => {
  if (event.key === "Escape") { event.target.value = ""; drawTable(); }
});
$("csv").addEventListener("click", () => {
  const cell = (v) => `"${String(v ?? "").replaceAll('"', '""')}"`;
  const lines = [table.columns.map((c) => cell(c.label)).join(","), ...shownRows().map((r) => table.columns.map((c) => cell(r[c.key])).join(","))];
  const link = el("a");
  link.href = URL.createObjectURL(new Blob([lines.join("\n")], { type: "text/csv" }));
  link.download = `${document.title.toLowerCase().replace(/\W+/g, "-")}.csv`;
  link.click();
  URL.revokeObjectURL(link.href);
});

function drawFilter(f) {
  $("filter-wrap").hidden = !f;
  if (!f) return;
  $("filter-label").textContent = f.label;
  const select = $("filter");
  if (select.options.length !== f.options.length) {
    select.replaceChildren(...f.options.map((o) => Object.assign(el("option", "", o), { value: o })));
  }
  select.value = f.value ?? f.options[0];
}

// One request fills the page: every region waits on it, with skeletons on the first load and the
// old content dimmed on a reload, so the layout never moves.
function refresh() {
  const filter = $("filter").value;
  const data = getJSON(`api/board${filter ? `?filter=${encodeURIComponent(filter)}` : ""}`);
  data.then((d) => {
    drawFilter(d.filter);
    drawHeadline(d.headline);
    drawChart("trend", d.trend, "line");
    drawChart("breakdown", d.breakdown, "bar");
    $("source").textContent = d.source ? `Source: ${d.source}` : "";
  }, (error) => {
    for (const id of ["trend", "breakdown"]) chartState($(id), error.waiting ? "empty" : "error", error.message);
  });
  load($("stats"), async () => drawStats((await data).stats ?? []), 1);
  load($("rows"), async () => { table = (await data).table; drawTable(); }, 5);
}

$("filter").addEventListener("change", refresh);
refresh();
