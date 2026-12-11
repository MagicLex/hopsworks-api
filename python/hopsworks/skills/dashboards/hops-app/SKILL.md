---
name: hops-app
description: Use when writing Streamlit, Flask, Gradio, Node.js or custom apps
  for Hopsworks, deploying from HopsFS or Git, migrating legacy apps off
  `APP_BASE_URL_PATH`, or managing app routing/readiness, monitoring, and
  public sharing. Auto-invoke when user wants to create a dashboard, deploy a
  Python or Node.js app to Hopsworks, configure app routing/readiness, or
  access the feature store from an app. Input an app source + env + memory;
  output a running app and its URL.
---

# Hopsworks apps

Hopsworks runs web apps as managed apps backed by a Hopsworks job, sourced from
HopsFS or a Git repository. The app type (`app_kind`) decides how it starts:

| Kind | App file | Started as | Port |
|---|---|---|---|
| `STREAMLIT` | `.py` | `streamlit run <file>` | 8501, fixed |
| `FLASK` (5.2+) | `.py` with an `app` object | `flask --app <file> run --host 0.0.0.0 --port $APP_PORT` | `app_port`, default 8080 |
| `GRADIO` (5.2+) | `.py` that calls `demo.launch()` | `python <file>`; `GRADIO_SERVER_NAME`/`GRADIO_SERVER_PORT`/`GRADIO_ROOT_PATH` are set | `app_port`, default 8080 |
| `NODEJS` (5.2+) | `.js`, `.mjs`, `.cjs`, `.ts`, `.mts` | `node <file>`; `PORT` and `HOST` are set | `app_port`, default 8080 |
| `CUSTOM` (default) | optional | your `entrypoint_command` | `app_port`, default 8080 |

Every kind but `CUSTOM` is **launched from its app file** with a command Hopsworks
generates: no `entrypoint_command`, and a git-backed app gives the file as
`entrypoint_script` relative to the repository root. A Streamlit app is a
**UI / consumer of the FTI pipelines**, not a pipeline: it reads features and
predictions written by the feature, training, and inference pipelines and presents
them, or predicts through the model's deployment (an embedded model only through its
feature view). A custom app is any other
web service (FastAPI, Django, any WSGI/ASGI server) that binds to `0.0.0.0` and the
injected `$APP_PORT`. Node.js apps get their dependencies from the npm packages
installed in the environment (see [hops-environments](../../platform/hops-environments/SKILL.md),
*npm packages*): nothing is `npm install`ed at app start. `hops app deploy`
installs package.json `dependencies`, at package-lock.json's versions, into
`<name>-app-env`, and never uploads `node_modules`. `<name>-app-env` is a clone of
`python-agent-pipeline`, an agent environment: it runs apps, and Hopsworks
refuses a job on it (error 300021).

`hops app deploy` puts the app in `Resources/apps/<name>/`, so any member of the
project can start it, and records a hash of the folder in the app; a start runs
a copy of the folder only when it matches, so a file someone else writes there
fails the next start until a redeploy. An app runs as whoever starts it, like a
job. It reads its folder once at start: keep data in the project's datasets or
the feature store, never in the app's folder.

## Contract

- **Input:** an app (Streamlit, Flask, Gradio, Node.js or custom) + environment + memory.
- **Output:** a running app and its URL.
- **Pre-condition:** the app source is available in HopsFS or Git (project-relative path for the SDK, HopsFS-absolute for the CLI).

## Smoke-test (cheap pre/post-flight)

```bash
hops app list                 # apps + state; verify RUNNING/serving after
hops app info <name>          # detail (id, type, source, monitoring state and routes, public link on/off)
hops app url <name>           # the app URL
hops app start <name>         # start a stopped app
hops app stop <name>          # stop a running app
hops app logs <name>          # logs: the pod's last 1000 lines while running, the archived files once stopped
hops app delete <name> --yes  # non-interactive
```

`hops app create <name> --path /Projects/<backing name>/Users/<user>/app.py --entrypoint-command "python app.py" --start`
creates, starts, and waits for serving in one call. It takes a **HopsFS-absolute**
path, while the SDK `create_app(app_path=...)` takes a **project-relative** one
(`Users/<username>/app.py`); each surface rejects the other's form. Routing and
readiness are `--app-base-path` and `--readiness-probe-path`. `logs` / `redeploy`
may be absent on older deployed `hops` binaries. A name in use is refused with
HTTP 412; `--overwrite` (SDK `overwrite=True`) replaces that app or job with the
new options: its id, URL and public link stay, and an option not given goes back to
its default. It can also change the kind. `hops app deploy <name> <dir> --replace`
changes a deployed app's kind, file or environment and keeps its other settings.

An app that calls an LLM uses a model of the project's LLM gateway, never an endpoint
or API key of its own: `project.get_model_serving().get_workload_llm_client()` returns
an OpenAI client and the model's name, authenticated with the app's own serving key.
The app follows the project default model unless it is created with another,
`--llm <source>:<id>` (SDK: `create_app(llm={"source", "id"})`), a model listed by
`project.get_model_serving().get_llm_models()`.

## Ask the user (only when state is ambiguous)

- Does the app need **custom libraries** not in `python-app-pipeline`? If so, clone the env and install `app-requirements.txt` ([references/libraries.md](references/libraries.md)).
- Does the app come from **HopsFS or Git**? If Git, ask for `git_url`, `git_provider`, and (if needed) `git_branch` plus the entrypoint.
- Should a git-backed app **auto-redeploy** on new commits (`git_auto_redeploy=True`)? It only applies to git-backed apps.
- What **memory / cores** should the app get? Unset = the cluster default (`pythonapp_memory`/`pythonapp_cores`).
- Does the app still depend on `APP_BASE_URL_PATH`? Then it is a **migration** task (see **Routing and readiness**); confirm whether the code can switch to root routing.
- Does the app need **monitoring** narrowed to specific routes? Monitoring is on by default and routes are optional.
- Does the app need **public access**? Public sharing of any app kind is feature-flagged; only ask for it when the platform has it enabled.
- Does the app keep **its own state** (sessions, notes, agent memory)? Database access is on by default (`db_access=True`): the project's online feature store database is created at start and `MYSQL_*` variables are injected. The app connects as its own database user, reads the project database, and writes only the tables it creates with `app.create_table()` (Hopsworks runs the DDL and stores them on disk, or in memory with `in_memory=True`), which are dropped with the app; whoever starts it, it can do the same. Pass `db_access=False` for an app that needs no database. Details in **hops-app-db**.
- **Before deleting:** `app.delete()` / `hops app delete --yes` tears down the app irreversibly; confirm the exact name with the user, and never tear down an app you created as a side effect (temp or test ones included) unless they asked.

## Routing and readiness

The browser URL is always the proxy mount point
`/hopsworks-api/pythonapp/{backing name}/{appName}/` (the project's backing name,
not its display name). Hopsworks owns that prefix
and forwards requests to the app container, so **write new apps as if they run
at `/`** and do not read `APP_BASE_URL_PATH`.

- The proxy forwards the browser mount, rewrites some HTML/CSS links, and preserves redirects. It does **not** rewrite arbitrary JavaScript string literals or client-side `fetch("/api/...")` calls; build API and asset URLs from the app mount, or derive the base path from `X-Forwarded-Prefix` / framework support (Next.js: a mount-aware `basePath` / `assetPrefix`).
- Readiness is separate from routing: Streamlit probes `/_stcore/health`, every other kind probes `/`, and `readinessProbePath` overrides the probe path (`/health` for a Flask or Node.js app that does not serve `/`).

**Legacy apps** (created before the `App base path` migration, or still reading
`APP_BASE_URL_PATH`) can stay on `Compatibility prefix` only as a bridge. To
migrate: make route decorators use `/` (or the app's own subpath) instead of
`APP_BASE_URL_PATH` and build browser URLs from the mount; in the app settings
dialog set `Proxy routing mode` to `Root routing` and `App base path` to the
public mount you want (`/` or `/myapp`); keep the readiness path separate (custom
apps `/` or `/health`, Streamlit `/_stcore/health` or `/<base>/_stcore/health`);
then delete any code that still builds absolute links from `APP_BASE_URL_PATH`.

## References

Read the one a step needs, with `hops skills info hops-app references/<file>` (or from this
skill's `references/` directory):

- [references/hops-app-built.md](references/hops-app-built.md): the app `/hops app` and
  **hops-app-builder** make, a Node.js server ([references/trino_js/](references/trino_js/))
  with the UI of [references/app_skeleton/](references/app_skeleton/), or its Python `app.py`
  when Python is asked or needed (a worked app in [references/app_example/](references/app_example/)),
  and `hops app deploy`.
- [references/images.md](references/images.md): one royalty-free photo on the stage, when the
  app's subject is a thing a photo shows.
- [references/data.md](references/data.md): reading feature groups (Trino by default), a model or
  a deployment from the app, and Trino from a JavaScript app.
- [references/look.md](references/look.md): the hops-design tokens and components in the
  skeleton's `app.css`, among them underline tabs (`.tabs`, `.tab`) and the question box
  (`form.ask`), and the look check.
- [references/frameworks.md](references/frameworks.md): writing a Streamlit, Flask, Gradio,
  Node.js or custom app by hand, the Streamlit theme, and Streamlit caching.
- [references/libraries.md](references/libraries.md): a library the environment lacks, or a
  pickled model.
- [references/git.md](references/git.md): an app whose source is a git repository.

## Natural language in an app

An app never calls a model, the LLM gateway or a provider API itself. A question box, a translator from questions to queries or dashboards, or a summary a model writes is an **agent deployment** (the agent piece, `hops agent init`, on the project's LLM gateway: traced, evaluated, its model calls metered to the project), and the app's server sends each question to it:

```python
agent = project.get_agent_serving().get_agent("shop")
reply = agent.chat(question, conversation_id=conversation_id, timeout=120)
```

In a Node app the server calls `chat("shop", question, conversationId)` from its start ([references/data.md](references/data.md), Reading through the SDK from a JavaScript app). The same call runs in a local run and in the deployed app. A reply the agent returns as JSON (a query, rows) is parsed and checked like any input before the app runs or shows it. The page shows a reply with `renderMarkdown(element, reply.text)` from the skeleton's `static/app.js` (sanitized Markdown, tables and code included), never as text or through `innerHTML`; an app made before it copies the helper and the skeleton's two vendor `<script>` tags in `index.html`.

## A chat app for an agent (5.3+)

For a chat page in front of an **agent deployment**, do not write one: every agent can have a ready-made chat app, and it already handles what a hand-written one gets wrong (who is chatting, keeping each person's conversations apart, no serving key in the browser, the agent's questions, feedback, attachments, waking an agent that scales to zero).

```python
agent = project.get_agent_serving().get_agent("support")
app = agent.create_chat_app()  # app "support_chat", started; or deploy_agent(..., chat_app=True)
```

Members open it with their Hopsworks login; `app.make_public()` shares it with anyone holding the link. Branding without code: the app's `CHAT_TITLE`, `CHAT_WELCOME`, `CHAT_ACCENT_COLOR`, `CHAT_LOGO_URL` and `CHAT_THEME_DIR` variables (details in **hops-agent-deployment**).

To change its page, layout or server, **customize** it rather than starting over:

```bash
hops app chat-template support_chat        # the template, in a new folder
hops app deploy support_chat support_chat  # after editing: the chat app's name, then the folder
```

The template is a `server.mjs` on the image's `@hopsworks/agent-chat` package, a React page in `web/` and `theme.css`. **Read the folder's `AGENTS.md` before changing anything**: it lists the extension points (`<HopsworksChat />` slots and parts, `startChatApp()` options, a `routes` hook given who is asking) and what must stay the package's. The deploy seals the folder with the hash of its files and restarts the app on that copy; it refuses a package.json that lists packages, since the app runs on its image's. A `server.mjs` that fails to load fails the start: read `hops app logs <chat app>`. An app that already has a page of its own can hold the chat instead (`create_app(..., agent=agent)` + `hopsworks-agent-chat` beside its server): see **hops-agent-chat**.

## Fix loop

When the app fails to start, stops serving, or a smoke test fails:

1. `hops app logs <name>`: read the error and name the cause in one line.
2. A cause that one change fixes and the next deploy checks (a typo, an import,
   a route, one missing pin in `app-requirements.txt`; out of memory: run
   `hops app create` again once, with the app's options, `--overwrite` and `--memory <MB>`, and say so): fix it without asking, then
   `hops app deploy <name> <dir>` (push, for a git-backed app) and rerun the
   smoke tests. One fix per cause, at most three fixes in a run. Never a workaround in the code.
3. A cause that needs more (another environment, an install into an environment
   beyond the app's `app-requirements.txt`, a library stack such as torch, a
   probe job, a second deploy path), a deploy that fails again for the same cause,
   or a fourth cause: stop the
   app (`hops app stop <name>`) and stop there, with the cause, the last lines of
   the logs, the next step and what it costs (minutes, new assets).

**Edit** changes the source as asked, updates the docstring, runs
`hops app deploy` and reruns the smoke tests. **Delete** confirms the exact name, runs
`hops app delete <name> --yes`, and removes the source directory. Hopsworks
removes an app's cloned environment once nothing uses it.

## Creating and running the app

```python
import hopsworks

project = hopsworks.login()
apps = project.get_app_api()

app = apps.create_app(
    name="my_dashboard",
    app_path="Users/<username>/app.py",   # project-relative (CLI --path is HopsFS-absolute)
    entrypoint_command="python app.py",   # a CUSTOM app, the default kind
    environment="python-app-pipeline",    # or the clone from references/libraries.md
    memory=2048,                          # MB
    cores=1.0,
    db_access=True,                       # default: project database created at start, MYSQL_* injected
)

app.run(await_serving=True)   # blocks until ready; await_serving=False returns immediately
if app.serving:
    print(f"App URL: {app.app_url}")
```

A git-backed app leaves `app_path` unset: [references/git.md](references/git.md).

## Lifecycle and states

```python
app.run(await_serving=True)
print(app.get_url())
app.redeploy()                # re-clone / re-read the source and restart
app.stop()
app.delete()

apps.get_apps()               # list; each has .job_id, .name, .state, .serving
app = apps.get_app("my_dashboard")
```

| State | Meaning |
|---|---|
| `INITIALIZING` | starting up |
| `RUNNING` | container running; check `serving` for readiness |
| `STOPPED` / `FINISHED` | ended normally (stopped by the user / exited) |
| `KILLED` / `FAILED` | ended abnormally (the SDK treats both, plus `INITIALIZATION_FAILED` etc., as failures) |

An app is accessible only when `state == "RUNNING"` **and** `serving == True`.

## Monitoring

Monitoring is enabled by default. Leave routes empty for the default
ignored-path behaviour, or add routes to narrow the signal:

```python
monitoringConfig = {
    "enabled": True,
    "routes": [
        {"path": "/api", "matchType": "prefix"},     # matchType: prefix | exact
        {"path": "/predict", "matchType": "exact"},
    ],
}
```

Streamlit ignores `/_stcore/health`, `/_stcore/host-config`, `/_stcore/stream`
and `/static` by default. Custom apps should leave framework noise (`/static`,
`/docs`, `/openapi.json`, `/redoc`, `/favicon.ico`) out of the monitored routes
unless you want it counted.

## Next Steps

- Read features in the app: **hops-fg** / **hops-fv**. Query via SQL: **hops-trino-sql**.
- App state, or SQL against the online store from inside the pod: **hops-app-db**.
- Dashboards instead of an app: **hops-superset**.
