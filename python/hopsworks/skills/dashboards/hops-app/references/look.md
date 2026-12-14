# The Hopsworks look in an app

Part of **hops-app**: read when styling an app made from the skeleton (FastAPI and a static
JavaScript UI). A Streamlit app is themed in `.streamlit/config.toml`: see
[frameworks.md](frameworks.md).

The skeleton's `static/app.css` is [hops-design](../../hops-design/SKILL.md) as CSS: its tokens
first, then the components built from them. A new app starts as a copy of the skeleton, so the
page is on-brand before anything is added. Extend it; never restyle it.

## Tokens

Every colour, radius and spacing in the app is one of these variables. A new rule uses
`var(--accent)`, never `#1eb182` or another literal.

| Variable | hops-design token | Use |
|---|---|---|
| `--bg` | background | the page and every surface |
| `--tint` | muted | a tinted region, a hovered row |
| `--line` | border | hairlines: dividers, table rules, inputs |
| `--text` | text | body and headings |
| `--muted` | muted text | labels, metadata, units |
| `--accent` | accent | the one primary action, the selection, a positive state |
| `--accent-soft` | accent soft | a selected or positive item's background, the focus ring |
| `--danger` | danger | errors and destructive actions only |
| `--warn` | warn | the middle band of a score bar |
| `--chart-focus`, `--chart-context`, `--chart-series-1`, `--chart-series-2` | chart colours | chart marks in HTML; a canvas reads `window.hopsChart` |
| `--radius` | radius | boxes; controls are 8px |
| `--s1` to `--s6` | spacing | 4, 8, 12, 16, 24, 32px |
| `--on-accent` | | the label on an accent button |
| `--paper`, `--paper-text`, `--paper-muted`, `--paper-line` | paper | the output object on the page |
| `--font`, `--font-head`, `--mono` | font, mono | body; headings and display figures; code and ids |

The theme linked after `app.css` (`static/themes/<theme>.css`, hops-design `references/themes.md`)
sets these values; a rule names the variable, so it follows the theme and the mode.

## Modes

`app.css` defines every colour variable twice: the light values on `:root`, the dark values
under `prefers-color-scheme: dark` and under `:root[data-theme="dark"]`. The mode button
(`<button class="mode" id="mode">`, kept in every app, where its layout puts it) sets `data-theme` on `<html>`; `app.js`
stores the pick and `index.html` applies it before the first paint. A rule that uses the
variables works in both modes; a literal colour breaks one of them. `.sheet` and `.thumb` take
the `--paper` tokens, white in light and one step above the stage in dark. A texture or grid
behind content uses `--line` on its ground. `hopsChart.theme(dark)`
recolours the charts.

The font is the body's stack (`Inter, system-ui, ...`); code, ids and SQL use the hops-design
mono stack.

## Charts

`static/chart-theme.js` sets Chart.js to the hops-design chart rules and exposes
`window.hopsChart`: the colour tokens (`focus`, `context`, `series`, `danger`),
`colours(labels, focusLabel)` for bars, `draw(canvas, config)` to draw or redraw a chart in
place, and `table(chart)`. Each chart is one `figure`:

```html
<figure id="trend-fig">
  <figcaption><div class="finding">Average risk rose 4.2 points over 14 days</div>
    <div class="unit">Average churn risk per day, %</div></figcaption>
  <div class="chart"><canvas id="trend" role="img" aria-label="Average risk per day"></canvas></div>
  <details class="numbers"><summary>Numbers</summary><div class="table-wrap"></div></details>
  <p class="source">Source: telco_churn_predictions</p>
</figure>
```

The code sets `.finding` from the data each time it draws: the finding and its number. A
chart's own options carry `plugins.hopsNote: { index, text }` for the note on the mark the
finding is about, and `plugins.hopsLabels.format` for its value labels. `labelHeader` in the
config heads the label column of the numbers table. Bars below 600px wide turn horizontal and
a pie turns into bars on their own (`hopsNarrow`).

A line over time (a price, a metric per minute, live ticks) passes its points as
`{ x: <epoch ms>, y }` with no `labels`, and `time` in the config:

```js
const chart = hopsChart.draw(canvas, {
  type: "line",
  time: { window: 15 * 60 * 1000, gap: 5000 },   // or time: true
  labelHeader: "Time",
  data: { datasets: [{ label: "BTC-USD", data: points }] },
  options: { scales: { y: { beginAtZero: false } } },
});
const { from, to, first, last } = chart.hopsTime;  // what was drawn
```

- The x axis is scaled by time, for seconds or for years: uneven points sit where their time
  puts them, and the ticks sit on round times, days and months, naming the part that changes
  (a time of day, a date, a month with its year). Never thin the points or format the times
  into `labels` yourself.
- `window` (ms) keeps the points up to that long before the newest one. The axis spans the
  points it has, so a page open for one minute shows one minute.
- `gap` (ms) is the longest silence that is still normal: the line breaks between two points
  further apart, and a point alone between two breaks is a dot. For a live table written once
  a second, 5000. Left out, it is ten times the median step.
- `chart.hopsTime` holds what was drawn: `from` and `to` (ms) and the first dataset's `first`
  and `last` point. Set `.finding` and `.unit` from it after each draw ("Up $48.92 over 6 min",
  "BTC-USD per tick, USD; last 6 min"), never from a fixed window.
- Times show in the viewer's zone; `utc: true` in `time` shows UTC, and the unit line says so.
- The note takes `hopsNote: { x: <epoch ms>, text }`. The numbers table has one row per time.

A map (Leaflet, MapLibre, Mapbox, OpenLayers, Google Maps) keeps its library's controls, tiles and
attribution in the library's own styles: the look checks the map's box and never reports what the
library draws inside it, so leave those styles as they are. A control the app adds inside the map (a custom
Leaflet control) is not checked either: style it with the app's tokens by hand.

## Components

These are primitives. None of them is a page frame: the page's layout is composed for what the
app does (hops-design "Layout: qualities, not a frame"), and each component is used where that
layout needs it.

| Class | What |
|---|---|
| `button.mode` | the mode button, quiet, wherever the layout puts it |
| `.display` (`.label`, `.figure` with `.unit` parts) | the headline figure at display size; a `.unit` wears the accent |
| `.split` of two or more children, then `.parts` | the headline's parts as one bar by share (`style="flex: <value>"`), its legend under it; two parts take the two series colours, three or more take context, and the part the finding names carries `.focus` in both |
| `.chips` of `.chip` (`.av` initials, a value) | who or what the numbers belong to |
| `.sheet`, `.sheet > .end`, `.mark-1` to `.mark-3` | the output as an object, paper on the page's own ground: a `.stage` around it has no fill, and only `.stage.photo` gives it a ground; `.sheet.page` reserves a page's height for a page-shaped output; `.end` sits at its bottom; a mark tints a value on it: `.mark-1` the headline value (chart focus), `.mark-2` and `.mark-3` its two parts, in the colours of `.split`; a control that acts on the sheet (a find box, a legend) sits above it |
| `.thumbs` of `button.thumb` | the other objects, small; `aria-selected` on the open one |
| `.drop` | a file drop: the primary button, then a drawing or two words |
| `.badge`, `.badge.accent` | an attribute of a row as a pill |
| `.share > *` | a row's share of the total (`style="width: <n>%"`) |
| `tr.clickable`, `aria-selected` | a row that opens something: it gives on a click, the chosen one is a tinted band |
| `.stats` of `.stat` (`.label`, `.value`) | key figures in one divided row; `.value.accent`, `.value.danger` |
| `.charts` of `figure` (`figcaption` with `.finding` and `.unit`, `.chart > canvas`, `.numbers`, `.source`) | charts side by side, stacked when narrow, height reserved |
| `.table-wrap > table`, `td.num`, `td.id` | records; numbers right-aligned, tabular; a slight zebra and a row hover; a shade on the side that scrolls. `rowsTable(tbody, rows, columns, { empty })` from `app.js` writes the rows, `td.num` for a number, and the empty sentence |
| `.bar` (`.track`, `.fill`, `.fill.mid`, `.fill.high`, `.num`) | a score in a row |
| `.status`, `.status.high` | a dot and a word |
| `form`, `label`, `input`, `select`, `textarea`, `button`, `button.secondary` | one primary `button` per view, every other action `button.secondary`; each labelled with what it does |
| `.tabs` of `button.tab`, each with a `[role="tabpanel"]` | the views of an app with more than one, the lead view first; the selected tab is underlined in the accent |
| `form.ask` with a `textarea` and a `button` | a question box the width of its container; grows from two lines to a cap |
| `.loading`, `.empty`, `.error` | first load, no data, a failure in words; `load()` from `hops.js` places them and adds `.retry` |
| `[aria-busy="true"]` | a list being reloaded, kept and dimmed |
| `.card` | the one boxed level, for content that must stand apart |
| `.toolbar` (`.count`, `input[type="search"]`, a select, `button.secondary`) | above what it acts on: `20 of 1,204`, search, filters, export; 32px controls |
| `table.dense`, `th > button.sort`, `aria-sort` | a dense table; a sortable header, its arrow on the sorted column |
| `tr[aria-selected="true"]` | the chosen row: a tint and a full outline |
| `main.workbench > section + aside.inspector` | records left, the selected record's inspector right; stacked below 60rem |
| `.inspector .sections > details > summary + dl.props` (`dt`, `dd`, `dd.num`, `dd.id`) | the inspector's sections of properties: a label column and values |
| `kbd` | a key in a hint |
| `.verdict` (`.label`, `.figure`, `.class`), `.reasons > li` (a label, `.track > .fill`, `.fill.down`, `.num`) | a model's answer on its sheet, and what moved it |
| `form > .fields > label` (a span, an input or select) | a form of fields, two columns when there is room, its button under them |
| `.sheet.wide` | a chart or a form as the output object, at its own size |
| `.source` | the muted source line under a chart, a result or a page |
| `.stage.photo` (`static/img/cover.jpg`), `.foot > .credit` | a photo as the stage's ground, its credit in the foot (images.md) |
| `footer.foot > span.made` | the "Made in Hopsable" mark, quiet muted text right after `main`; hidden while `main` holds only the start's title, description and mode button; a page published through Hopsable carries the host's mark and drops this one |

Tabs and the question box are copied as they are, never rebuilt from buttons or a bare
`textarea`: a filled button is an action, not a tab.

```html
<div class="tabs" role="tablist" aria-label="Views">
  <button class="tab" role="tab" type="button" id="tab-overview" aria-controls="panel-overview" aria-selected="true">Overview</button>
  <button class="tab" role="tab" type="button" id="tab-ask" aria-controls="panel-ask" aria-selected="false" tabindex="-1">Ask</button>
</div>
<div role="tabpanel" id="panel-overview" aria-labelledby="tab-overview"></div>
<div role="tabpanel" id="panel-ask" aria-labelledby="tab-ask" hidden>
  <form class="ask">
    <textarea name="question" aria-label="Question" placeholder="Ask about the data" required></textarea>
    <button type="submit">Ask</button>
  </form>
</div>
```

The skeleton's `static/app.js` selects a tab on click and on the arrow keys, Home and End, and
shows the panel its `aria-controls` names: keep those lines when writing the app's own code. The
app listens for `click` on a tab to load its panel.

A part the skeleton lacks is composed from these tokens and the spacing scale, in `app.css`
after the skeleton's rules.

Motion is in `app.css`: buttons and `.clickable` give on a click, and `.sheet.swap` rises when
its content is replaced (remove and re-add `swap`). It runs only after the user's first press
(`.acted` on `<html>`, set by `app.js`), so a load or a reload moves nothing.

Text follows hops-design: it says what is, and every paragraph takes its container's width.
`main` and `.sheet` hold the only max widths.

## The look check

In Hopsable, the `look` tool renders the live app in headless Chromium at 600 and 900px wide
in the light mode and reports, as text: layout problems (text past its box, overlapping boxes, clipped labels,
large gaps, sideways scrolling), script errors and failed requests, and every colour or font
the page uses that is not in hops-design. Call it once the first full page is written and before
each deploy, and fix all it reports; never script a browser to check the layout.

With `steps`, look first uses the page as the user would, at 900px only, and reports the page's
text after them. Steps are a JSON list of up to 10, run in order; the first that fails ends them
and is named by its number. Each step is `{"do": ..., "target": ..., "text": ...}`:

| `do` | `target` | `text` |
|---|---|---|
| `fill` | a CSS selector of the field | what to type |
| `select` | a CSS selector of the `<select>` | the option's label or value |
| `click` | a CSS selector | |
| `press` | a key, e.g. `Enter` | |
| `wait` | a text the page shows, never a selector; up to 60 s, it stops 2 s after a script error or a failed call | |

```json
[{"do": "fill", "target": "#q", "text": "acme"},
 {"do": "click", "target": "#go"},
 {"do": "wait", "target": "Results"}]
```

Wait for a fixed text of the answer (a heading, a column name), never for text a model writes.
`deploy_app` takes the same `steps` and runs them on the deployed page.

After `deploy_app`, Hopsable loads the deployed page through the Hopsworks proxy and flags any
`api/` call the page makes that is answered with an HTML page or a non-2xx status: the sign of an
absolute `/api/...` fetch, which reaches Hopsworks instead of the app.
