# Live data: a feed streamed into the online store

Part of **hops-fg**: read when the request asks for live, real-time or streaming data, a view
that moves, or data a second or two old from an API (prices, positions, sensors, arrivals).

`hops fg ingest` is a batch copy: it cannot write an online feature group (HTTP 422, 120001
"Sinks from datasource are not supported for online feature groups"), and a copy every minute is
still a minute old. A live table is an online feature group that a Hopsworks Python job keeps
writing, nonstop: each write goes through the project's Kafka topic into the online store (RonDB)
and is readable there about a second later.

A source that is already a Kafka topic is read by the PySpark streaming job of **hops-job**,
Continuous jobs. An API is read by the program below.

## The feed: push first, poll only without one

Real time is the source's push feed, never a poll, when the source has one. Before writing the
program, find it:

1. Read the API's documentation for a streaming endpoint: a WebSocket (`wss://`), Server-Sent
   Events (`text/event-stream`), "stream", "real-time" or "subscribe". Most price, market, transit,
   chat and sensor APIs have one.
2. Probe it from the sandbox, 10 s at most, and keep two messages as the sample for `row()`:

```bash
python3 - <<'EOF'
import json
from websockets.sync.client import connect
with connect("wss://ws-feed.exchange.coinbase.com", open_timeout=10) as ws:
    ws.send(json.dumps({"type": "subscribe", "product_ids": ["BTC-USD"], "channels": ["ticker"]}))
    for _ in range(3):
        print(ws.recv(timeout=10)[:400])
EOF
curl -sN --max-time 10 -H 'Accept: text/event-stream' "<SSE url>" | head -5    # an SSE feed
```

3. Only a source with no push feed, or one whose probe fails twice, is polled: `EVERY_S` is the
   fastest its documented rate limit allows, 2 s when it documents none, never under 1 s.

Never ask the user which of the two: take the push feed when the probe answers, and say in one line
which feed the table runs on.

## The source

Connect the API as a REST data source first (`hops datasource create rest`, as
**hops-data-sources** says), so the source is in the catalog and its key sealed. The program
reads headers and auth from that data source, for the push feed too; it never holds a key of its
own. An OAuth2 source is not read this way: say so and use a scheduled `hops fg ingest`.

## The program

`data/<name>/live.py`, run as a job. Fill `NAME`, `SOURCE`, `STREAM_URL`, `SUBSCRIBE`, `KEY`,
`SCHEMA` and `row()` from the probe's messages (for a polled source, from `hops datasource preview
<source> --endpoint <path> --table <name>`).

```python
"""Live table <name>: reads <source>'s push feed and upserts the newest rows online, nonstop."""
import datetime as dt
import json
import threading
import time

import hopsworks
import polars as pl
from hsfs.feature import Feature
from websockets.sync.client import connect

NAME, SOURCE, KEY = "btc_ticks", "coinbase", "product_id"
STREAM_URL = "wss://ws-feed.exchange.coinbase.com"
SUBSCRIBE = {"type": "subscribe", "product_ids": ["BTC-USD"], "channels": ["ticker"]}
FLUSH_S, MAX_ROWS = 0.2, 10
# Every column typed: an integer is Int64 (bigint), so a value missing in one message stays null, never a double.
SCHEMA = {"product_id": pl.Utf8, "price": pl.Float64, "last_size": pl.Float64,
          "volume_24h": pl.Float64, "ticked_at": pl.Datetime("us")}
HIVE = {pl.Utf8: "string", pl.Float64: "double", pl.Int64: "bigint", pl.Boolean: "boolean",
        pl.Datetime("us"): "timestamp"}

fs = hopsworks.login().get_feature_store()
source = fs.get_data_source(SOURCE).storage_connector
headers, params, basic = {h.name: h.value for h in source.client_config.headers}, {}, None
auth = (source.auth_config.to_dict() if source.auth_config else {})  # the source's sealed auth, never printed
if auth.get("apiKey"):  # API_KEY: the header or query parameter the source was created with
    (params if (auth.get("location") or "").upper() == "QUERY" else headers)[auth.get("name") or "Authorization"] = auth["apiKey"]
if auth.get("bearerToken"):
    headers["Authorization"] = f"Bearer {auth['bearerToken']}"
if auth.get("username"):
    basic = (auth["username"], auth.get("password") or "")

fg = fs.get_or_create_feature_group(
    name=NAME, version=1, primary_key=[KEY], event_time="ticked_at",
    online_enabled=True, stream=True, statistics_config=False, offline_backfill_every_hr=1,
    features=[Feature(c, HIVE[t]) for c, t in SCHEMA.items()],
    description="BTC-USD ticker, newest trade per product, streamed from Coinbase's WebSocket feed",
)

latest, lock = {}, threading.Lock()


def row(m):
    """One message as a row typed as SCHEMA, or None; event time is the feed's own time, never ours."""
    if m.get("type") != "ticker":
        return None
    return {"product_id": m["product_id"], "price": float(m["price"]), "last_size": float(m["last_size"]),
            "volume_24h": float(m["volume_24h"]),
            "ticked_at": dt.datetime.fromisoformat(m["time"].replace("Z", "+00:00")).replace(tzinfo=None)}


def listen():
    """The push feed, kept open: a drop reconnects after 1 s, doubling to 60 s."""
    wait = 1
    while True:
        try:
            with connect(STREAM_URL, additional_headers=headers, open_timeout=10) as ws:
                ws.send(json.dumps(SUBSCRIBE))
                for raw in ws:
                    r = row(json.loads(raw))
                    if r:
                        wait = 1
                        with lock:
                            latest[r[KEY]] = r
        except Exception as e:
            print(f"{dt.datetime.now(dt.UTC):%H:%M:%S} feed dropped: {type(e).__name__}: {e}", flush=True)
        time.sleep(wait)
        wait = min(wait * 2, 60)


threading.Thread(target=listen, daemon=True).start()
wrote, said = 0, time.time()
while True:  # nonstop: a failed write ends the run, and the job's schedule starts it again
    time.sleep(FLUSH_S)
    with lock:
        batch = list(latest.values())[:MAX_ROWS]
        latest.clear()
    if batch:
        fg.multi_part_insert(pl.DataFrame(batch, schema=SCHEMA),
                             validation_options={"fetch_expectation_suite": False})
        wrote += len(batch)
    if time.time() - said >= 60:
        print(f"{dt.datetime.now(dt.UTC):%H:%M:%S} wrote {wrote} rows in the last minute", flush=True)
        wrote, said = 0, time.time()
```

The other two feeds change `listen()` only, each inside the same `while True` with the same
`except` and wait:

```python
# Server-Sent Events
with requests.get(STREAM_URL, headers={**headers, "Accept": "text/event-stream"}, params=params,
                  auth=basic, stream=True, timeout=(10, 60)) as r:
    r.raise_for_status()
    for line in r.iter_lines(decode_unicode=True):
        if line.startswith("data:"):
            ...  # row(json.loads(line[5:])) into latest, as above

# No push feed: a poll every EVERY_S, url = f"{source.client_config.base_url.rstrip('/')}/{ENDPOINT}"
r = requests.get(url, headers=headers, params=params, auth=basic, timeout=10)
r.raise_for_status()
for m in r.json()["items"]:
    ...  # row(m) into latest, as above
time.sleep(EVERY_S)
```

Rules:

- Five writes a second (`FLUSH_S` 0.2) of at most `MAX_ROWS` (10) rows each, 50 rows a second at
  most, whatever the feed's rate: the newest row per key since the last write. The online store keeps the newest per primary key.
- `fg.multi_part_insert` with `fetch_expectation_suite: False`, never `fg.insert`, in the loop: it
  keeps one Kafka producer, so a write is a few milliseconds and makes no call to Hopsworks.
  `fg.insert` makes four calls a write.
- No end time: the program runs until it is stopped. It never exits on a feed error; it
  reconnects.
- It reads no arguments and no table: a run its schedule starts gets `-start_time` and `-end_time`
  arguments, and an SDK read inside it is cut to that window.
- `offline_backfill_every_hr=1` at creation: one Spark run an hour copies the rows offline.
- Primary key: the entity's id. `event_time`: when the feed says the value was true.
- A group the program made is changed only by a new version; the program creates it, never
  `hops fg create`, so its types are the program's.

## Deploy, start, check

One command deploys, schedules and starts it, in Hopsworks' `live` job class. The schedule is the
restart: Hopsworks starts no second run while one is running, and starts one within five minutes
of a run that failed or was evicted. The job takes a quarter core and 1 GB of the project's
compute quota for as long as it runs.

```bash
hops job deploy <name>-live data/<name>/live.py --env python-feature-pipeline --new \
  --resources '{"platformClass": "live", "resourceConfig": {"cores": 0.25, "memory": 1024}}' \
  --cron "0 0/5 * * * ?" --run
hops job history <name>-live                      # the newest execution is RUNNING
hops fg preview <name> --online --limit 5         # run twice, 5 s apart:
hops fg preview <name> --online --limit 5         # the newest event time has moved
```

`platformClass` is always set, and only at creation (`--new`): the class is what lets a job run
nonstop, an account runs a set number of live tables at once, and Hopsworks runs a set number in
all. A run that fails at start shows its cause with `hops job logs <name>-live`. A start the
compute quota refuses is said to the user with the refusal, never retried with another size.

A start the class refuses starts nothing, and `--run` prints Hopsworks' own words. Say them, then:

- "The creator of job ... has N executions of platform class live in flight": pause this job's
  schedule (`hops job schedule pause <name>-live`), so it does not start by itself later, and say
  "This account runs N live tables, the most it may run at once (<jobs> in <projects>). Stop one,
  or ask Hopsable support for more; I stopped nothing." N is the number in Hopsworks' words, never
  one you assume. `hops job list` in each project names the running `-live` jobs.
- "Platform class live has ... executions in flight": leave the schedule on and say "Hopsworks
  runs as many live tables as it takes now; this one starts when a place is free. I stopped
  nothing."

Then ask the user whether they want the same table for one hour instead: the same program ending
after 60 minutes (`end = time.time() + 3600`, `while time.time() < end:`, then
`fg.finalize_multi_part_insert()`), deployed as `<name>-hour` with no `platformClass` and no
`--cron`.

Is it running, on a later look: `hops job history <name>-live`. When the newest execution is not
RUNNING and the schedule is on (`hops job schedule info <name>-live`), a scheduled start was
refused or is due: run `hops job run <name>-live`. It starts the table, or prints the class's
refusal; then the table's state is "not running: the live class is full", said in those words
with the refusal, never as a table that is live.

To stop the table: `hops job schedule pause <name>-live`, then `hops job stop <name>-live` (a
stop alone is started again by the schedule). To start it again: `hops job schedule resume
<name>-live`, then `hops job run <name>-live`.

Close with one line that names the feed, the cost and the stop: "It runs nonstop on the push feed
(or: polled every <n> s), on a quarter core and 1 GB of the project's quota, until you ask me to
stop it."

## Reading it

An app's page follows the live group: `live` in its Node start's `server.js` and `follow()` in the
page (hops-app `references/data.md`, "A page that moves"). The first view is `online()`, then each
row arrives as the job writes it, over one WebSocket, with no poll in the page. Never through
Trino: the offline table is up to an hour behind. The group holds the newest row per key, so a
chart over time is the points the page has received (the last 15 minutes), on top of the first
view, drawn with `hopsChart.draw` and `time` (hops-app `references/look.md`, Charts): each row one
`{ x, y }` point at its own time, and the unit line names the span drawn, since a page open for one
minute holds one minute. Older history is the offline table through Trino. A model input reads it by key through a feature view (`vector()`, **hops-fv**).

The measured path: a write is 9 ms with no call to Hopsworks after the first (dev cluster,
2026-12-11). A followed row reaches a reader in the cluster a median 0.11 s after its write, and the
Draft's page about a third of a second after the feed's own time (dev cluster, 2026-12-11). The
online store shows the same row 2 to 3 s after its event time, which is why the page follows and
does not ask `online()` again.
