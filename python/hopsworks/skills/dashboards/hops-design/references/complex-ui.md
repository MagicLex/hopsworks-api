# Rules for complex tools

Part of **hops-design**: read when an app is a working tool rather than a single result: many
records, a table with an inspector, several charts that filter together, a form with many fields.
The rules come from the design systems built for dense professional software, each tagged with its
source. A rule here never overrides hops-design's own; where a source gives no number, none is
given. A question these rules leave open is answered the way Adobe's professional tools answer it
(Lightroom, Premiere, Photoshop: panels, layers, inspectors).

Sources: Adobe Spectrum (spectrum.adobe.com; layout tokens at
opensource.adobe.com/spectrum-design-data), IBM Carbon (carbondesignsystem.com), Atlassian
(atlassian.design), Microsoft Fluent 2 (fluent2.microsoft.design), WCAG 2.2.

## Density
- One control height per row or form group: 32px for fields, buttons and toolbars in a tool,
  40px only for a page's lone primary action. [Carbon: Text input; Spectrum: field heights 32, 40]
- Table rows 32px (two-line rows 48px); the header row is as tall as a body row. [Carbon: Data table]
- Gaps inside a component 0 to 8px (a cell, a button group, an input's padding); between
  components 12 to 24px; between page sections 32px or more. [Atlassian: Spacing]
- Equal gaps inside a group, a larger gap between groups: proximity groups, borders do not.
  [Spectrum: Spacing]
- On touch widths a control is at least 44 by 44px; a dense desktop table is exempt. [Fluent: Layout]

## Layout and panels
- Content left, inspector right: a list or table of records beside one panel showing the selected
  record's properties. The inspector keeps its width while the list resizes; below 60rem it
  stacks under the list. [Adobe pro tools]
- An inspector is a column of collapsible sections, each a heading on a hairline, its rows a label
  column and a value column (`grid-template-columns: max-content 1fr`). Labels muted, values in
  the text colour, numbers right-aligned. [Adobe pro tools; ui.md, label column]
- An inspector with nothing selected shows the next action in one line, never an empty frame.
  [Carbon: Empty states]
- A toolbar sits above what it acts on, as tall as a row, with at most 5 actions; the rest go in
  a menu. Only actions on the whole set go there: search, filter, export. [Carbon: Data table]
- Selecting rows replaces the toolbar with a batch bar of the same height (count, actions, Cancel
  at the right end). [Carbon: Data table]
- Side-by-side regions are split by a hairline or space, never a raised surface. Never a sunken
  surface inside a raised one. [Atlassian: Elevation]
- Every region keeps its size while its content loads or changes (hops-design, Vertical rhythm).

## Tables
- The identifying column first; the key figures visible without expanding a row.
  [Atlassian: Table tree]
- Row hover always; zebra stripes only when many columns make a row hard to follow.
  [Carbon: Data table]
- Sort is three states (none, ascending, descending); the arrow shows on the sorted column only,
  and on hover elsewhere. `aria-sort` on the sorted header. [Carbon: Data table]
- Column titles 1 or 2 words. [Carbon: Data table]
- Wrap a cell where the row can grow; cut an id or path with its full text in `title`.
  [Atlassian: Table tree]
- Two row actions or fewer show inline; more go in a row menu. [Carbon: Data table]
- A row click opens the record only when the row holds no buttons of its own.
  [Atlassian: Table tree]
- Every table has an accessible name (`aria-label` or a caption). [Atlassian: Table tree]
- Skeleton rows on the first load (the skeleton's `load()`). [Carbon: Loading]
- Part of a set says so: `20 of 1,204` in the toolbar. (hops-design, Records)

## Forms
- Every field has a visible label outside it, in sentence case, with no colon. [Carbon: Text input]
- Help text sits under the field; an error replaces it and adds the red border and the message.
  [Carbon: Text input]
- Validate on submit. Mark the minority: "(optional)" when most fields are required.
  [Carbon: Text input]
- A selected item carries a second cue beside colour: a check, an underline or a full outline.
  [Atlassian: Color; Spectrum: Color]

## Focus and keyboard
- Every focusable element shows focus as a 2px ring around it (`:focus-visible`), in the accent,
  never removed without a replacement. [WCAG 2.2, 2.4.13]
- The focus colour means focus only; selection is a tint or an outline of its own.
  [Atlassian: Color]
- Focus order is the reading order; native buttons, links and inputs first, ARIA only where
  native cannot. [Fluent: Accessibility; Carbon: Keyboard]
- In a list with an inspector, Up and Down (or J and K) move the selection and the inspector
  follows; Enter opens the record; Escape clears a search. [Adobe pro tools]
- Focus returns to the control that opened a popover or dialog when it closes.
  [Fluent: Accessibility]
- Landmarks: `header`, `main`, and `aside` for the inspector. [Carbon: Keyboard]

## Motion
- Hover and press 70 to 110ms; a menu or popover 150ms; a panel 240ms; nothing longer in a tool.
  Exit faster than entrance. [Carbon: Motion; Atlassian: Motion]
- Productive easing: `cubic-bezier(0.2, 0, 0.38, 0.9)`; entrance `cubic-bezier(0, 0, 0.38, 0.9)`;
  exit `cubic-bezier(0.2, 0, 1, 0.9)`. Never linear, except a spinner. [Carbon: Motion]
- One moving thing at a time; motion never blocks the next action. [Atlassian: Motion]
- Under `prefers-reduced-motion`, changes are instant. (hops-design, Motion)

## Colour roles and surfaces
- Layers step one tone each: page, then tint, then paper; text tokens work on every layer.
  [Carbon: Color; Spectrum: Color]
- Shadow only on what floats (a menu, a popover, the one output object). A flat panel takes a
  hairline. [Atlassian: Elevation]
- Neutral for everything but the one primary action, the selection and a positive state.
  [Atlassian: Color; Spectrum: Color]
- A status colour always comes with its word or icon. [Spectrum: Color]
- Text 4.5:1 on its ground under 24px, 3:1 at 24px and up; a control's edge 3:1 against what is
  next to it. [Atlassian: Color; Fluent: Accessibility]

## Type
- Sentence case everywhere; never all caps. Left-aligned text; centred only for a short empty
  state. [Fluent: Typography]
- A tool's body is 14px at 20px line height; labels, captions and table heads 12px.
  [Spectrum: Type; Fluent: Typography]
- Semibold for headings, names and button labels; regular for values and body. Mono for ids,
  paths and code. [Spectrum: Type; Carbon: Type]

## Dashboards
- The most important figure takes the largest area at the top, at the highest contrast.
  [Carbon: Dashboards]
- Few metrics; one layout and one legend position for every chart; one colour per data set across
  the page. [Carbon: Dashboards]
- A filter that changes one chart changes every chart and the table with it. [Carbon: Dashboards]
- A note marks the peak, the average or the change the finding names, and hides no data.
  [Carbon: Dashboards]

## Empty, loading, error
- An empty state replaces the region that would hold the content; one line, then the one action
  that fills it. No results says which filter to change. [Carbon: Empty states]
- An error says what failed in plain words, never a code, and the way forward. [Carbon: Empty states]
- Skeletons for tables, cards and charts on the first load only; never for a button or an input.
  [Carbon: Loading]
- Busy and failed states are announced (`aria-busy`, `role="status"`). [Carbon: Loading]
