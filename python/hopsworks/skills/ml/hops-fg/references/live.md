# Live data: a feed polled into the online store

Part of **hops-fg**: read when the request asks for live, real-time or streaming data, a view
that moves, or data a few seconds old from an API (positions, prices, sensors, arrivals).

`hops fg ingest` is a batch copy: it cannot write an online feature group (HTTP 422, 120001
"Sinks from datasource are not supported for online feature groups"), and a copy every minute is
still a minute old. A live table is an online feature group that a Hopsworks Python job keeps
writing: each insert goes through the project's Kafka topic into the online store (RonDB) and
is readable there about a second later.

A source that is already a stream (a Kafka topic) is read by the PySpark streaming job of
**hops-job**, Continuous jobs. An HTTP API is polled by the program below.

## The source

Connect the API as a REST data source first (`hops datasource create rest`, as
**hops-data-sources** says), so the source is in the catalog and its key sealed. The program
reads the base URL, headers and auth from that data source; it never holds a key of its own. An
OAuth2 source is not polled this way: say so and use a scheduled `hops fg ingest`.

## The program

`data/<name>/live.py`, run as a job. Fill `NAME`, `SOURCE`, `ENDPOINT`, `SCHEMA` and `rows()`
from one sample answer of the endpoint (`hops datasource preview <source> --endpoint <path>
--table <name>` shows one; without `--table` the last path segment names the table).

```python
"""Live table <name>: polls <source> every EVERY_S for MINUTES, upserts its rows online."""
import datetime as dt
import time

import hopsworks
import polars as pl
import requests
from hsfs.feature import Feature

NAME, SOURCE, ENDPOINT = "stockholm_aircraft", "adsb_lol", "v2/lat/59.33/lon/18.07/dist/60"
EVERY_S, MINUTES, MAX_ROWS = 10, 60, 1000
# Every column typed: an integer is Int64 (bigint), so a value missing in one poll stays null, never a double.
SCHEMA = {"hex": pl.Utf8, "flight": pl.Utf8, "lat": pl.Float64, "lon": pl.Float64,
          "alt_baro": pl.Int64, "gs": pl.Float64, "track": pl.Float64, "seen_at": pl.Datetime("us")}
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
url = f"{source.client_config.base_url.rstrip('/')}/{ENDPOINT}"

fg = fs.get_or_create_feature_group(
    name=NAME, version=1, primary_key=["hex"], event_time="seen_at",
    online_enabled=True, stream=True, statistics_config=False, offline_backfill_every_hr=1,
    features=[Feature(c, HIVE[t]) for c, t in SCHEMA.items()],
    description="Aircraft within 60 NM of Stockholm, latest position, polled every 10 s from adsb_lol",
)

def rows(payload):
    """One row per entity, typed as SCHEMA; event time is the feed's own time, never the poll's."""
    now_ms, out = payload["now"], []
    for a in payload.get("ac", [])[:MAX_ROWS]:
        if a.get("lat") is None:
            continue
        alt = a.get("alt_baro")
        out.append({"hex": a["hex"], "flight": (a.get("flight") or "").strip() or None,
                    "lat": a["lat"], "lon": a["lon"], "alt_baro": 0 if alt == "ground" else alt,
                    "gs": a.get("gs"), "track": a.get("track"),
                    "seen_at": dt.datetime.fromtimestamp((now_ms - 1000 * (a.get("seen_pos") or 0)) / 1000,
                                                         dt.UTC).replace(tzinfo=None)})
    return pl.DataFrame(out, schema=SCHEMA)

end = time.time() + 60 * MINUTES
while time.time() < end:
    started = time.time()
    try:
        r = requests.get(url, headers=headers, params=params, auth=basic, timeout=10)
        r.raise_for_status()
        df = rows(r.json())
        if len(df):
            fg.insert(df, write_options={"start_offline_materialization": False}, wait=False)
        print(f"{dt.datetime.now(dt.UTC):%H:%M:%S} wrote {len(df)} rows", flush=True)
    except Exception as e:  # one failed poll is logged and the next one runs
        print(f"{dt.datetime.now(dt.UTC):%H:%M:%S} poll failed: {e}", flush=True)
    time.sleep(max(0, EVERY_S - (time.time() - started)))
```

Rules:

- `EVERY_S` is 10, never under 5, and never faster than the API's documented rate limit.
- At most `MAX_ROWS` (1000) rows per poll: one row per entity, the online store keeps the newest
  per primary key.
- `MINUTES` is 60: the job ends by itself. Tell the user the live window, and that it starts again
  with `hops job run <name>-live` or by asking. A longer window only when the user asks for one.
- `start_offline_materialization: False` on every insert and `offline_backfill_every_hr=1` at
  creation: one Spark run an hour copies the rows offline, never one per poll.
- Primary key: the entity's id. `event_time`: when the feed says the value was true.
- A group the program made is changed only by a new version; the program creates it, never
  `hops fg create`, so its types are the program's.

## Deploy, start, check

```bash
hops job deploy <name>-live data/<name>/live.py --env python-feature-pipeline --new
hops job run <name>-live                          # no --wait: it runs for MINUTES
hops job history <name>-live                      # the newest execution is RUNNING
hops fg preview <name> --online --limit 5         # run twice, 15 s apart:
hops fg preview <name> --online --limit 5         # the newest event time has moved
```

A run that fails at start shows its cause with `hops job logs <name>-live`. Stop it early with
`hops job stop <name>-live`.

## Reading it

An app reads the live group with `online()` of its Node start every few seconds (hops-app
`references/data.md`), never through Trino: the offline table is up to an hour behind. A model
input reads it by key through a feature view (`vector()`, **hops-fv**).

The measured path (dev cluster, 2026-12-10): an insert of a few rows is readable online 0.2 s after
the insert returns (about 0.9 s), and ten writers of 1000 rows every 10 s are read at a median age of
7 s.
