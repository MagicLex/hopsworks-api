# ruff: noqa: INP001
"""The Hopsworks SDK for this Node app's server, as one child process.

server.js starts it on the first rows(), vector(), predict() or chat() call and keeps it:
one login (the API key in the sandbox, the pod's login deployed), then one JSON request per
stdin line, {"id", "op", "args"}, and one JSON answer per stdout line, {"id", "ok"} or
{"id", "error"}. Closing stdin ends it, so it never outlives the server.

rows reads an external feature group, which has no Trino table, through the Query Service:
all of it, kept ROWS_TTL_S seconds per group, filtered, grouped and aggregated here.
online reads the online store of a live group (hops-fg references/live.md) the same way, kept
ONLINE_TTL_S seconds, so every tab of the app shares one read per period.
follow starts the one reader of a live group's Kafka topic this process has; its rows go to server.js
as they arrive, as lines no request asked for: {"push": "rows", "group", "version", "reader", "rows",
"deletes"}, {"push": "beat", ...} every STREAM_BEAT_S, then {"push": "end", ...} when it stops. unfollow
stops it. A reader holds no request thread.
"""

import collections
import datetime
import io
import json
import math
import os
import queue
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import hopsworks
import pandas as pd


ROWS_BOUND = 100_000  # rows an external group may have to be read per page view
ROWS_TTL_S = 600  # the Query Service serves one read at a time per replica: one read per group per 10 min per app
MAX_ROWS = 1000  # rows one answer returns
ONLINE_BOUND = 10_000  # rows a live group may hold to be read whole per period
ONLINE_TTL_S = 2  # one online read per group every 2 s, however many tabs poll it
STREAM_BACK_S = 5  # a reader starts this far back, so a row the online store does not show yet is not missed
STREAM_BATCH = 200  # records one push carries at most
STREAM_QUEUED_KB = 16384  # 16 MB a reader keeps ahead of its loop, in a 512 MB pod
STREAM_BEAT_S = 15  # a reader says it is alive this often, so a page tells a quiet group from a dead reader

_project = None  # logged in by main(), before the first request
_fs = None
_protocol = None  # the real stdout; sys.stdout goes to stderr, so an SDK print cannot break a line
_handles = {}
_handles_lock = threading.Lock()
_rows = {}
_rows_locks = {}
_streams = {}
_out = threading.Lock()


def _handle(kind, name, version, get):
    """A feature group, view, deployment or agent, fetched once per process."""
    key = (kind, name, version)
    with _handles_lock:
        if key not in _handles:
            found = get()
            if found is None:
                raise ValueError(f"No {kind} {name}" + (f" version {version}" if version else "") + ".")
            _handles[key] = found
        return _handles[key]


def _load(group, version):
    """The rows of an external group, read again after ROWS_TTL_S; past ROWS_BOUND rows refused.

    A refusal is kept for ROWS_TTL_S too, so a source past the bound is read once per period.
    """
    table = f"{group}_{version}"
    with _handles_lock:
        lock = _rows_locks.setdefault(table, threading.Lock())
    # One read of a group at a time: requests that arrive together wait for it and share its rows.
    with lock:
        kept = _rows.get(table)
        if kept and time.monotonic() - kept[0] < ROWS_TTL_S:
            if isinstance(kept[1], str):
                raise ValueError(kept[1])
            return kept[1]
        fg = _handle("feature group", group, version, lambda: _fs.get_feature_group(group, version=version))
        rows = fg.read(dataframe_type="pandas", limit=ROWS_BOUND + 1)
        if len(rows) > ROWS_BOUND:
            refusal = (
                f"{table} has more than {ROWS_BOUND:,} rows and is read in place from its source: "
                f"an app cannot load it per page. Copy it into a table with `hops fg ingest` and read that."
            )
            _rows[table] = (time.monotonic(), refusal)
            raise ValueError(refusal)
        _rows[table] = (time.monotonic(), rows)
        return rows


OPS = {
    "==": lambda column, value: column == value,
    "!=": lambda column, value: column != value,
    ">": lambda column, value: column > value,
    ">=": lambda column, value: column >= value,
    "<": lambda column, value: column < value,
    "<=": lambda column, value: column <= value,
    "in": lambda column, value: column.isin(value if isinstance(value, list) else [value]),
}
METRICS = {"count": "count", "sum": "sum", "avg": "mean", "min": "min", "max": "max", "count_distinct": "nunique"}


def _known(value, allowed, what):
    if value not in allowed:
        raise ValueError(f"Unknown {what} {value!r}. Use one of: {', '.join(map(str, allowed))}.")
    return value


def _records(frame):
    # to_json turns numpy numbers, timestamps and NaN into JSON numbers, ISO strings and null.
    return json.loads(frame.to_json(orient="records", date_format="iso", double_precision=15, default_handler=str))


def query_rows(rows, columns=None, filters=None, group_by=None, metrics=None, order_by=None, limit=MAX_ROWS):
    """Filter, group and aggregate `rows`: at most MAX_ROWS records back."""
    names = list(rows.columns)
    for f in filters or []:
        column = rows[_known(f["column"], names, "column")]
        rows = rows[OPS[_known(f["op"], list(OPS), "op")](column, f["value"])]
    wanted = []
    for m in metrics or []:
        fn, column = _known(m["fn"], list(METRICS), "fn"), m.get("column")
        if column is None and fn != "count":
            raise ValueError(f"{fn} needs a column.")
        if column is not None:
            _known(column, names, "column")
        wanted.append((m.get("as") or (f"{fn}_{column}" if column else fn), column, METRICS[fn]))
    group_by = [_known(c, names, "column") for c in group_by or []]
    if group_by:
        grouped = rows.groupby(group_by, dropna=False)
        out = grouped.size().to_frame("_rows")
        for name, column, method in wanted:
            out[name] = out["_rows"] if column is None else getattr(grouped[column], method)()
        out = out.drop(columns="_rows").reset_index()
    elif wanted:
        out = pd.DataFrame(
            [{name: len(rows) if column is None else getattr(rows[column], method)() for name, column, method in wanted}]
        )
    else:
        out = rows[list(dict.fromkeys(_known(c, names, "column") for c in columns or names))]
    if order_by:
        out = out.sort_values(
            [_known(o["column"], list(out.columns), "order_by column") for o in order_by],
            ascending=[not o.get("descending", False) for o in order_by],
        )
    return _records(out.head(max(1, min(int(limit), MAX_ROWS))))


def rows(group, version=1, **query):
    return query_rows(_load(group, version), **query)


def _load_online(group, version):
    """The online rows of a live group, read again after ONLINE_TTL_S; past ONLINE_BOUND rows refused.

    A refusal is kept for ROWS_TTL_S, so a group past the bound is read once per period. The client
    applies `limit` after the online query returns (its SQL carries no LIMIT), so the refusal is the bound.
    """
    table = f"online:{group}_{version}"
    with _handles_lock:
        lock = _rows_locks.setdefault(table, threading.Lock())
    with lock:
        kept = _rows.get(table)
        if kept and time.monotonic() - kept[0] < (ROWS_TTL_S if isinstance(kept[1], str) else ONLINE_TTL_S):
            if isinstance(kept[1], str):
                raise ValueError(kept[1])
            return kept[1]
        fg = _handle("feature group", group, version, lambda: _fs.get_feature_group(group, version=version))
        rows = utc(fg.read(online=True, dataframe_type="pandas", limit=ONLINE_BOUND + 1))
        if len(rows) > ONLINE_BOUND:
            refusal = (
                f"{group}_{version} holds more than {ONLINE_BOUND:,} online rows, more than a page reads at once: "
                f"read it by key with vector() through a feature view."
            )
            _rows[table] = (time.monotonic(), refusal)
            raise ValueError(refusal)
        _rows[table] = (time.monotonic(), rows)
        return rows


def utc(frame):
    """The online store's times are UTC without saying so: marked here, so a page reads them as the followed rows' (Z)."""
    for column in frame.columns:
        if pd.api.types.is_datetime64_dtype(frame[column]):
            frame[column] = frame[column].dt.tz_localize("UTC")
    return frame


def online(group, version=1, **query):
    return query_rows(_load_online(group, version), **query)


def stream_record(headers, value, schema, group_id, keys, columns=None):
    """What one record of the project's topic is to a reader of the group `group_id`.

    ("row", row) for a write, cut to `columns` when given, ("delete", key) for a delete (header
    operation: delete, every other field null), ("skip", None) for a record that does not decode with
    the reader's schema, and None for a record of another group or one written for the offline store
    only (header storage: 0).
    """
    import fastavro

    if value is None or headers.get("featureGroupId") != group_id or headers.get("storage") == b"0":
        return None
    try:
        row = fastavro.schemaless_reader(io.BytesIO(value), schema)
    except Exception:
        return ("skip", None)
    row = {column: _plain(found) for column, found in row.items()}
    if headers.get("operation") == b"delete":
        return ("delete", {key: row.get(key) for key in keys})
    return ("row", {column: row.get(column) for column in columns} if columns else row)


class _Stream:
    """One reader of a live group's Kafka topic, pushing what is written to it from STREAM_BACK_S ago on.

    It is assigned the topic's partitions, so it joins no consumer group, and commits nothing. The
    project's groups share the topic: a record of another group is dropped by its header, undecoded.
    """

    def __init__(self, group, version, reader, columns=None):
        self.group, self.version, self.id, self.columns = group, version, reader, columns
        self.on = True
        self.ready = threading.Event()
        self.error = None
        threading.Thread(target=self._run, daemon=True).start()

    def _push(self, kind, **more):
        _send({"push": kind, "group": self.group, "version": self.version, "reader": self.id, **more})

    def _run(self):
        consumer = None
        try:
            import fastavro
            from confluent_kafka import Consumer, TopicPartition

            # Fetched at every start, never the kept handle: a group deleted and made again has a new id.
            fg = _fs.get_feature_group(self.group, version=self.version)
            if fg is None:
                raise ValueError(f"No feature group {self.group} version {self.version}.")
            with _handles_lock:
                _handles[("feature group", self.group, self.version)] = fg
            fields = json.loads(fg.avro_schema)
            for column in self.columns or []:
                _known(column, [field["name"] for field in fields["fields"]], "column")
            schema = fastavro.parse_schema(fields)
            group_id, keys = str(fg.id).encode(), list(fg.primary_key)
            topic = fg._online_topic_name
            config = dict(_project.get_kafka_api().get_default_config())
            config.update(
                {
                    "group.id": "hops-app-stream",  # named, never joined: assign() below, and no commit
                    "enable.auto.commit": False,
                    "queued.max.messages.kbytes": STREAM_QUEUED_KB,
                }
            )
            consumer = Consumer(config)
            found = consumer.list_topics(topic, timeout=10).topics[topic]
            if found.error is not None:
                raise RuntimeError(str(found.error))
            since = int((time.time() - STREAM_BACK_S) * 1000)
            consumer.assign(
                consumer.offsets_for_times([TopicPartition(topic, partition, since) for partition in found.partitions], timeout=10)
            )
            self.ready.set()
            skipped = 0
            beat = time.monotonic()
            while self.on:
                if time.monotonic() - beat >= STREAM_BEAT_S:
                    beat = time.monotonic()
                    self._push("beat")
                rows, deletes = [], []
                for message in consumer.consume(STREAM_BATCH, 0.2):
                    if message.error():
                        raise RuntimeError(str(message.error()))
                    record = stream_record(dict(message.headers() or []), message.value(), schema, group_id, keys, self.columns)
                    if record is None:
                        continue
                    if record[0] == "skip":
                        skipped += 1
                        if skipped == 1:
                            print(f"sdk.py stream {self.group}_{self.version}: a record does not fit the schema read at the start; skipped", file=sys.stderr, flush=True)
                        continue
                    (rows if record[0] == "row" else deletes).append(record[1])
                if rows or deletes:
                    self._push("rows", rows=rows, deletes=deletes, skipped=skipped)
        except Exception as error:
            self.error = str(error) or type(error).__name__
            print(f"sdk.py stream {self.group}_{self.version}: {error!r}", file=sys.stderr, flush=True)
        finally:
            self.on = False
            self.ready.set()
            if consumer is not None:
                consumer.close()
            with _handles_lock:
                if _streams.get((self.group, self.version)) is self:
                    del _streams[(self.group, self.version)]
            self._push("end", error=self.error)


def _plain(value):
    """A decoded value as JSON takes it: a time as ISO 8601 with its offset, bytes as text, and a float
    that is no number (NaN, an infinity) as null, as online() gives it: json.dumps would write the bare
    word NaN, and the line would not parse in server.js."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, list):
        return [_plain(item) for item in value]
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, datetime.datetime | datetime.date):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value


def follow(group, version, reader, columns=None):
    """Starts the group's reader under the id server.js gives it, and answers once it is assigned (within 30 s).

    The id comes from the caller, so a line the reader pushes before this answer is already known there.
    `columns` are the ones a follower gets; without them, every column of the group.
    """
    with _handles_lock:
        stream = _streams.get((group, version))
        if stream is not None and stream.id != reader:
            stream.on = False  # its end line carries the old id and is dropped
            stream = None
        if stream is None:
            stream = _streams[(group, version)] = _Stream(group, version, reader, columns)
    if not stream.ready.wait(30) or stream.error:
        stream.on = False  # refused here, so no page follows it: it must not stay on the topic
        raise ValueError(f"The live stream of {group}_{version} did not start: {stream.error or 'no answer from Kafka in 30 s'}")
    return {"reader": stream.id}


def unfollow(group, version=1):
    with _handles_lock:
        stream = _streams.get((group, version))
    if stream is not None:
        stream.on = False
    return {}


def vector(view, entry, version=1):
    fv = _handle("feature view", view, version, lambda: _fs.get_feature_view(view, version=version))
    found = _records(fv.get_feature_vector(entry, return_type="pandas"))
    return found[0] if found else None


def predict(deployment, inputs):
    ms = _handle("model serving", "", None, _project.get_model_serving)
    return _handle("deployment", deployment, None, lambda: ms.get_deployment(deployment)).predict(inputs=inputs)


def chat(agent, text, conversation_id=None):
    serving = _handle("agent serving", "", None, _project.get_agent_serving)
    reply = _handle("agent", agent, None, lambda: serving.get_agent(agent)).chat(
        text, conversation_id=conversation_id, timeout=120
    )
    return {"text": reply.text, "conversation_id": reply.conversation_id}


OPERATIONS = {"rows": rows, "online": online, "follow": follow, "unfollow": unfollow, "vector": vector, "predict": predict, "chat": chat}


def _send(message):
    line = json.dumps(message, default=str)
    with _out:
        _protocol.write(line + "\n")
        _protocol.flush()


def _answer(request):
    try:
        result = OPERATIONS[_known(request.get("op"), list(OPERATIONS), "operation")](**(request.get("args") or {}))
        _send({"id": request.get("id"), "ok": result})
    except Exception as error:  # every failure is an answer; the server turns it into a 503 in words
        print(f"sdk.py {request.get('op')}: {error!r}", file=sys.stderr, flush=True)
        _send({"id": request.get("id"), "error": str(error) or type(error).__name__})


def _requests(inbox):
    """stdin's requests, read from the start: its end (the server gone) ends this process at once, mid-login too."""
    for line in sys.stdin:
        if line.strip():
            inbox.put(json.loads(line))
    os._exit(0)


def main():
    global _project, _fs, _protocol
    sys.stdout.flush()
    _protocol = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)  # anything else written to stdout, by Python or a native library, goes to stderr
    inbox = queue.Queue()
    threading.Thread(target=_requests, args=(inbox,), daemon=True).start()
    _project = hopsworks.login()
    _fs = _project.get_feature_store()
    _send({"id": None, "ok": "ready"})
    with ThreadPoolExecutor(max_workers=4) as pool:
        while True:
            pool.submit(_answer, inbox.get())


if __name__ == "__main__":
    main()
