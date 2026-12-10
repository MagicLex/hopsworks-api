# App themes

Part of **hops-design**: an app built in Hopsable wears one of five themes, so it never looks like
the Hopsable screen around it and never like another theme's app by accident. A theme is a fixed
pair of a palette and its fonts, in `static/themes/<theme>.css` of the hops-app skeleton, loaded
after `app.css`. Everything else in hops-design holds for every theme: the tokens keep their names,
only their values change.

| Theme | File | Faces | Palette | Pick it for |
|---|---|---|---|---|
| A. Warm stone | `warm-stone.css` | Inter | warm neutrals, deep green accent | no purpose of its own: it comes from the draw |
| D. Plex instrument | `plex-instrument.css` | IBM Plex Sans, Plex Mono titles and figures | graphite, signal orange accent | operations, monitoring, alerts |
| E. Manrope soft | `manrope-soft.css` | Manrope | violet-grey, indigo accent | an app for customers or the public |
| G. Editorial serif | `editorial-serif.css` | Source Serif 4 titles, Source Sans 3 | paper, oxblood accent | a report, a document, a deck |
| I. Warm terminal | `warm-terminal.css` | JetBrains Mono titles and figures, IBM Plex Sans | warm paper, dusty teal; Zenburn ground in dark | a data or engineering tool |

## The pick
- The request names a look or a colour, or its purpose is one of rows D, E, G or I: pick that
  theme. A dashboard, a business or sales app, or an app over data says nothing on its own: most
  requests are one.
- Otherwise draw one at random with `shuf` (the builder's theme command), never by habit: five apps
  in a row on one theme is the failure this rule prevents.
- A look the user asks for by name or by colour is built on the closest theme, with only the tokens
  it names changed, in `app.css` after the skeleton's rules.
- The pick is the `<link>` in `static/index.html`; an edit keeps it unless the user asks for
  another.

## What each theme sets

| Token | Use |
|---|---|
| `--bg`, `--tint`, `--line`, `--text`, `--muted` | the page, a tinted region, hairlines, text, labels |
| `--accent`, `--on-accent`, `--accent-soft` | the one primary action and its label, a selection's ground |
| `--paper`, `--paper-text`, `--paper-muted`, `--paper-line` | the output object on its stage |
| `--danger` | errors and a breach only |
| `--chart-focus`, `--chart-context`, `--chart-series-1`, `--chart-series-2` | chart marks; `chart-theme.js` reads them, so charts follow the theme and the mode |
| `--font`, `--font-head`, `--mono` | body, headings and display figures, code |

## Checks every theme passes
In both modes, by calculation (WCAG 2.2 relative luminance; OKLab ΔE under Machado 2009 protan and
deutan simulation):
- text and muted text 4.5:1 or more on the page, the tint and the paper; the accent's label 4.5:1
  on the accent; danger 4.5:1 on the page and the tint;
- every chart colour and danger 3:1 or more on the page, the tint and the paper;
- chart focus against context, the two series, and danger against focus and context: ΔE 8 or more
  in normal, protan and deutan vision.

A changed or new value passes the same checks before it ships. Fonts are SIL OFL 1.1, Latin subset,
woff2, in `static/themes/fonts/` with their licences.
