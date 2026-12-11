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
import { execFile, spawn } from "node:child_process";
import { readFile } from "node:fs/promises";
import { createServer } from "node:http";
import { extname, join, normalize, sep } from "node:path";
import { createInterface } from "node:readline";
import { promisify } from "node:util";
import pkg from "trino-client";

const { Trino, BasicAuth } = pkg;
const run = promisify(execFile);

const STATIC = join(import.meta.dirname, "static");
const CACHE_SECONDS = 30;
const CACHE_ENTRIES = 1000; // distinct queries kept, oldest dropped first
const LOGIN_TRIES = 3; // 1 s, then 2 s between tries; the page retries on top
const SDK_TIMEOUT_MS = Number(process.env.SDK_TIMEOUT_MS) || 150_000; // an agent's chat may take its 120 s
const SDK_IN_FLIGHT = 4; // sdk.py's threads: a fifth call would queue behind them
const SDK_LOGIN_WAIT_MS = 20_000; // a call waits this long for the login, which retries on its own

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

/*
The Hopsworks SDK, for what Trino cannot read: sdk.py, one child process started on first use and
kept. rows() reads an external feature group (a source read in place, which has no Trino table),
online() the online rows of a live group, vector() an online feature vector, predict() a deployment's
predictions, chat() an agent's reply.
A child that exits fails its pending calls and is started again by the next one; it exits with
this server, since its stdin closes. A call that passes SDK_TIMEOUT_MS kills the child, since the
request still holds one of its threads (a predictor that never answers would hold them all).
*/
let sdk = null;
let inFlight = 0;

function sdkProcess() {
  if (sdk) return sdk;
  const child = spawn("python", [join(import.meta.dirname, "sdk.py")], { stdio: ["pipe", "pipe", "inherit"] });
  const pending = new Map();
  let next = 0;
  let ready;
  const started = new Promise((resolve, reject) => (ready = { resolve, reject }));
  started.catch(() => {});
  const self = { child, pending, started, id: () => (next += 1) };
  createInterface({ input: child.stdout }).on("line", (line) => {
    let message;
    try {
      message = JSON.parse(line);
    } catch {
      return console.warn(`sdk.py wrote a line that is not an answer: ${line.slice(0, 200)}`);
    }
    if (message.id === null) return ready.resolve();
    const call = pending.get(message.id);
    if (!call) return;
    pending.delete(message.id);
    clearTimeout(call.timer);
    if ("error" in message) call.reject(new Error(message.error));
    else call.resolve(message.ok);
  });
  const fail = (error) => {
    if (sdk === self) sdk = null;
    ready.reject(error);
    for (const call of pending.values()) {
      clearTimeout(call.timer);
      call.reject(error);
    }
    pending.clear();
  };
  child.on("error", fail);
  child.stdin.on("error", () => {}); // a write after the child died: its exit fails the call
  child.on("exit", (code, signal) => fail(new Error(`sdk.py exited (${signal ?? code})`)));
  sdk = self;
  return sdk;
}

async function sdkCall(op, args, what) {
  if (inFlight >= SDK_IN_FLIGHT) throw unavailable(what, new Error(`${op}: ${SDK_IN_FLIGHT} calls to sdk.py already in flight`));
  inFlight += 1;
  const bridge = sdkProcess();
  try {
    let wait;
    await Promise.race([
      bridge.started,
      new Promise((_, reject) => (wait = setTimeout(() => reject(new Error("sdk.py is still logging in")), SDK_LOGIN_WAIT_MS))),
    ]).finally(() => clearTimeout(wait));
    return await new Promise((resolve, reject) => {
      const id = bridge.id();
      const timer = setTimeout(() => {
        bridge.pending.delete(id);
        reject(new Error(`${op} took more than ${SDK_TIMEOUT_MS / 1000} s; sdk.py is started again`));
        if (sdk === bridge) sdk = null; // the next call starts a new child, not this dying one
        bridge.child.kill("SIGKILL");
      }, SDK_TIMEOUT_MS);
      bridge.pending.set(id, { resolve, reject, timer });
      bridge.child.stdin.write(`${JSON.stringify({ id, op, args })}\n`);
    });
  } catch (error) {
    throw unavailable(/rows and is read in place|online rows, more than/.test(error.message) ? error.message : what, error);
  } finally {
    inFlight -= 1;
  }
}

/*
Rows of an external feature group, read through the Query Service and kept 10 min per group:
  rows("ga_traffic", 1, { filters: [{ column: "date", op: ">=", value: "2026-11-01" }],
    group_by: ["source"], metrics: [{ fn: "sum", column: "sessions", as: "sessions" }],
    order_by: [{ column: "sessions", descending: true }], limit: 20 })
filters take ==, !=, >, >=, <, <=, in; metrics count, sum, avg, min, max, count_distinct; at most
1000 records back. A group past 100,000 rows is refused with the reason in words.
*/
export function rows(group, version = 1, { columns, filters, group_by, metrics, order_by, limit } = {}) {
  return sdkCall("rows", { group, version, columns, filters, group_by, metrics, order_by, limit }, "The data is not ready yet.");
}

// The online rows of a live group (hops-fg references/live.md), the same parts as rows(), read at most every 2 s:
// online("stockholm_aircraft", 1, { order_by: [{ column: "seen_at", descending: true }], limit: 500 }).
export function online(group, version = 1, { columns, filters, group_by, metrics, order_by, limit } = {}) {
  return sdkCall("online", { group, version, columns, filters, group_by, metrics, order_by, limit }, "The live data is not ready yet.");
}

// One row of a feature view's online features, as an object: vector("customers", { customer_id: 7 }).
export function vector(view, entry, version = 1) {
  return sdkCall("vector", { view, entry, version }, "The features are not ready yet.");
}

// A deployment's predictions: predict("fraud", [[0.4, 12, 3]]) answers what the predictor returns.
export function predict(deployment, inputs) {
  return sdkCall("predict", { deployment, inputs }, "The model is not ready yet.");
}

// An agent deployment's reply: chat("shop", question, conversationId) answers { text, conversation_id }.
export function chat(agent, text, conversationId) {
  return sdkCall("chat", { agent, text, conversation_id: conversationId ?? null }, "The assistant is not ready yet.");
}

// The app's JSON API: path -> async (params) => body. Each route reads only what it returns,
// with a bounded query, e.g.
//   "/api/top": (p) => query("SELECT name, total FROM orders_1 ORDER BY total DESC LIMIT ?", [Math.min(Number(p.get("limit")) || 10, 100)]),
const routes = {};

// Browsers refuse a module script or WebAssembly served under another type (pdf.js, MediaPipe).
const TYPES = {
  ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".mjs": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8", ".map": "application/json", ".json": "application/json",
  ".wasm": "application/wasm", ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp", ".ico": "image/x-icon",
  ".woff2": "font/woff2", ".woff": "font/woff", ".ttf": "font/ttf", ".otf": "font/otf",
  ".mp4": "video/mp4", ".webm": "video/webm", ".mp3": "audio/mpeg", ".wav": "audio/wav",
  ".csv": "text/csv; charset=utf-8", ".txt": "text/plain; charset=utf-8", ".md": "text/markdown; charset=utf-8",
  ".pdf": "application/pdf",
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
    return send(response, 200, TYPES[extname(path).toLowerCase()] ?? "application/octet-stream", await readFile(path));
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
