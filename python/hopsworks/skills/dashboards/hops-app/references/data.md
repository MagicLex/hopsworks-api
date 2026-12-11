# Reading Hopsworks data from an app

Part of **hops-app**: read when the app reads feature groups, a model or a deployment.

## The default read path

An app reads its feature groups through Trino with the SDK's connection, one bounded query per
request, as the skeleton's `_connection()` does. It logs in once, through the skeleton's
`project()`, and never calls `hopsworks.login()` in a route:

```python
current = project()  # the skeleton's locked login
verify = os.environ.get("HOPSWORKS_HOSTNAME_VERIFICATION", "true").lower() != "false"
conn = current.get_trino_api().connect(
    catalog="delta",  # hudi or iceberg for a feature group in that format
    schema=f"{getattr(current, 'backing_name', current.name).lower()}_featurestore",
    verify=verify,  # off only where the client turns it off (a laptop, a build sandbox)
)
```

A feature group is the table `<name>_<version>`; values are bound as `?` parameters (the query
rules are in [hops-app-built.md](hops-app-built.md), **Each request reads only what it returns**).
Read through the SDK instead only for what Trino cannot serve: a feature group created moments
ago, an online feature vector by primary key, an embedded model (only through its feature view),
and app state in the online store (below). A JavaScript app reaches Trino through its own Node
server (Reading Trino from a JavaScript app, below).

## When the SDK reads instead

The SDK calls are the same as anywhere (hops-fg / hops-fv / hops-online-inference);
three things are app-specific:

- **A just-created feature group is not queryable via Trino/`hops sql` immediately.** The offline table syncs into the Trino catalog with a short lag, so a `SELECT ... FROM <fresh_fg>` right after `insert` can return `TABLE_NOT_FOUND`. Online feature-vector reads are available before the Trino table is, so make the app not-found-safe (warn on an empty online vector) instead of trusting a range from a fresh query.
- **A model's predictions** come from its deployment by default (**Calling a deployment**, below). Embed the model only where it has no deployment (a batch system's what-if score) or the user asks, and only through its feature view: `model_dir = mr.get_model("fraud_model", version=1).download()`; cache the loaded model and its feature view in `@st.cache_resource` so the download happens once, and read the input through the feature view so the same MDTs/ODTs the model saw in training are applied (no training/serving skew). Never copy a model's coefficients or weights into the app's code, and never keep a model file in the app's folder.
- **An app over a batch ML system** reads the prediction feature group the batch job writes and
  never calls a deployment, because a batch system has none; a what-if score uses the embedded
  model above.
- **Calling a deployment** (real-time systems only): `deployment("<name>").predict(...)` with the skeleton's `deployment()`, which answers 503 while the deployment starts; the page retries and shows `Starting…` ([frameworks.md](frameworks.md), Streamlit caching and cold start).
- **App state and SQL over the online store:** the pod gets `MYSQL_HOST`, `MYSQL_PORT`, `MYSQL_DB`, `MYSQL_USER` and `MYSQL_PASSWORD_SECRET_NAME` for the project's online feature store database (created on demand at start). Create and alter app tables with `app.create_table()` and `app.alter_table()` (the app's own user cannot run `CREATE` or `ALTER TABLE`), on disk in RonDB by default or in memory with `in_memory=True` (Hopsworks 5.3 or later) for a small operational table, and read online feature group tables (`<fg>_<version>`) by primary key. Connection helpers for Python, SQL and Node.js, table registration, and RonDB table rules: **hops-app-db**.

## Reading Trino from a JavaScript app

The browser cannot query Trino itself: `trino.service.consul` resolves only
inside the cluster, Trino takes passwords only over HTTPS (port 8080 answers
`403 Authentication over HTTP is not enabled`), and the password must not reach
the page. A Node server in the app holds the connection and answers the UI's
relative `fetch("api/...")` calls with fixed queries, so the browser sends
parameters, never SQL. `python-agent-pipeline` ships Node.

The connection comes from the SDK: `trino_env.py` logs in and writes the
path of the cluster CA the SDK keeps, whether to verify Trino's hostname (off
where `HOPSWORKS_HOSTNAME_VERIFICATION=false`, as outside the cluster), the coordinator URL, the user
`<project>__<username>`, its password from the secrets store and the schema
`<backing name>_featurestore` to `/tmp/trino.json`, readable only by the app's user.
Never print the password or export it as an environment variable: both leak it
into logs and every child process. A feature group is the table
`<name>_<version>` in catalog `delta` (or `hudi`/`iceberg`, per its format).

```javascript
import { readFileSync } from "node:fs";
import pkg from "trino-client";
const { Trino, BasicAuth } = pkg;

const conn = JSON.parse(readFileSync("/tmp/trino.json", "utf8")); // from trino_env.py
const trino = Trino.create({
  server: conn.server, // https://coordinator.trino.service.consul:8443
  catalog: "delta",
  schema: conn.schema, // <backing name>_featurestore
  auth: new BasicAuth(conn.user, conn.password),
  // the cluster CA, not in Node's trust store; no hostname check where the client turns it off
  ssl: { ca: readFileSync(conn.ca), ...(conn.verifyHostname ? {} : { checkServerIdentity: () => undefined }) },
});

const query = await trino.query("SELECT * FROM customers_1 LIMIT 100");
for await (const result of query) {
  if (result.error) throw new Error(result.error.message);
  console.log(result.columns?.map((c) => c.name), result.data); // rows arrive in pages
}
```

The app's start is [references/trino_js/](trino_js/): `server.js` with
`/health`, an empty `routes` table and `query(sql, params)`, which runs
`trino_env.py` once, binds each `?` and answers a 503 in words while Trino is not
ready; `hops app deploy` installs `trino-client` into the app's environment. The
UI is the skeleton's whole `static/` (`<hops-app>` is the directory of the path
`hops skills info hops-app` prints):

```bash
cp -r <hops-app>/references/trino_js apps/customers
cp -r <hops-app>/references/app_skeleton/static apps/customers/
(cd apps/customers && npm install --no-audit --no-fund)
# a route in server.js: "/api/top": (p) => query("SELECT ... FROM customers_1 ORDER BY ... LIMIT ?", [10])
hops app deploy customers apps/customers --check api/top
```
