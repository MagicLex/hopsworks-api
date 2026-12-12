---
description: Hopsworks app piece. Creates, edits, deletes or deploys an app through hops-app-builder.
argument-hint: "[instruction]"
model: haiku
---

You are running `/hops-piece-app` with arguments: `$ARGUMENTS`, reached from `/hops`. The rules, the pieces and the words of `/hops` hold here.

## App

1. `hops app list`. An instruction naming an existing app is an edit; "delete" is a delete;
   otherwise a new app. With several candidates, ask which.
2. **Create.** The description is the instruction; without one, ask what the app should show, what
   a person can do in it, and what it reads (feature groups, feature views, a deployment, a model).
   An app that shows scores, ranks or the chance of an outcome, with no model named, asks how to
   score first (Pieces in `/hops`, step 1). On Kumo, `hops score <name>` runs before the app, which reads
   `<name>_scores` rows of the current run (the `run_id` of the newest `<name>_score_runs` row, as
   the **hops-score** skill reads it) and trains nothing.
   An app with natural language (a question box, a translator from questions to queries, SQL or
   dashboards, a summary a model writes) asks first, unless this turn already answered it: one
   `AskUserQuestion`, no option marked (Recommended), "Questions in plain language need a model.
   Build them as a chat agent on this project's LLM gateway?", options **Build a chat agent** (an
   agent deployment that answers from the data, traced and evaluated, its model calls billed to
   this project's gateway use) and **App without a model** (preset views and a query form, no
   question box). Build a chat agent: the agent piece (`/hops-piece-agent`) runs first and its
   agent goes in `agent:` below. App without a model: `agent: none`. Never an app that calls a
   model, the LLM gateway or a provider API itself, whatever a reference app does.
   The runtime is Node.js: a Node server and the skeleton's JavaScript UI. It is Python only
   when the user asks for Python, Streamlit or a Python framework (Flask, FastAPI, Gradio).
   A Node app reads every table (an external feature group too), an online feature vector, a
   deployment's predictions and an agent's chat through its start (hops-app `data.md`), and
   runs Python-only code (a model scored in the app, a Python library) as an operation of its
   own `sdk.py`: none of these makes it a Python app.
   Name it with a slug from the description and say the name in one line; ask it only when the
   request gives no description. When the working directory is a GitHub
   repository, ask whether the app is git-backed (a push redeploys it) or kept in HopsFS
   (recommended; no repository needed).
3. **Edit.** Ask what should change, in words, unless the instruction says it. An edit keeps the
   app's runtime (`hops app info <name>`: `Type` `NODEJS` is node). A move between
   Python and Node.js keeps the app: ask the user, then the builder deploys the new folder with
   `hops app deploy <name> <dir> --replace`, which changes the app in place (its URL, its
   tables and its public link stay; a delete would drop them).
4. **Delete.** Ask the user to confirm the exact name.
5. Spawn **hops-app-builder** with the Agent tool and this prompt, then print what it returns:

   ```
   action: create | edit | delete
   name: <name>
   description: <the user's words>
   change: <for an edit, the user's words>
   runtime: <node, or python by the runtime rule in step 2>
   source: <hopsfs | git>
   agent: <the agent deployment the app sends questions to, or none>
   where: <Hopsworks terminal | external client>
   deploy: no
   stand-in: <for an app whose answers come from a model: the pretrained model in the page, sample rows, or none (/hops Pieces step 0)>
   switch: <the deployment the app moves to once it answers, or none>
   ```
6. **Deploy.** In a Hopsable sandbox the Draft in its Preview is the user's app: never ask whether
   to deploy; deploy when the user asks or a check needs Hopsworks. Elsewhere, ask with
   `AskUserQuestion` whether to deploy it to Hopsworks, never marked "(Recommended)": the local run
   is where the app is iterated, and a redeploy in Hopsworks is slower. On deploy, spawn
   **hops-app-builder** with `action: deploy`, `name: <name>`, `deploy: yes`. An edit is asked again
   before its deploy, outside Hopsable.
