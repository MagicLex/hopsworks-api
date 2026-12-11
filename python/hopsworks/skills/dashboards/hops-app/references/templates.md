# App templates

Part of **hops-app**: read when creating an app. A new app starts from one of three templates, so
its first screen is written by changing a route and a few words, not by writing a page. Each
template is a page (`index.html`) and its code (`view.js`) over the skeleton's `static/`: the
tokens and components in `app.css` (look.md), `hops.js`, the chart theme and the themes. The user
can change anything afterwards; a request that fits no template starts from the skeleton alone.

| Template | Pick it for | First screen |
|---|---|---|
| `board` | a dashboard or report over one or more tables: totals, trends, a breakdown, the rows | the headline figure and its parts beside the main trend, the key stats, a breakdown chart, the rows with search, sort and CSV |
| `predict` | a model's answer to inputs the user sets: a score, a class, a forecast | the inputs beside the answer as an object (figure, band, what moved it), this session's answers under them |
| `inspect` | browsing records one at a time: customers, runs, documents, alerts | the records with search and sort, and the selected record's inspector (properties, its series) |

An agent or chat app is the hops-agent-chat page, not a template here.

## Create

```bash
T=<the folder of this file>/templates
cp -r <skeleton>/static apps/<name>/               # as hops-app-builder says, Node or Python
cp $T/<template>/index.html $T/<template>/view.js apps/<name>/static/
```

Then, in this order:

1. `static/index.html`: the `<title>`, `<meta name="description">`, `<h1>` and the theme link
   (themes below). Fixed words (a section heading, a column's name) go here, so they are in the
   first HTML.
2. The routes the template names, in `server.js`'s `routes` (or `app.py` under `/api`), answering
   the shape at the top of `view.js` from the user's data. The server computes each finding with
   its number ("Revenue rose 24% over 30 days"), never the page.
3. A photo, when the app's subject is a thing a photo shows: `images.md`, one command.
4. Look at the page once it shows real data (look.md, The look check).

`view.js` imports from `./app.js` (the mode button, the tabs, `format` and `figure`, the motion)
and loads every region with `load()` and `getJSON()`. A part the template lacks is added to the
route's answer and drawn in `view.js` with the skeleton's components.

## Formats

A value's `format` picks how `format(value, spec)` in `app.js` writes it: `number` (grouped),
`percent` (a fraction: 0.42 is 42%), `decimal:<n>`, `currency:<ISO code>`, `date`, or none.
`figure(element, value, spec)` writes a display figure with its currency sign, decimals and % in
the accent.

## Routes by template

`board`: `GET api/board?filter=<value>` answers the whole page in one request, so every region
shows together and a filter reloads them all.

```js
"/api/board": async (p) => {
  const where = p.get("filter") && p.get("filter") !== "All" ? "WHERE country = ?" : "";
  const args = where ? [p.get("filter")] : [];
  const days = await query(`SELECT CAST(day AS varchar) AS day, SUM(revenue) AS revenue FROM orders_1 ${where} GROUP BY day ORDER BY day LIMIT 90`, args);
  const values = days.map((d) => Number(d.revenue));
  const change = values.length > 1 ? (values.at(-1) / values[0] - 1) * 100 : 0;
  return {
    filter: { label: "Country", options: ["All", ...(await query("SELECT DISTINCT country FROM orders_1 ORDER BY country LIMIT 50")).map((r) => r.country)], value: p.get("filter") || "All" },
    headline: { label: "Revenue, 90 days", value: values.reduce((a, b) => a + b, 0), format: "currency:EUR" },
    stats: [...],
    trend: { finding: `Revenue ${change >= 0 ? "rose" : "fell"} ${Math.abs(change).toFixed(0)}% over ${values.length} days`, unit: "Revenue per day, EUR", label: "Revenue", labels: days.map((d) => d.day), values },
    breakdown: { ... },
    table: { columns: [...], rows: await query(`SELECT ... ${where} ORDER BY revenue DESC LIMIT 200`, args), total: ... },
    source: "orders v1",
  };
},
```

`predict`: `GET api/schema` (the inputs with their defaults, the result's label and format, the
model's name) and `GET api/predict?<input>=<value>&...` (the answer, its class and band, and up to
five reasons with signed weights). A prediction is a read, so it is a GET.

`inspect`: `GET api/records?q=<text>&filter=<value>` (columns, at most 200 rows, the total, an
optional filter) and `GET api/record?id=<id>` (the title, a status, sections of properties, an
optional series).

## Themes

The skeleton's `index.html` and every template link one theme after `app.css`
(`static/themes/<theme>.css`): its colours in both modes, its fonts (vendored, no CDN) and its chart
colours. Pick it with **hops-design** `references/themes.md`; the link is the app's record of the
pick, so an edit keeps it.
