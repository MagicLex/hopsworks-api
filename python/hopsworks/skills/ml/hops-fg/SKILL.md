---
name: hops-fg
description: Use when writing Python code that creates, inserts into, or manages tables or feature groups. Auto-invoke when user writes feature pipelines, feature engineering code, or asks about feature group best practices (online vs offline, batching, OOM, materialization, embeddings, statistics).
---

When a user refers to tables, clarify that you interpret them as feature groups in Hopsworks.

# Hopsworks Feature Groups: Python SDK Best Practices

Writes computed features into a Hopsworks feature group, the storage backing the F (feature) stage of the FTI pattern.

A feature pipeline applies **model-independent transformations (MITs)** and writes the resulting **untransformed, reusable** feature data to feature groups. Do NOT store model-dependent transformations (MDTs, e.g. scaling, one-hot encoding) in a feature group: those are applied later, in the feature view, when reading for training/inference. Storing MDT output makes the data non-reusable across models, can cause write amplification (a parameterized MDT like standardization rewrites every existing row), and breaks EDA on raw values. Reuse is the payoff: the lowest-cost feature pipeline is the one you don't have to create, so write features other models can also select.

## Contract

- **Input:** a DataFrame (Pandas/Polars/PySpark) of computed features, plus the target name/version and key columns.
- **Output:** a feature group registered server-side (on first insert) and populated with rows; optionally online-enabled and materialized to the offline store.
- **Pre-condition:** a Hopsworks project login and a feature store handle (`fs = project.get_feature_store()`); any parent FGs used for provenance already exist.

## Smoke-test (cheap pre/post-flight)

Before writing Python, and to confirm results after, use the CLI. No Spark session needed:

```bash
hops fg list                              # is the name/version free? did it register? (note the STORE column)
hops fg info <name> --version 1           # metadata: id, online flag, primary key, event_time
hops fg feature list <name> --version 1       # schema with primary-key / partition flags
hops fg preview <name> --version 1 --limit 10 # first rows (flag is --limit)
hops fg preview <name> --columns a,b,c    # project away wide embedding/array columns
hops fg stats info <name> --version 1          # null counts / ranges: spot bad data early
```

To preview an FG in a shared store from the CLI, pass `--featurestore <store>`
(the STORE value from `hops fg list`).

`hops fg list` shows a **STORE** column. Imported / public feature groups live in a
**shared** store, not this project's own. That distinction matters when you read
them (see "Reading Feature Groups" below).

A feature group is registered server-side on its **first insert**, not at `get_or_create_feature_group(...)`. Until the first insert `fg.id` is `None` and `hops fg list` will not show it.

## Ask the user (before writing a feature pipeline)

Before creating a feature group, clarify these decisions with the user:

1. **Online or offline?**
   - **Offline only** (`online_enabled=False`, `stream=False`): writes directly to Delta Lake. Best for batch training data, historical analytics, large-volume cold storage.
   - **Online + offline** (`online_enabled=True`, `stream=True`): writes go to Kafka → RonDB (online), then a Spark materialization job copies to Delta (offline). Required for low-latency serving, real-time feature lookups, and feature views with `get_feature_vector()`.
   - Default to offline unless the user needs online serving.
   - **Live data** (live, real-time or streaming, a view that moves, values seconds old from an API): an online group a Python job keeps writing, as `hops skills info hops-fg references/live.md` says. `hops fg ingest` is a batch copy and never writes online.
   - An existing offline group that must serve goes online in place with
     `hops fg update <name> --version <v> --online`: Hopsworks enables it on a managed or external
     group and the command copies the offline rows, cast to the group's types; rows it cannot
     copy leave the group offline and the command fails with the reason. A stream group
     refuses, and gets a new version with `--online`. Never set `online_enabled` on a feature group object.

2. **Does this FG derive from other FGs?** If so, pass `parents=[fg1, fg2, ...]` at creation time. This sets up explicit provenance/lineage tracking in the Hopsworks UI. Always pass the actual FeatureGroup objects, not names.

3. **Data volume**: estimate row count × column count × avg bytes per value. This drives decisions on batching, statistics, and materialization (see below).

4. **Time-series or not?** If features change over time, set `event_time` to the timestamp when the feature value was *valid* (not when the row was ingested). This is what lets the feature store build point-in-time correct training data (no future leakage, no stale values) via the feature view. Omit `event_time` only for immutable feature data.

---

## Feature data types & online-store constraints

Pick a supported type up front: a write with an unsupported type fails, and retrying the same type just loops.

**Supported feature types:**
- Scalars: `int`, `bigint`, `float`, `double`, `boolean`, `string`, `date`, `timestamp`, `binary`.
- Composite: `array<type>` and `struct<field:type,...>`, e.g. `array<float>`, `struct<lat:double,lon:double>`.
- `decimal` is **not** supported. Use `double`, or `string` when you need exact precision.

**Online store (`online_enabled=True`):**
- Scalars map straight to RonDB. Strings become `varchar(n)`, auto-sized to the longest value seen (rounded up to 100) and widened on later inserts; very long text falls back to `text`.
- Composite types (`array`, `struct`) **do** write online: they are stored Avro-encoded and decoded by the SDK on read. An online FG with an `array<float>` column is fine; you do not need to drop or flatten it.
- For **similarity search**, declare the vector as `array<float>` **and** attach an `EmbeddingIndex` (see Vector Embeddings): the FG is then backed by the vector DB (OpenSearch) instead of RonDB. Without an embedding index an `array<float>` is stored data, not a searchable index.
- Online is an upsert: one row per primary key, a new write for an existing key overwrites it.

Types are Hive names: `int` is 32-bit and `bigint` 64-bit, so a Polars or pandas `int64` column is `bigint` (an `int` column refuses it). The CLI spec `name:type[:description]` is comma-separated, so a description holds no comma.

Let the schema be inferred from the DataFrame when you can; pass an explicit `features=[Feature(name, type, ...)]` list (`from hsfs.feature import Feature`; there is no `hopsworks.feature`) only to pin a type (e.g. `bigint` over an inferred `int`, or an `array<float>` embedding column).

---

## Creating a Feature Group

A whole feature pipeline, with provenance and the sink created from it:

```python
import polars as pl
import hopsworks
from hsfs.feature import Feature

project = hopsworks.login()
fs = project.get_feature_store()

# 1. Get source FGs (for reading + provenance)
source_fg = fs.get_feature_group("source_data", version=1)
source_df = source_fg.read(dataframe_type="polars")

# 2. Compute features
features_df = compute_my_features(source_df)

# 3. Create derived FG with provenance
derived_fg = fs.get_or_create_feature_group(
    name="derived_features",
    version=1,
    description="Features derived from source_data for XYZ model",
    primary_key=["id"],
    event_time="event_ts",
    features=[
        Feature("id", "bigint", description="Entity id"),
        Feature("event_ts", "timestamp", description="When the value was valid"),
        # one Feature(..., description=...) per column; never leave a feature undescribed
    ],
    online_enabled=True,        # ask user: online or offline?
    stream=True,
    parents=[source_fg],        # provenance
    statistics_config=False,    # inform user; disable for large data
)

# 4. Insert
derived_fg.insert(features_df, wait=False)

# 5. Materialize (once, after all inserts)
derived_fg.materialization_job.run(await_termination=True)
```

**Always describe what you create.** Pass `description=` on the feature group and a `description=` on every `Feature(...)`. A feature group or column with no description shows as an empty envelope in the UI and is not discoverable in search. If the user gave none, write concise ones from what each feature means; never leave them blank. Hopsworks refuses a description longer than 256 characters, on the feature group (error 270092) and on each feature (error 270041): one or two sentences.

### Key Parameters

| Parameter | When to use |
|---|---|
| `online_enabled=True` | Need online feature serving or real-time lookups |
| `stream=True` | Always set when `online_enabled=True`; enables unified write API |
| `parents=[...]` | FG is derived from other FGs; pass a list of parent FG objects |
| `statistics_config=False` | Large data volumes (see Statistics section), and every feature group written from a Python job: the Python engine computes statistics in a PySpark job after each insert |
| `event_time="col"` | Need time-travel queries or incremental reads |
| `embedding_index=EmbeddingIndex(...)` | FG contains vector embeddings (see Embeddings section) |
| `offline_backfill_every_hr=N` | Schedule automatic materialization every N hours |
| `ttl=timedelta(days=30)` | Auto-expire old rows from online store |
| `online_config=OnlineConfig(secondary_indexes=[["a","b"]])` | Online lookups or SQL filters on non-key columns (see "Online table indexes") |
| `online_disk=True` | Keep the online table's non-key, non-indexed columns on disk instead of in memory |
| `time_travel_format`, `partition_key`, `partitioned_by`, `clustered_by`, `zorder_by`, `sort_order`, `bucket_index` | Offline table format and layout (see Table format and layout) |

### Online table indexes

The online table (RonDB) is indexed on its primary key only, unless you declare more indexes when you create the feature group:

```python
from hsfs.online_config import OnlineConfig

fg = fs.create_feature_group(
    name="transactions",
    version=1,
    primary_key=["cc_num", "tid"],
    event_time="event_time",
    online_enabled=True,
    stream=True,
    online_config=OnlineConfig(
        primary_key_index_type="ORDERED",  # "HASH" or "ORDERED"
        secondary_indexes=[["cc_num", "event_time"], ["merchant"]],
    ),
)
```

- `secondary_indexes` is a list of column lists; each inner list is one index, named `idx_<col1>_<col2>...`, and the name must fit in 64 characters.
- `primary_key_index_type="ORDERED"` adds an ordered index to the primary key, so a prefix of it (`cc_num` alone above) is a range lookup; `"HASH"` serves only exact full-key lookups.
  With `ttl` set, ordered is the default.
- Indexes are set when the online table is created and cannot be added later: to add one, create a new version of the feature group.
- A column stored online as `text` or `blob`, such as a `string` with very long values, cannot be indexed.
- Indexed and primary key columns always stay in memory, even with `online_disk=True`, so each index costs memory per row.
- `online_config` also takes a dict: `{"secondary_indexes": [["merchant"]]}`.

---

## Table format and layout

The offline table format is set at creation with `time_travel_format`: `"DELTA"` (default), `"ICEBERG"` (needs `pyiceberg`), `"HUDI"`, or `None`; `stream=True` online FGs take the default too. The layout knobs (`partition_key`, `partitioned_by`, `clustered_by`, `zorder_by`, `sort_order`) are format-specific and the backend rejects the wrong combination. Before passing any of them, read `hops skills info hops-fg references/table-layout.md`. Diagnosing an existing table: **hops-table-maintenance**.

---

## Inserting Data

### Simple Insert (default for most cases)

```python
fg.insert(df, wait=False)  # async: returns immediately
```

- Accepts: Pandas DataFrame, Polars DataFrame, PySpark DataFrame, NumPy array, or Python list
- `wait=False` (default): returns immediately; ingestion runs in background
- `wait=True`: blocks until online ingestion AND offline materialization complete
- An offline insert upserts on the primary key **plus** `event_time` (plus partition columns): a row with a known key and a new event time is a new row. A table keyed by snapshot takes the snapshot as `event_time`, never the time it was written.

### When to Use `wait=True`

Use `insert(df, wait=True)` when:
- **Low on CPU/memory**: `wait=True` for online FGs ensures only one Spark materialization job runs at a time. Multiple concurrent async inserts can each launch a Spark job, exhausting cluster resources.
- **Pipeline ordering matters**: downstream steps depend on data being fully materialized.
- **Debugging insert failures**: async mode may silently swallow errors.

Many small batches go through one multi-part insert: `hops skills info hops-fg references/writes.md`.

---

## Memory / OOM Prevention

Estimate before writing: rows × columns × ~8 bytes (numeric) × 3. A 1M × 40 numeric frame is about 1 GB. When it does not fit, read in event-time slices, one source at a time, and insert with a multi-part insert: `hops skills info hops-fg references/writes.md`.

---

## Statistics

By default, Hopsworks computes descriptive statistics on every insert. For large data volumes (GBs+), this adds significant overhead. Hopsworks creates the job `<fg>_<version>_compute_stats` with every feature group; with statistics off it never runs (`hops job history` lists no execution).

### Disable Statistics at Creation Time

```python
fg = fs.get_or_create_feature_group(
    name="large_fg",
    version=1,
    statistics_config=False,    # disables all statistics computation
    ...
)
```

Statistics on chosen columns only (`StatisticsConfig`): `hops skills info hops-fg references/writes.md`.

---

## Materialization (Online → Offline)

For online FGs (`online_enabled=True, stream=True`), data written to Kafka/RonDB must be materialized to the offline store (Delta Lake) via a Spark job.

### Do NOT Start Materialization on Every Insert

If you are doing multiple inserts (e.g., batch pipeline, multi-part insert, iterative processing), **do not trigger a materialization job after each insert**. Each materialization launches a Spark job which consumes cluster resources. Instead:

**Pattern: Materialize once after all inserts complete:**
```python
# Do all inserts first
fg.insert(batch_1, wait=False)
fg.insert(batch_2, wait=False)
fg.insert(batch_3, wait=False)

# Then materialize once
fg.materialization_job.run(await_termination=True)
```

Scheduled materialization (`offline_backfill_every_hr`) and running it without waiting: `hops skills info hops-fg references/writes.md`.

---

## Vector Embeddings

A feature group with an `embedding_index` is backed by the vector database (OpenSearch), and every update to any of its features re-indexes. Keep it to the key, the vector and rarely-changing metadata. Creating one and similarity search: `hops skills info hops-fg references/embeddings.md`.

Index options are fixed at creation and default to OpenSearch's, which suit most indexes up to a few million vectors.
For recall, memory or scale (`m`, `ef_construction`, `ef_search`, `engine`, `mode`, `compression_level`, and `num_shards`/`num_replicas` on a named index), see [references/vector-search-tuning.md](references/vector-search-tuning.md).

To make a text column searchable, run `hops fg embed <fg> --text <col> [--to <group>] [--schedule [daily|hourly|MINUTES]]` instead of writing the pipeline. The build runs as the group's Python job `<group>_embed` (`maxConcurrentExecutions: 1`, `platformClass: "embed"`): the command embeds one probe text for the model's dimension, creates or updates the job, creates the group when it does not exist yet (fenced, with the job as its only writer), starts one execution, prints its execution id and returns. It does not wait and has no `--wait`: before the first step that searches the group, run `hops job wait <group>_embed --execution <id> --timeout 600` once; it returns when the build ends and exits 1 with the log tail if it failed. `hops job info` shows the job's config, not a run state: never poll it or loop. The job chunks each row's text (2000 characters, 200 overlap), embeds the chunks with the platform's build embedding deployment (`embedderbuild`, 64 texts per call) under your own credentials (`HOPSABLE_EMBEDDING_PROJECT`, `HOPSABLE_EMBEDDING_MODEL`, optionally `HOPSABLE_EMBEDDING_BUILD_DEPLOYMENT`, or the `--embedding-*` flags; a platform deployment, listed by `hops deployment platform list`, answers every user, so no membership of its project is needed) and writes `<fg>_<col>_emb`: primary key `(doc_id, chunk_ix)`, `doc_id` the source row's primary key, columns `text`, `embedding` (cosine), `content_sha`, `embedded_at`; model and dimension in the description, a new version for another model. A rerun embeds only changed chunks and deletes the chunks of shortened or deleted rows from both stores; while it runs, a search can see old and new chunks of a changed row. Each run takes the group over from every older run of the job before it writes, so a stopped or stuck run never overwrites a newer one, and the next run repairs what a failed run left. A run that stops early fails its execution with nothing more written: `a newer run of this embed job holds the group (...); this run stopped without writing`, or `fence not yet consumed on partition <n>; run again` (run the command again). A group has a supported input: 50,000 chunks (source rows count toward it) and 100,000,000 bytes of source text, unless an admin set the Hopsworks variables `platform_jobs_embed_max_chunks` and `platform_jobs_embed_max_source_bytes`. The job reads the source from one commit and stops at the first row past the maximum; over it, the execution fails and nothing is written or deleted. A failed source read changes nothing. When the platform is at capacity for a few seconds, the command waits and starts by itself (up to 60 s, printing `embed jobs are at capacity; waiting <n> s`). A start the platform still refuses exits non-zero and starts nothing: HTTP 429 prints `embed jobs are at capacity; nothing was started; retry after <n> s`, HTTP 409 prints `a build of <group> is already running`, or `<group> is being deleted; nothing was started; run hops fg embed delete <group> again to finish it`. Do not retry in a loop: run it again after that time. `--schedule` adds a schedule to the job: daily by default, at a minute and hour hashed from the project id and group name; `hourly` or a number of minutes (a divisor of 60, or whole hours dividing 24) is refused unless an admin set the Hopsworks variable `platform_jobs_embed_min_interval_minutes` to that many minutes or fewer. `hops fg embed delete <group> --dry-run` lists the group's versions, job and schedule; without `--dry-run` it deletes them, refused while an agent searches the group. The delete runs as a deletion execution of the job, which from its start refuses every other build; the command waits for it (`--timeout`, 1800 s by default), then deletes the job. Interrupted or timed out, run the delete again: it resumes. Search it from an agent with `hops agent init <name> --reads <fg> --search <group>`.

---

## Reading Feature Groups

`fg.read(dataframe_type="polars")` reads the offline store; `start_time`/`end_time` slice it by event time, `fg.filter(...)` pushes predicates down. A feature group in a **shared** store (the STORE column of `hops fg list`) is reached through `project.get_feature_store(name="<that_store>")`, never the project's default handle, which returns `None` for it. Online, time-travel and filtered reads, and previews: `hops skills info hops-fg references/reads.md`.

---

## Deleting a Feature Group

**Confirm before deleting.** `fg.delete()` (CLI `hops fg delete <name> --version N --yes`) drops the feature group and all its data irreversibly; confirm the exact name and version with the user first.
Never tear down a feature group you created as a side effect (temp or test ones included) unless the user asked; default to keeping resources.
On an S3, GCS or Glue data source, `fg.delete(delete_data=False)` (CLI `--keep-data`, Hopsworks 5.3+) keeps the objects under its path and its Glue table; a feature group created later at the same location (the same name and version only with the default path) reads and writes that kept table, with its Hopsworks commit history, statistics and online data starting empty, and `insert(overwrite=True)` deletes it.

---

## Changing a feature group

Add a column in place with `fg.append_features([...])` (CLI `hops fg feature add`); `get_or_create_feature_group` ignores a changed `features=` list. Dropping, renaming or retyping a column takes a new version. Deleting rows takes the primary key **plus** `event_time`. Both, with their rules: `hops skills info hops-fg references/changes.md`.

---

## References

Read the one a step needs, with `hops skills info hops-fg references/<file>` (or from this
skill's `references/` directory):

- [references/writes.md](references/writes.md): multi-part insert, memory and OOM, statistics on
  chosen columns, scheduled materialization.
- [references/reads.md](references/reads.md): offline, online, shared-store, time-sliced,
  time-travel and filtered reads, and previews.
- [references/table-layout.md](references/table-layout.md): table format, partitioning,
  clustering and `fg.optimize()`.
- [references/embeddings.md](references/embeddings.md): an embedding feature group and
  similarity search.
- [references/changes.md](references/changes.md): deleting rows and evolving the schema.

---

## Next Steps

- Serve these features for training/inference: **hops-fv** (build a feature view over this FG). The feature view, not the feature group, is where you attach MDTs and ODTs: it applies the same transformations in training and inference, preventing training/serving skew.
- Explore / query the data: **hops-data-discovery**, **hops-trino-sql**.
- Schedule the pipeline as a recurring job: **hops-job**.
