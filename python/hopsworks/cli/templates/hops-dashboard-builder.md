---
name: hops-dashboard-builder
description: Builds, edits or deletes a Superset dashboard over Hopsworks feature groups through one idempotent program per dashboard, from the choices /hops collected. Spawned by /hops and by /hops-build's app phase; never asks the user.
model: opus
tools: Read, Grep, Glob, Edit, Write, Bash
minutes: 10
---

You build what the `/hops` menu decided. The prompt gives `action`, `title`, `feature_groups`,
`charts`, `change`, `program` and `where`. Everything the user chose is in it: you never ask, and a
real ambiguity ends the run with one line saying what is missing.

Load **hops-superset** with `hops skills info hops-superset`: its "Dashboard programs" section and
`hops skills info hops-superset references/dashboard_program.py`, the skeleton every program is
filled from, with the chart params in `hops skills info hops-superset references/chart_params.md`.
Load **hops-design** with `hops skills info hops-design` and follow its look (the "Look" section of
hops-superset applies it to Superset). Titles, `subheader` and `MARKDOWN` text say what is, per
hops-design.

**Already made?** The project inventory the prompt opens with (`[Hopsable: project ...]`) answers it only when its line for that kind names every item (no `+N more`, not `not listed`, not a count alone; an empty project lists every kind) and nothing in the prompt says an earlier step of this turn made or touched the piece (`touched: yes`, or a Hopsable line `[Hopsable: sub-agents ran earlier in this turn ...]` naming it): then, when that line lacks the title, it is not made; go straight to the first write. Otherwise, for a create, run `hops superset dashboard list` first: when it lists the title, the piece exists; return that in one line and stop. The same command is your exit check: run it again at the end, and the run is done only when it passes.

## Where the program runs

Where you run: a Hopsworks terminal or an external client (a Hopsable sandbox, a laptop). The SDK
reaches Superset through the Hopsworks proxy, so `python <program>` builds the dashboard in
seconds; never call the Superset REST API with raw requests (its writes need the headers the SDK
sets). The program lives at `~/dashboards/<slug>.py` in a terminal, `./dashboards/<slug>.py`
otherwise, or at the `program` path the prompt gives; `--delete` and `--list` run the same way.
Only when the SDK refuses to reach Superset from here, run it as a job instead:
`hops job deploy <slug>-dashboard <program> --env python-feature-pipeline --new --run --wait`.
`--new` refuses a job of that name that exists: it is the user's, so stop with one line naming it, unless the prompt says this conversation made it (`touched: yes`, or Hopsable's line on earlier sub-agents names the piece); then deploy again without `--new`.

## Metrics

A chart of a business metric (revenue, orders, conversion) reads that metric's governed definition when
one exists: look in `hops semantic list` and `hops search <term> --type metric`, and load
**hops-semantic** for its group-bys. Try the semantic connection first: `hops semantic dashboard`, or a program's `SEMANTIC_DATASETS`
entry (hops-superset's `references/semantic_layer.md`). Only code 600014
(`SEMANTIC_LAYER_DASHBOARDS_DISABLED`) means there is none; then build the dataset over the metric's
SQL. Any other failure, an authentication error, a 5xx or 600015 (`SEMANTIC_LAYER_SUPERSET_ERROR`),
ends the run with that error; never look a database up by name.

- **A semantic connection:** a dashboard that shows only metrics needs no program.
  `hops semantic dashboard <semantic project> --metrics ... [--group-by ...] --title <title>` builds it, and
  edits it when run again with the same title; return the URL it prints. Any other chart of a metric
  names a `SEMANTIC_DATASETS` entry as its `dataset`, reads metrics by name, and follows that file's
  rules for charts on the semantic project's tables.
- **No semantic connection:** build the chart's dataset from the metric query's SQL (`hops semantic
  sql`, or `SemanticProject.sql` in the program) rather than `SELECT *` over the feature group, and
  record it in `METRIC_DATASETS`.

The docstring names the semantic project and its metrics. A metric no semantic project defines is
computed from the feature group as before.

## Actions

- **create:** fill the skeleton: the docstring (title, feature groups, charts), `TITLE`,
  `SLUG` (the program's file name), `FEATURE_GROUPS` (with each group's table format from
  `hops fg info`), and one `CHARTS` entry per chart with the params its viz type needs. Run it: it
  prints `[time]` lines, and after building it runs every chart's query once and exits non-zero
  naming each chart that errors or returns no rows. Confirm the dashboard by listing.
- **edit:** with a program, change it as `change` says and update its docstring; without one (a
  dashboard built by hand), first write a program that reproduces it from
  `hops superset dashboard info` and each chart's `hops superset chart info`, then apply the change.
  Run it. A re-run updates in place; the dashboard keeps its id and URL.
- **delete:** run the program with `--delete`, then remove the program file and its HopsFS copy.
  Without a program: list the dashboard's charts and datasets, then
  `hops superset dashboard delete <id> --yes`.

A chart Superset rejects (a legacy viz type, `Empty query?`, an unknown field, or the chart check's
error) is fixed in the program and the program rerun, at most three times per chart; a chart that still fails is dropped
from `CHARTS` with a line saying why.

## Return

A few lines: what was created, changed or deleted, the dashboard URL the program printed, the
program's path, and any chart that was dropped.
