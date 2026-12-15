---
name: hops-design
description: "The Hopsworks look and the layout rules for every visual an agent builds on Hopsworks: apps (Streamlit, custom HTML/JS), Superset dashboards, charts, tables and record lists. Force into context when designing or styling an app or dashboard, choosing colors, fonts or spacing, laying out a UI that sits in a narrow column beside a chat, or showing records, numbers, statuses or charts. Reference companion to hops-app and hops-superset."
---

# Hopsworks design

## Concept
An app or dashboard built on Hopsworks opens inside the Hopsworks UI, often in a
narrow panel beside a chat. It reads as part of the platform, and it has to make the
user want to use it: a page that is only clean looks unfinished. The page shows its
best result first, then the data and the actions on it; it does not explain itself.

The bar is a screen a product team would ship: one an Adobe product could carry or Dribbble could
feature, never a demo. It is a balance: each detail earns its place against the time to build the
app and the time the page takes to show.

Decide in this order, and let the earlier win a conflict:

1. **Appeal.** The first screen is composed and shows the app's best result large.
2. **Function.** Every action and list is obvious and one step away.
3. **Capability.** Detail (ids, hashes, raw values, logs) is present and visually quiet.

## Key facts / rules

### Layout: qualities, not a frame
This skill and the hops-app skeleton give primitives (tokens, themes, the type scale, the
components in hops-app `references/look.md`) and the qualities below. They give no page frame:
no fixed title band, no hero on one side and stage on the other, no layout to copy. Each app's
layout is composed from what the app does, so two apps for different jobs never share one:

- a camera app opens on the camera view, the answer drawn on or beside it;
- a document tool opens on the document, its tools where they act on it;
- a record viewer opens on the record, its history and neighbours around it;
- a dashboard opens on its finding and the charts behind it;
- a form or calculator opens on the form, the result beside or under it.

Every first screen meets these qualities:

- **It shows what the app is for at once.** The app's main object or result leads, at a size
  that makes it the first thing read. A headline number takes a display figure (`.display`); an
  output is shown as an object (the invoice as a page, the prediction as a card, a camera
  frame with its marks), never a description of one.
- **Always a lead visual, fitted to its use.** The output, the camera feed or the chart that
  answers the app's question, at full or partial width by what the app is for.
- **It breathes.** Room around the lead visual; nothing packed to fit more.
- **More than one view is split, never stacked.** An app with more to show than its lead view
  (its history, a breakdown, the raw rows, a second task) gives each view a tab (`.tabs`) or a
  page of its own (its own route): the first view holds the lead visual and what answers the
  app's main question, the rest is one click away. The first screen never stacks every
  section down one long page.
- **It reads as crafted.** A product team's screen, not a demo (Concept).
- **Controls sit where they act**, next to the thing they change, none for their own sake.
- **Everything aligns (Contrast, Repetition, Alignment, Proximity).** Nothing is placed
  arbitrarily: every element lines up with another on one grid. Widths, heights and gaps come
  from one scale (the spacing tokens, the grid's columns), inner padding too, the same on
  matching sides. Content edges line up across neighbouring blocks: a card's inner edge meets
  the text edge beside it. Siblings in a row share their top and bottom edges: a card beside a
  taller column grows to its height or the column is shortened, never left ending partway down.
- **Nothing to fill.** A space that needs filling takes a design element computed from the
  data (a split bar, a share bar, chips with initials, small thumbnails of the other objects,
  a chart), never a sentence. No consultant copy.

A chat app is the exception: an agent's chat app (hops-agent-chat, `@hopsworks/agent-chat`)
keeps its chat frame, the conversation and its composer.
- A photo only where the subject is a thing a photo shows (a place, a product, food): one,
  royalty-free, as the stage's ground behind the output, downloaded into the app with its
  source and licence (hops-app `references/images.md`). Never a stock photo of people,
  offices or "data".
- The title names the app once. One line under it at most, eight words or fewer.

### Professional by default
Every app is a real product for real work, never a toy. Fast and efficient, yes; jolly or toy
styling, no. A playful look (emoji, large type, loud colour) is built only when the user asks
for it, and only as far as they ask.

- **Icons, not emoji.** No emoji as an icon, bullet, status or decoration: not in a title, a
  label, a list or beside a result. An icon is a Lucide glyph (lucide.dev, ISC licence; the
  skeleton carries none), inline SVG at text size in the muted colour, and only where it helps
  find or tell apart (an action, a file type); otherwise none. A result is named in words or shown as the object itself.
- **Display type at a restrained scale.** The display size is for one figure, a number. A
  result that is a word or a name (a class, a sign, a category) is a heading: from the title
  size up to twice the body size. A monospace face (the heading face of themes D and I) never
  sets a word at display size.
- **Every size comes from the type scale** (Hierarchy and copy), none in between or above.
- **A label and its value never touch.** At least one spacing step between them, the label
  muted, above or before its value; the pairs of one row share their baseline and edges
  (`.stats`).
- **Focus rings on keyboard focus only** (`:focus-visible`), never at rest, on load or after
  a click, in the theme's accent.

What reads as amateur, never in the default look:
- an emoji as an icon, or a large emoji above or beside a result;
- a word at display size, in any face;
- a number glued to its label ("Confidence64.7%");
- a focus ring or a glow on a control at rest;
- several accent colours, a gradient, a shadow on every card;
- centred paragraphs, decorative dividers, exclamation marks in copy.

### Tokens (hopsworks-front)

An app built in Hopsable takes the same token names with the values of one of five themes, picked
by purpose or at random: [references/themes.md](references/themes.md). A working tool (many
records, an inspector, filters across charts) also follows
[references/complex-ui.md](references/complex-ui.md).

| Token | Light | Dark | Use |
|---|---|---|---|
| background | `#ffffff` | `#0b0d10` | the page and every surface |
| muted | `#f7f7f7` | `#14171b` | a tinted region, an input, a hovered row |
| border | `#e5e5e5` | `#262a30` | hairlines: dividers, table rules, inputs |
| text | `#252525` | `#ececec` | body and headings |
| muted text | `#737373` | `#9a9fa6` | labels, metadata, units, timestamps |
| accent | `#1eb182` | `#1eb182` | the one primary action, the selection, a positive state |
| accent soft | `#e6f2ee` | `#12261f` | the background of a selected or positive item |
| paper | `#ffffff` | `#1c2026` | an output shown as an object on the page (`.sheet`, `.thumb`) |
| paper border | `#e5e5e5` | `#2c3138` | hairlines on paper |
| danger | `#e7000b` | `#ff6467` | errors and destructive actions only |
| warn | `#e0a100` | `#e0a100` | the middle band of a score bar; never text |
| radius | `10px` (controls `8px`) | | a child's radius is at most its parent's |
| font | `Inter, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif` | | everything |
| mono | `"IBM Plex Mono", ui-monospace, monospace` | | code, ids, paths, SQL |

- Two modes, always: the page follows the system's `prefers-color-scheme` and carries a
  mode button that overrides it, wherever the app's own layout puts it; the pick is stored and applied before the first paint.
  Every colour, space, radius and font is a token variable, never a literal, so one rule
  serves both modes and every theme. An output shown as an
  object (a document page) is paper: white in light, one step above the page in dark,
  never a light box on a dark page.
- No panel on a fill of its own colour: the output object (`.sheet`, a chart, a card) sits on
  the page's own ground, never inside a tinted panel (a box in a box). A photo ground
  (`.stage.photo`) is the one exception. A texture behind other content (a grid, crosses,
  rules) is drawn in the border token on its own ground, never a literal colour: a faint
  texture one step off the ground in both modes (about 1.25:1), never a line that reads as
  content.
- Accent sparingly: one filled accent button per view, its primary action; every other
  button in that view is secondary, an upload, export or second step included. Also the
  current selection and a positive status. Everything else is neutral grey.
- Every button looks like a button at rest, before any hover: the primary filled, every
  other action outlined (the skeleton's `button.secondary`), never text styled as a link or
  plain words that turn out to be clickable. Its label says what it does, a verb and its
  object ("Score deal", "Download CSV"); an icon-only button carries a visible label or a
  `title` naming its action, and its icon matches it. A link that navigates is underlined.
- No accent line on one edge of a rounded box (a coloured top, left or bottom border on a
  tile or card). Identity is a small swatch beside the label; emphasis is a full tint or
  a full outline.
- Tabs are text on a hairline with the selected tab underlined in the accent, never filled buttons; a question box is a full-width `textarea` with its button in one border. Copy `.tabs` and `form.ask` from the skeleton (hops-app `references/look.md`).
- A `select` drops the native arrow (`appearance: none`) and draws its own muted chevron with extra right padding; copy the `select` rule from the skeleton's `app.css` so the arrow never sits against the border.
- No colour gradients, no emoji (Professional by default), no logo badge.

### Surfaces and nesting
- No shadow unless it means "floats above the page": a popover, a menu, a sticky
  toolbar over scrolling content, and the one output object (`.sheet`). Cards, panels
  and buttons are flat.
- A white page. Sections are grouped by spacing and at most a hairline between
  them, never a bordered card per section; a filter bar sits above what it
  filters, not in a box of its own.
- Use fewer borders. Group with spacing first, then a muted tint, then a hairline
  divider; a bordered box is the last option.
- One level of box by default. A second level is justified only for:
  - foreign content: an iframe, a code block, a rendered file, a chart canvas;
  - an alert or callout that must stand apart from the flow;
  - a group that spacing cannot show, such as a form beside unrelated content;
  - items that are the content itself, such as nodes in a graph.
- Never a box around a list or table that already has row rules, and never a list or
  table squeezed into a small box.

### Vertical rhythm (narrow column beside a chat)
- One column that stacks. Every grid column is `minmax(0, 1fr)`; a table scrolls
  inside its own wrapper (`overflow-x: auto`), never the page.
- Check the layout at about 600px and 900px wide.
- One spacing scale (4, 8, 12, 16, 24, 32px). Related things sit closer together
  than unrelated ones; a section gap is at least twice the gap inside a section.
- Let it breathe: never pack a view tighter to fit more on it. Too much for one view is
  split: views of the same records take `.tabs`, another task takes a page of its own (its
  own route). One view answers one question.
- Controls where the data invites them (a picker, a filter, a sort, a range), above what
  they act on; none for their own sake.
- Content changes size; the layout does not. Every region that loads or swaps content
  has its size reserved, so nothing around it moves on a load, a reload, a refresh or a
  selection: keep the old content dimmed until the new arrives, reserve the scrollbar
  gutter, size placeholders like the content, give a swapped object a fixed frame.
- No empty gaps: space is reserved only for content that will load into it, at
  that content's size.

### Hierarchy and copy
- Three type sizes per view, plus at most one display figure: titles 16 to 20px,
  body 15px, labels and metadata 12 to 14px, the display figure 40 to 76px and only for a
  number. Nothing under 12px. Emphasise by de-emphasising the rest (muted text), not
  by adding sizes or colors.
- Show, do not tell: no intro paragraph, no "This dashboard shows...", no
  marketing copy. A heading names the thing; the numbers and charts speak.
- Labels are short nouns. Units sit with the number (`42 ms`, `1.2k rows`).
- Text says what is. Never consultant copy: no filler or consultant words ("overview of", "leverage", "insights",
  "seamless"), no line that says what the page already shows ("Results appear here"), no label
  that repeats the heading beside it.
- No text for its own sake. Delete the sentence: if the user can still act, it stays
  deleted. Never say what a click will do when the layout shows it ("Select one to read
  it above").
- A text block takes its container's width: no `max-width` or `ch` cap on a paragraph or
  heading, no `text-wrap: balance`. Only the page column (`main`) and an output object
  sized as what it is (a page) have a max width.
- Never wrap a label, a value or a heading inside a narrow box it does not need: give it
  the width, or one line with an ellipsis and its full text in `title`.

### Motion
- Every click answers: a button presses in and springs back, a row gives a little, a
  selection settles, a mode change fades. Short (0.05 to 0.35s), from the skeleton's
  `app.css`.
- Motion answers an action, never a load: nothing animates when the page loads or
  reloads, and it opens in its final position, mode included.
- None under `prefers-reduced-motion`.

### Records: lists and tables
- Records of one kind go in a list or a table, never a grid of cards. Cards are for
  mixed content to browse.
- A list row: one label line, one muted metadata line. Fixed positions in every row.
- A table: text left-aligned, numbers right-aligned with
  `font-variant-numeric: tabular-nums`, never centered. Header in muted text, always on
  a hairline. Every row shows a hover, and rows alternate with a slight tint (the
  skeleton's `table`).
- Status is a dot plus a word (`● materialized`), never color alone. An attribute of a
  row (a rate, a type, a plan) may be a pill (`.badge`); a state is not.
- Names sharing a prefix wrap to two lines rather than truncate; when a value must be
  cut, keep its full text in a `title`.
- One or two row actions inline; more go in a menu. Every row leads somewhere.
- Say when only part is shown: `20 of 1,204`, with a link to the rest.

### Numbers and stats
- A headline figure is a display figure. The other key figures are one row
  of stats separated by hairlines, not one box each (muted label, value, optional muted
  delta or context), or the parts of the headline as one split bar with its legend. Three
  parts or more follow "Three categories or more" below: the part the finding names in focus.
- A value never overflows its cell: every column `minmax(0, 1fr)` with
  `min-width: 0`, the value sized to the cell (`font-size: clamp(...)` in container
  units), on one line, cut with an ellipsis and its full text in `title` past the
  smallest size. Check the longest figure the data can produce (`$1,803,299.12`).
- Tabular numerals wherever numbers line up or update.

### Charts
A chart tells one finding at a glance and keeps every number readable. Each rule rests on
the research in [references/chart-research.md](references/chart-research.md).

- **Library.** A charting library, never hand-drawn SVG: Chart.js in a custom app (the
  hops-app skeleton's `static/vendor/` and `static/chart-theme.js`), Superset's charts in a
  dashboard, matplotlib or seaborn in Python.
- **Form.** The form follows the relationship shown (FT Visual Vocabulary): ranking and part
  to whole as sorted bars, change over time as a line, a distribution as a histogram or dot
  plot, two measures as a scatter. A line is straight between its points, never a curve
  (the hops-app chart helper draws it so). Position and length on a common scale carry every
  comparison, never area or angle. Any other form (pie, donut, treemap, map, Sankey) is used
  where it fits better: a pie or donut shows the parts of one total, at most five slices,
  sorted clockwise from 12 o'clock, each labelled with its value.
- **Title.** States the finding in a sentence with its number ("Average risk rose 4.2 points
  in 14 days"), computed from the data when the chart is drawn. A chart whose data changes
  under it with no code to recompute the title (a Superset chart, a chart the user filters)
  titles its question instead ("Is risk going up?") and puts the number beside it: a big
  number or a stat in the same row. Sentence case, left-aligned.
- **Subtitle.** One muted line under the title: what is drawn and its unit ("Average churn
  risk per day, %"). A value axis that does not start at zero says so here.
- **Annotation.** The main chart of a page carries at least one note on the chart, next to
  the mark it is about, that restates the finding in words ("Peak after the price change").
  Italic, muted text, a 1px leader to the mark.
- **Zero.** Bars start at zero. A line may start elsewhere when its subtitle says so.
- **Time.** A line over time has an x axis scaled by time, never one step per point: two
  points a minute apart sit a minute apart. The line breaks where the data stops and is never
  drawn across the gap. The title and the subtitle are computed from the points drawn: the
  change from the first drawn point to the last, the span named as drawn ("last 6 min"),
  never a fixed window the data does not fill (the hops-app helper: `time`).
- **Direct labels.** Every bar carries its value at its end; every line carries its name and
  last value at its right end. Labels stay at least 18px apart; when they would collide,
  the less important one drops. Bars closer than 18px (a long list or a time series in
  horizontal bars) and stacked segments carry no value labels (`hopsLabels: false`): the
  `Numbers` table holds the values. Change over time is a line or vertical bars, never
  horizontal bars.
- **Legend.** Only with two colour classes or more, and in addition to direct labels:
  identity is never carried by colour alone.
- **Colour by meaning.** Grey (`chart context`) for every context mark, a reference bar or
  average included and named by its label; the focus colour (`chart focus`) for the one mark
  the title names; two series of equal standing take `chart series 1` and `chart series 2`;
  `danger` only for a threshold breach, with the threshold labelled. No other categorical
  colour. Text never wears a series colour: a swatch beside it carries identity.
- **Three categories or more.** Never one colour each, and never a stack of them per row or
  day: the chart shows the category the finding names in focus and the rest in context, or one
  small chart per category on the same scale. When the user asks for a stack or a colour per
  category, up to four take `chart series 1`, `chart series 2`, `chart focus` and `chart context`,
  largest first, with a legend and direct labels; past four, the three largest keep theirs and
  the rest are one `Other` in `chart context`.
- **Colour checks.** Every chart colour reaches 3:1 on its background, and each pair that can
  meet in one chart differs by OKLab ΔE 8 or more in normal, protan and deutan vision. The
  chart tokens below pass both; a new colour is checked the same way before use.
- **Numbers.** Tabular figures, thousands grouped, the unit once per label (`42 ms`,
  `1.2k rows`), the same decimals across one chart.
- **Text size.** Chart text is drawn at its real pixel size, 12px minimum, never in a scaled
  SVG or image that shrinks it on a phone.
- **Height.** The chart takes its container's width and a fixed height, the same at every
  width, reserved before the data arrives: nothing on the page moves.
- **Narrow widths.** Below 600px a chart keeps its message and drops density: linear forms
  only (a pie or radial chart becomes sorted bars), long category labels go above their bar
  (horizontal bars), tick labels thin out before values drop. Tick labels are never rotated
  and never clipped at the edges.
- **Grid and frame.** Light 1px solid gridlines on the value axis only, never dashed; no 3D,
  shadow, gradient or background fill. An area is its line plus a fill of the same colour at
  about 12% opacity; a closed shape with no fill renders black.
- **Same scale** on charts meant to be compared.
- **Table view.** Every chart has its numbers in a table one click away (a `Numbers`
  disclosure under the chart in an app; Superset's "View as table"). The tooltip enhances
  and is never the only way to read a value.
- **Source line.** Every chart ends with its source in muted small text: the feature group,
  view or model it reads (`Source: telco_churn_predictions v2`).
- **Motion.** A short entry (400ms) on first draw only, none on a data refresh, none under
  `prefers-reduced-motion`. Hover and touch states show the exact value.

#### Chart colours

| Token | Light | Dark | Use |
|---|---|---|---|
| chart focus | `#1b7d5e` | `#1eb182` | the one mark the title names |
| chart context | `#8a8a8a` | `#7a7a7a` | every other mark, references, averages |
| chart series 1 | `#186781` | `#41b7dc` | the first of two equal series |
| chart series 2 | `#8449bb` | `#9b51e0` | the second of two equal series |
| danger | `#e7000b` | `#e7000b` | a threshold breach only |

Light values reach 3:1 on the page `#ffffff` and on the muted `#f5f5f5`; dark values on the
dark page `#0b0d10` and dark muted `#14171b` (the lowest is danger on muted, 3.77:1), and on the
Hopsworks dark card `#171717` and dark muted `#262626`. The closest pair is chart focus and chart
context under protan vision, ΔE 8.4. Chart focus is a darker step of the accent: the accent itself
is 2.74:1 on white, under the 3:1 a mark needs, so buttons keep `#1eb182` and marks use
`#1b7d5e`. The skeleton's `chart-theme.js` holds both columns and recolours drawn charts when the mode changes.

## Docs
- Refactoring UI, "use fewer borders": https://www.refactoringui.com/
- NN/g, common region and cards: https://www.nngroup.com/articles/common-region/ ,
  https://www.nngroup.com/articles/cards-component/
- Vercel Web Interface Guidelines: https://vercel.com/design/guidelines

## Related skills
- [hops-app](../hops-app/SKILL.md): the app skeleton, whose `static/app.css` and
  `chart-theme.js` carry these tokens and the components built from them
  (`references/look.md`); a Streamlit theme in `references/frameworks.md`.
- [hops-superset](../hops-superset/SKILL.md): dashboards and charts in Superset.
- [hops-reqs](../../ml/hops-reqs/SKILL.md): `charts.py` draws a model's registry charts
  in matplotlib with these tokens; [hops-train](../../ml/hops-train/SKILL.md),
  [hops-eda](../../ml/hops-eda/SKILL.md), [hops-monitoring](../../ml/hops-monitoring/SKILL.md)
  and [hops-analytics](../../data/hops-analytics/SKILL.md) chart the same way.
