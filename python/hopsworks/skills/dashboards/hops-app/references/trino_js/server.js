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
import { randomUUID } from "node:crypto";
import { extname, join, normalize, sep } from "node:path";
import { createInterface } from "node:readline";
import { promisify } from "node:util";
import pkg from "trino-client";
import { WebSocketServer } from "ws";

const { Trino, BasicAuth } = pkg;
const run = promisify(execFile);

const STATIC = join(import.meta.dirname, "static");
const CACHE_SECONDS = 30;
const CACHE_ENTRIES = 1000; // distinct queries kept, oldest dropped first
const LOGIN_TRIES = 3; // 1 s, then 2 s between tries; the page retries on top
const SDK_TIMEOUT_MS = Number(process.env.SDK_TIMEOUT_MS) || 150_000; // an agent's chat may take its 120 s
const SDK_IN_FLIGHT = 4; // sdk.py's threads: a fifth call would queue behind them
const SDK_LOGIN_WAIT_MS = 20_000; // a call waits this long for the login, which retries on its own
const LIVE_SOCKETS = Number(process.env.LIVE_SOCKETS) || 20; // pages following live groups at once; one more reads online() instead
const LIVE_KEPT_MS = 10_000; // a page that connects gets the rows of the last 10 s, which online() may not show yet
const LIVE_KEPT_ROWS = 2000; // and at most this many of them per group, so a bulk insert is not sent again to every page that joins
const LIVE_IDLE_MS = 60_000; // a group no page follows for this long stops its reader
const LIVE_BEHIND_BYTES = 1_000_000; // a page this far behind is closed and starts over
const LIVE_PING_MS = 30_000; // a page that does not answer a ping is gone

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
    if (message.push) return pushed(message);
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
  child.on("exit", (code, signal) => {
    fail(new Error(`sdk.py exited (${signal ?? code})`));
    for (const live of lives.values()) end(live); // its readers went with it
  });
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

/*
The rows of a live group as they are written, for a page that moves (hops-fg references/live.md):
  const live = { "/api/live": ["btc_ticks", 1, ["product_id", "price", "ticked_at"]] };
The third part names the columns a follower gets, the primary key among them. Without it every
column of the group goes to every browser that follows, whatever the app's routes show: name them
for a group that holds more than its page. One path per group.
The page opens a WebSocket on that path (follow() in static/hops.js) and gets JSON text frames:
{ start, reader } once, then { rows, deletes, reader } as sdk.py's reader pushes them and { beat, reader }
every 15 s. rows are the
group's columns, a time as ISO 8601 with its offset; deletes are primary keys. A page first gets the
rows of the last LIVE_KEPT_MS, since the online store shows a write a few seconds late.
One reader per group in this process, whatever the pages; it stops LIVE_IDLE_MS after the last page
left. At most LIVE_SOCKETS pages follow at once: the next is refused (503) and reads online() until
one leaves. Hopsworks takes 100 WebSockets per instance pod for all apps, notebooks and terminals
together, so LIVE_SOCKETS times the live apps on a pod stays under that. A reader that ends closes its pages, which connect again and start over.
*/
const lives = new Map();
let following = 0;

function pushed(message) {
  const live = lives.get(`${message.group}\n${message.version}`);
  if (!live || live.reader !== message.reader) return;
  if (message.push === "end") return end(live);
  const now = Date.now();
  const beat = message.push === "beat";
  const frame = JSON.stringify(beat ? { beat: true, reader: message.reader } : { rows: message.rows, deletes: message.deletes, reader: message.reader });
  if (!beat) {
    const rows = message.rows.length + message.deletes.length;
    live.kept.push({ at: now, frame, rows });
    live.keptRows += rows;
    // The newest frame stays, whatever its size.
    while (live.kept.length > 1 && (live.keptRows > LIVE_KEPT_ROWS || live.kept[0].at < now - LIVE_KEPT_MS)) live.keptRows -= live.kept.shift().rows;
  }
  for (const socket of live.sockets) {
    if (!socket.started) continue; // it gets this frame with the kept ones, after its start
    if (socket.bufferedAmount > LIVE_BEHIND_BYTES) socket.close(1013, "behind");
    else socket.send(frame);
  }
}

function end(live) {
  live.reader = null;
  live.kept = [];
  live.keptRows = 0;
  for (const socket of live.sockets) socket.close(1012, "the reader stopped");
}

async function joinLive(socket, group, version, columns) {
  const key = `${group}\n${version}`;
  let live = lives.get(key);
  if (!live) lives.set(key, (live = { sockets: new Set(), kept: [], keptRows: 0, reader: null, starting: null, idle: null }));
  clearTimeout(live.idle);
  live.sockets.add(socket);
  socket.on("close", () => {
    live.sockets.delete(socket);
    following -= 1;
    if (live.sockets.size) return;
    // A refused unfollow (four calls in flight, the child logging in) is tried again: no reader stays on the topic with no page.
    const stop = () => {
      if (live.sockets.size || !live.reader) return;
      sdkCall("unfollow", { group, version }, "").catch(() => (live.idle = setTimeout(stop, LIVE_IDLE_MS)));
    };
    clearTimeout(live.idle);
    live.idle = setTimeout(stop, LIVE_IDLE_MS);
  });
  socket.on("error", () => {});
  if (!live.reader) {
    // The id is set before the call: the reader pushes its first rows beside its answer, in either order.
    const reader = (live.reader = randomUUID());
    const starting = (live.starting = sdkCall("follow", { group, version, reader, columns }, "The live data is not ready yet.").catch((error) => {
      if (live.reader === reader) live.reader = null; // the pages waiting on it close below, as not ready
      throw error;
    }));
    const done = () => {
      if (live.starting === starting) live.starting = null; // a later reader's start stays
    };
    starting.then(done, done);
  }
  const reader = live.reader;
  try {
    await live.starting;
  } catch {
    return socket.close(1013, "not ready");
  }
  // An end line that came before the answer has closed this socket already.
  if (socket.readyState !== socket.OPEN || live.reader !== reader) return socket.close(1013, "not ready");
  socket.started = true;
  socket.send(JSON.stringify({ start: true, reader }));
  const since = Date.now() - LIVE_KEPT_MS;
  for (const kept of live.kept) if (kept.at >= since) socket.send(kept.frame);
}

// Path -> [group, version, columns] a page may follow, e.g. { "/api/live": ["btc_ticks", 1, ["product_id", "price", "ticked_at"]] }.
const live = {};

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

const server = createServer(async (request, response) => {
  let url;
  try {
    url = new URL(request.url, "http://app");
  } catch {
    return send(response, 404, "text/plain", "not found"); // a target that is no path, such as //
  }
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
});

// No frame is read from a page: 1 KB is room for its pongs and its close.
const sockets = new WebSocketServer({ noServer: true, maxPayload: 1024 });
const pings = setInterval(() => {
  for (const socket of sockets.clients) {
    if (socket.alive === false) socket.terminate();
    else {
      socket.alive = false;
      socket.ping();
    }
  }
}, LIVE_PING_MS);
sockets.on("close", () => clearInterval(pings));

server.on("upgrade", (request, socket, head) => {
  // Node leaves an upgraded socket with no error listener: a client that resets after asking would end the process.
  socket.on("error", () => socket.destroy());
  const refuse = (status) => socket.end(`HTTP/1.1 ${status}\r\nConnection: close\r\nContent-Length: 0\r\n\r\n`);
  let followed;
  try {
    followed = live[new URL(request.url, "http://app").pathname];
  } catch {} // a target that is no path, such as //
  if (!followed) return refuse("404 Not Found");
  if (following >= LIVE_SOCKETS) return refuse("503 Service Unavailable");
  sockets.handleUpgrade(request, socket, head, (page) => {
    following += 1;
    page.alive = true;
    page.on("pong", () => (page.alive = true));
    joinLive(page, followed[0], followed[1] ?? 1, followed[2]);
  });
});

server.listen(Number(process.env.PORT || 8080), process.env.HOST || "0.0.0.0", function () {
  console.log(`Listening on ${this.address().port}`);
  // Log in while the page loads, so its first data request does not wait for it.
  connection().catch(() => {});
});
