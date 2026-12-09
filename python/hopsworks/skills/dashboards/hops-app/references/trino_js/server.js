/*
App description.

The description above is the app's record: `/hops app` writes it from the
user's words and updates it on every edit, so the next edit starts from what
the app is now.

A Node.js Hopsworks app: one process serving a JSON API under /api and the
skeleton's static JavaScript UI, on process.env.PORT and HOST, with /health for
the readiness probe. The UI calls the API with relative URLs, so the Hopsworks
proxy mount (/hopsworks-api/pythonapp/<backing name>/<app>/) works without the
app knowing it.

The browser never talks to Trino: trino.service.consul only resolves inside
the cluster, Trino takes passwords only over HTTPS, and the password must not
reach the page. This server holds the connection and answers the UI's
getJSON("api/...") calls with fixed queries; the browser sends parameters,
never SQL. The connection comes from trino_env.py, which writes it to a file
only this user can read: with the API key in the sandbox, with the pod's login
when deployed.
*/
import { execFile } from "node:child_process";
import { readFile } from "node:fs/promises";
import { createServer } from "node:http";
import { extname, join, normalize, sep } from "node:path";
import { promisify } from "node:util";
import pkg from "trino-client";

const { Trino, BasicAuth } = pkg;
const run = promisify(execFile);

const STATIC = join(import.meta.dirname, "static");
const CACHE_SECONDS = 30;
const CACHE_ENTRIES = 1000; // distinct queries kept, oldest dropped first
const LOGIN_TRIES = 3; // 1 s, then 2 s between tries; the page retries on top

// A 503 the page retries, then shows: `what` in words for the user, the cause in the log only.
class Unavailable extends Error {}
function unavailable(what, cause) {
  if (cause) console.warn(`${what} (${cause.stack || cause})`);
  return new Unavailable(what);
}

// The Trino client per catalog, made once: the only place the app logs in. Nothing resets it
// but a failed query, which opens the session again on the next request.
const clients = new Map();
let login = null;

async function connection() {
  login ??= (async () => {
    for (let attempt = 1; ; attempt += 1) {
      try {
        // Written by trino_env.py; the password stays out of the environment and logs.
        await run("python", [join(import.meta.dirname, "trino_env.py")]);
        return JSON.parse(await readFile(process.env.TRINO_CONNECTION || "/tmp/trino.json", "utf8"));
      } catch (error) {
        console.warn(`Login failed, try ${attempt} of ${LOGIN_TRIES}: ${error.stderr || error.message}`);
        if (attempt === LOGIN_TRIES) throw error;
        await new Promise((resolve) => setTimeout(resolve, 1000 * 2 ** (attempt - 1)));
      }
    }
  })().catch((error) => {
    login = null; // the next request logs in again
    throw error;
  });
  return login;
}

// `catalog` follows the table format: delta, hudi or iceberg.
async function trino(catalog = "delta") {
  if (!clients.has(catalog)) {
    const conn = await connection();
    clients.set(catalog, Trino.create({
      server: conn.server, // https://coordinator.trino.service.consul:8443
      catalog,
      schema: conn.schema, // <backing name>_featurestore
      auth: new BasicAuth(conn.user, conn.password),
      // The cluster CA signs Trino's certificate and is not in Node's trust store; no
      // hostname check only where the client turns it off (a laptop, a build sandbox).
      ssl: { ca: await readFile(conn.ca), ...(conn.verifyHostname ? {} : { checkServerIdentity: () => undefined }) },
    }));
  }
  return clients.get(catalog);
}

// A value bound into the SQL as a literal: numbers must be finite, text has its quotes doubled.
function literal(value) {
  if (value === null || value === undefined) return "NULL";
  if (typeof value === "number") {
    if (!Number.isFinite(value)) throw new Error(`${value} is not a number`);
    return String(value);
  }
  if (typeof value === "boolean") return value ? "TRUE" : "FALSE";
  if (value instanceof Date) return `TIMESTAMP '${value.toISOString().replace("T", " ").replace("Z", "")}'`;
  return `'${String(value).replaceAll("'", "''")}'`;
}

function bind(sql, params) {
  let i = 0;
  const out = sql.replace(/\?/g, () => {
    if (i >= params.length) throw new Error("more ? than values");
    return literal(params[i++]);
  });
  if (i !== params.length) throw new Error("more values than ?");
  return out;
}

const cache = new Map();

/*
Rows of `sql` as objects keyed by column, each `?` bound to the next value of `params`, from a
cache of CACHE_SECONDS. A failed read is a 503 the page retries; with `missingOk`, a table not
made yet reads as no rows. A feature group is the table <name>_<version>.
*/
export async function query(sql, params = [], { catalog = "delta", missingOk = false } = {}) {
  const text = bind(sql, params);
  const key = `${catalog}\n${text}`;
  const now = Date.now();
  const hit = cache.get(key);
  if (hit && hit.until > now) return hit.rows;
  let rows;
  try {
    const result = await (await trino(catalog)).query(text);
    let columns;
    rows = [];
    for await (const page of result) {
      if (page.error) throw new Error(page.error.message);
      columns ??= page.columns?.map((column) => column.name);
      for (const row of page.data ?? []) rows.push(Object.fromEntries(columns.map((c, j) => [c, row[j]])));
    }
  } catch (error) {
    if (missingOk && /TABLE_NOT_FOUND|does not exist/.test(String(error.message))) return [];
    clients.delete(catalog); // a broken Trino session is opened again; the login stays
    throw unavailable("The data is not ready yet.", error);
  }
  cache.set(key, { until: now + CACHE_SECONDS * 1000, rows });
  for (const [k, v] of cache) if (v.until <= now) cache.delete(k);
  while (cache.size > CACHE_ENTRIES) cache.delete(cache.keys().next().value);
  return rows;
}

// The app's JSON API: path -> async (params) => body. Each route reads only what it returns,
// with a bounded query, e.g.
//   "/api/top": (p) => query("SELECT name, total FROM orders_1 ORDER BY total DESC LIMIT ?", [Math.min(Number(p.get("limit")) || 10, 100)]),
const routes = {};

const TYPES = {
  ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
  ".svg": "image/svg+xml", ".json": "application/json", ".png": "image/png", ".jpg": "image/jpeg",
  ".webp": "image/webp", ".txt": "text/plain; charset=utf-8", ".md": "text/markdown; charset=utf-8",
  ".pdf": "application/pdf", ".wasm": "application/wasm",
};

function send(response, status, type, body, headers = {}) {
  response.writeHead(status, { "Content-Type": type, ...headers });
  response.end(body);
}

createServer(async (request, response) => {
  const url = new URL(request.url, "http://app");
  try {
    if (url.pathname === "/health") return send(response, 200, "application/json", '{"status":"ok"}');
    const route = routes[url.pathname];
    if (route) return send(response, 200, "application/json", JSON.stringify(await route(url.searchParams, request)));
    if (url.pathname.startsWith("/api/")) return send(response, 404, "application/json", '{"detail":"Not found."}');
    // The page, and static/ with its folders (vendor/); nothing outside static/.
    let file;
    try {
      file = url.pathname === "/" ? "index.html" : decodeURIComponent(url.pathname.replace(/^\/static\//, ""));
    } catch {
      return send(response, 404, "text/plain", "not found"); // a malformed % escape
    }
    const path = normalize(join(STATIC, file));
    if (!path.startsWith(STATIC + sep)) return send(response, 404, "text/plain", "not found");
    return send(response, 200, TYPES[extname(path)] ?? "application/octet-stream", await readFile(path));
  } catch (error) {
    if (error instanceof Unavailable) {
      return send(response, 503, "application/json", JSON.stringify({ detail: error.message }), { "Retry-After": "3" });
    }
    if (error.code === "ENOENT" || error.code === "EISDIR") return send(response, 404, "text/plain", "not found");
    console.error(error);
    return send(response, 500, "application/json", '{"detail":"Something went wrong."}');
  }
}).listen(Number(process.env.PORT || 8080), process.env.HOST || "0.0.0.0", function () {
  console.log(`Listening on ${this.address().port}`);
  // Log in while the page loads, so its first data request does not wait for it.
  connection().catch(() => {});
});
