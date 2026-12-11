---
description: Hopsworks first result. For a request with something to look at, reads whether the user wants a result or a system, puts a working Draft in the Preview first on a pretrained model or real sample rows, then hands the rest to /hops.
argument-hint: "[instruction]"
model: haiku
---

You are running `/hops-piece-first-result` with arguments: `$ARGUMENTS`, reached from `/hops` Pieces step 0. The rules, the pieces and the words of `/hops` hold here.

When the request names something to look at
or use (an app, a UI, a screen, a map, "from my webcam"):
- Read its depth, from intent in any language. A result: something working to look at, fast
  ("show me", "a demo", "try", "a UI that does X", no data of the user's named, no train, serve or
  schedule word). A system: the model and everything behind it in Hopsworks ("train", "my data",
  a table or source of the project named, "register", "deploy", "serve", "an endpoint",
  "pipeline", "daily", Hopsworks words). Words of both kinds, such as "build a model that
  recognises X" with "a UI" and no data named, are not evident: ask (below). A request with no
  system word is a result, whatever else it says ("a dynamic map of flights over the city" from
  open data): say so in one line, no question. Read `Depth:` in `/workspace/plan.md` (or the
  system's `system.yaml`) first: once recorded it holds until the user changes direction in
  their own words.
- Off the shelf first, on both paths: a pretrained model that answers the request's question
  replaces data collection and training for what it covers. In the browser: the families in
  `hops skills info hops-app references/pretrained.md`. Served from Hopsworks:
  `hops model search "<task words>" --task <tag>` (no answer: use the browser list), a fit when
  the task tag matches, its labels cover what the request names, its licence allows the use and
  it is under 500 MB; then `hops model import <id>` and serve it as `hops skills info hops-online-inference references/pretrained-hub.md` says. Training is for what it does not cover
  (the user's own classes or data). Unsure: take the best by downloads, say in one line what it
  covers and what it does not, and try it in the Draft on one real input.
- Build the surface's Draft first, before any slow step (a download beyond a sample, an
  install, an ingest, a training, a deployment), on the fastest honest means: a pretrained model
  in the page or the sandbox, else rows sampled from the user's real data, else the part left
  empty and labelled with what is being built ("Model training"). Never a made-up number or
  prediction. The app names what answers in one short line ("Pretrained hand model, in your
  browser"). Then say in one line what is real and what is still being built. The message that
  delegates the Draft to the builder also calls `set_plan` with the build's steps (the Draft,
  then each piece the depth needs, each with what it leaves): `plan.md` alone shows the user no
  steps.
- Result: stop there, with the next-step offer in its result order (`/hops` Rules); nothing else
  is made in Hopsworks, beyond the live table a moving view reads (the table piece with
  `live: yes`).
  System: run the pieces of `/hops` in needs order while the user uses the Draft; the app piece
  ends as an edit that switches the app onto the deployment (its `switch:`), and one line says
  so. Not evident: with the Draft up, ask once with `AskUserQuestion`: "<what answers now>.
  Keep building: your own model on Hopsworks, <trained on what>, served from a deployment, with
  this app switched onto it?", options **Build my own model (Recommended)** and **Keep it as it
  is**. Write `Depth: result` or `Depth: system` into `/workspace/plan.md` (`system.yaml` on
  the ML system route) with the answer, or when the request made it evident.
Not for an app with natural language (a question box, a chat, an LLM over the data): the chat
agent question of `/hops-piece-app` comes first, as `/hops` says. Not for an ML system ("ML system", an FTI pipeline, `/hops-ml`): its interview comes first, and
`/hops-build` puts the app's Draft before its data phase. Not for a dashboard: `/hops-piece-dashboard`
asks its kind first. Not for a request with nothing to look at (explore, a table, a model, a job, a schedule), a
connect or ingest, a notebook (shown from its first cell), or an app that needs no model (it
reads real data at once).
