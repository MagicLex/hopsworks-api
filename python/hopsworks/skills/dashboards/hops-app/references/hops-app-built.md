# Apps built by `/hops app`

Part of **hops-app**: the contract **hops-app-builder** follows, read for every app made from the skeleton.

`/hops app` turns a description in natural language into a running app from
[references/app_skeleton/](app_skeleton/), a blank frame that names the app (`app.py` with `/health`, the page and
the Trino helpers; `static/` with the look, the chart theme, Chart.js, and marked and DOMPurify
for an agent's reply). `static/hops.js`, `static/chart-theme.js`
and `static/vendor/` are the skeleton's own files: an app never edits them, and before an existing
app is changed they are replaced with the skeleton's current copy. A worked app to read is
[references/app_example/](app_example/):

- **Shape.** A `NODEJS` app by default: [references/trino_js/](trino_js/)'s
  `server.js` (package.json `main`) serves a JSON API under `/api` and the
  skeleton's static UI from `static/` (`index.html`, `app.js` as plain ES
  modules, `app.css`, `hops.js`, the chart theme, `vendor/`) in one process on
  `process.env.PORT`, with `/health` for the readiness probe; its `query()`
  reads Trino. A `custom` Python app instead when the user asks for Python, or
  when the server needs the Hopsworks Python SDK or a Python-only library in its
  process (a model deployment's predictions, an agent's chat, an online feature
  vector, an external feature group, a model scored in the app): `app.py`
  (FastAPI) serves the same routes and the same `static/` on `0.0.0.0:$APP_PORT`.
  No build step and no CDN, because the app runs air-gapped;
  every URL in the UI is relative (`fetch("api/top")`, `src="static/app.js"`),
  and `index.html` adds the trailing slash relative URLs need under the proxy
  mount. A framework that needs a build (React, Vue, Svelte) is built where the
  agent runs and its output deployed. A data view with no
  custom interaction is a Superset dashboard (hops-superset), not an app. Streamlit only
  when the user names it.
- **Look.** The skeleton's `app.css` carries the Hopsworks tokens; extend it,
  following [hops-design](../../hops-design/SKILL.md) (a first screen that shows the best
  result large, the output as an object, records in tables or lists, two colour modes,
  a small motion on every click, no text for its own sake).
- **Starting is not an error.** Every route reaches Hopsworks through `project()` (one locked
  login with retries, never reset) and `deployment()`; a read that fails is a 503 from
  `unavailable()` with words for the user, and the exception goes to the log only. The page
  loads through `static/hops.js` (`load`, `getJSON`, `postJSON`), the skeleton's file: skeleton
  lines, retries while the band says `Starting…`, then a short error with Retry.
- **Nothing moves on interaction.** A list or panel that reloads (a filter, a
  selection) keeps its current content, dimmed with `aria-busy`, until the new
  content replaces it; placeholders only on the first load. The skeleton's
  `app.css` reserves the scrollbar gutter, so content that shrinks for a moment
  never shifts the page sideways.
- **Charts are Chart.js**, vendored in `static/vendor/chart.umd.min.js` (MIT,
  licence beside it) and set once by `static/chart-theme.js` to the hops-design
  chart rules: focus and context colours, bars from zero, direct value labels, one
  note on the chart (`hopsNote`), horizontal bars and no pie below 600px. Each chart
  is a `figure` whose caption states the finding with its number and a unit line,
  then the `.chart` box that fixes its height, a `Numbers` table and a source line
  (look.md, Charts); `hopsChart.draw` draws it and fills the table. The example
  draws a line over time and bars by category. Never hand-drawn SVG, never a CDN.
- **Nothing spills sideways.** A table goes in the skeleton's `.table-wrap`, which
  scrolls it inside its own frame (`contain: inline-size` keeps its width out of
  the layout around it), and every grid the app adds gives its columns
  `minmax(0, …)` (`grid-template-columns: minmax(0, 1fr)`): a plain `1fr` or
  implicit column grows to its widest content and pushes the page past the right
  edge of the Hopsworks app panel. Check the app at about 600px and 900px wide
  ([look.md](look.md)).
- **The description is the comment at the top of `server.js`** (with
  package.json's `description`), or the module docstring of `app.py`, updated on every
  edit, so the next edit starts from what the app is now.
- **Each request reads only what it returns.** The example's routes query the
  feature group through Trino: the latest row per entity with
  `ROW_NUMBER() OVER (PARTITION BY <id> ORDER BY <ts> DESC)`, the top k with
  `ORDER BY ... LIMIT ?`, one entity with `WHERE <id> = ? ORDER BY <ts> DESC
  LIMIT 1`. Values are bound as `?` parameters, never formatted into the SQL;
  `limit` is capped (`MAX_LIMIT`), and results are cached for `CACHE_SECONDS`.
  Never read a whole feature group into pandas to sort or filter it per request.
- **Where the source lives.** `./apps/<name>/` (`~/apps/<name>/` in a
  terminal), uploaded by `hops app deploy` to `Resources/apps/<name>/`,
  or a git-backed app when the working directory is a GitHub repository
  (`--git-url`, `--git-branch`, `--git-auto-redeploy`, so a push is a
  redeploy). An ML system's app keeps its source in the system's repository
  under `<slug>/app/`.
- **Environment.** `python-agent-pipeline` ships FastAPI and uvicorn. A library
  it lacks goes into `app-requirements.txt`; `hops app deploy` then runs the app
  in a clone `<name>-app-env` with the file installed.

One command deploys, from a laptop or a terminal, for a new app and for every
change after it:

```bash
hops app deploy customer-lookup apps/customer-lookup
```

It uploads the directory to `Resources/apps/customer-lookup/` (missing
folders created, files overwritten, other files removed, dotfiles and `__pycache__` skipped), clones
`python-agent-pipeline` to `customer-lookup-app-env` when the directory has
`app-requirements.txt` (installed again only when the file changed), creates the
app (`app.py` as a custom app on port 8080, readiness on `/health`) or redeploys
it, and returns once the new execution serves, the URL on the last line. A
failure exits non-zero and names the next step. `--env` picks another
environment, `--timeout` the seconds to wait (600), `--check <route>` fetches one
route of the deployed app through the Hopsworks proxy and fails the deploy on a
non-2xx answer, or on an HTML page for an `api/` route (a 502 or 503 is asked
again for up to 60 s, while a model deployment behind the app starts), and `--json` prints the app and each file's sha256.

**Smoke tests** go to the deployed app with `hops app deploy <name> <dir> --check
<route>`, one API route that reads data (`api/top`): it passes through the proxy
with a token minted from the API key, which a plain request with the key does
not (401). `hops app deploy` returning means the readiness probe on `/health`
passed on the new files; `--check` means the data answers too. In a Hopsworks terminal, whose `kubectl`
reads the project namespace, then call the page and each API route the
description implies at the pod's own address
(a terminal refuses `kubectl port-forward` and `kubectl exec`):

```bash
POD=$(kubectl get pods -o name | grep customer-lookup | head -1)
B=http://$(kubectl get "$POD" -o jsonpath='{.status.podIP}'):8080    # the app's port
curl -s $B/health; curl -s $B/ | head; curl -s $B/api/top
```

From an external client without `kubectl`, the readiness probe is the smoke
test, and the URL is handed to the user to open.
