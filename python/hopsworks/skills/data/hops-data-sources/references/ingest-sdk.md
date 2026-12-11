# Ingest from the SDK: one table, many tables in one job, Google Sheets

`hops fg ingest` (SKILL.md) covers one table from the CLI.

In the SDK the same settings sit inside `loading_config`: `SinkJobConfiguration(loading_config=LoadingConfig(loading_strategy="INCREMENTAL_ID", source_cursor_field="id", initial_value="0"))` (`from hopsworks.core import LoadingConfig, SinkJobConfiguration`). A dict passed as `sink_job_conf` takes the response shape: `{"loading_config": {"loading_strategy": "INCREMENTAL_ID", "incremental_loading_config": {"source_cursor_field": "id", "initial_value": "0"}}}`; loading keys at its top level are refused.

`write_mode="APPEND"` does not keep earlier runs: a full load (the default `LoadingConfig`) replaces the group at the start of each run. To keep history, `LoadingConfig(loading_strategy="FULL_LOAD", append=True)` (`--strategy append` in the CLI), with a primary key that differs per run. The CLI takes no transform, so there the key is made of source columns. A history of every poll keyed on a column the transform adds needs this SDK form, with `features` given in full: the schema read from the source lacks the added column, and the key check fails without it.

```python
from hsfs.feature import Feature
from hopsworks.core import LoadingConfig, SinkJobConfiguration
from hopsworks.core.rest_endpoint import RestEndpointConfig

fg = fs.create_feature_group(
    name="departures",
    version=1,
    primary_key=["journey_id", "polled_at"],
    features=[Feature("journey_id", "bigint"), Feature("destination", "string"), Feature("polled_at", "timestamp")],
    data_source=fs.get_data_source("sl"),
    sink_enabled=True,
    sink_job_conf=SinkJobConfiguration(
        loading_config=LoadingConfig(loading_strategy="FULL_LOAD", append=True),
        endpoint_config=RestEndpointConfig(relative_url="sites/9001/departures"),
        transform_script_path="Resources/ingest/add_polled_at.py",  # sets df["polled_at"] = pd.Timestamp.now(tz="UTC")
    ),
)
fg.save()
```

The transform script is a `HopsIngestionTransformer` (below) whose `transform` sets the column. An incremental `source_cursor_field` must be a field the source returns; a column the transform adds is not there when the cursor is read.

```python
import hopsworks
from hopsworks.core import SinkJobConfiguration
from hopsworks.core.rest_endpoint import RestEndpointConfig

project = hopsworks.login()
fs = project.get_feature_store()

fg = fs.create_feature_group(
    name="events",
    version=1,
    primary_key=["id"],
    data_source=fs.get_data_source("my_connector"),   # the source to pull from
    sink_enabled=True,                                 # provision a sink job
    sink_job_conf=SinkJobConfiguration(
        write_mode="APPEND",
        # REST sources: describe the endpoint to pull.
        endpoint_config=RestEndpointConfig(relative_url="v1/events", query_params={"limit": 1000}),
        # Optional custom transform: a SCRIPT PATH in HopsFS, not a local import.
        transform_script_path="Resources/ingest/transform.py",
    ),
)
fg.save()

# size the job's worker from the backend estimate before the first run (see "Size resources before ingesting")
# pass the knobs the job runs with: the transform script adds to the estimate
est = fs.get_data_source("my_connector").estimate_ingestion_resources(
    fg, write_mode="APPEND", transform_script_path="Resources/ingest/transform.py"
)
# merge into the existing resources: assigning a fresh dict resets gpus, shmSize and diskGb
fg.sink_job.config["resourceConfig"] = {
    **(fg.sink_job.config.get("resourceConfig") or {}),
    "memory": est["recommendedMemoryMb"],
    "cores": est["recommendedCpuCores"],
}
fg.sink_job.save()

fg.sink_job.run()   # runs the ingestion job server-side (see hops-job to monitor)
```

The custom transform is a Python file uploaded to HopsFS and executed inside the ingestion environment, where `dlt` is installed. Write it as a script and point at it with `transform_script_path`; do not import `dlt` in your interactive session.

```python
# Resources/ingest/transform.py: runs in dlthub-ingestion-pipeline, not locally.
import pandas as pd
from dlt.destinations.impl.hopsworks_fg import HopsIngestionTransformer

class MyTransformer(HopsIngestionTransformer):
    def transform(self, df: pd.DataFrame, context: dict) -> pd.DataFrame:
        return df  # model-independent only; do encoding/scaling in a feature view
```

`from dlt.destinations...` resolves only in that server environment. Importing it in the interactive venv raises `ModuleNotFoundError`, which is why the transform is referenced by path, never imported into your session.

### Tag the ingested table as bronze

A table ingested raw is a bronze table of an analytics layer; tag it so the Factory offers it as a source for a silver layer (**hops-analytics**).
The UI's ingestion review has a "Tag as a bronze table" checkbox, off by default; from code, tag each feature group after it is created:

```python
fg.add_tag("analytics_table", {"layer": "bronze", "lifecycle": "dev"})
```

## Ingest many tables with one job

**This is the default whenever more than one table is ingested from the same connector.** The per-feature-group `sink_job` above creates one ingestion job per feature group: use it only for a single table. To copy several source tables under a **single** job (one worker pod per table, at most `table_parallelism` at a time), create the ingestion job first and pass it in as each feature group is created. Only fall back to a loop of per-FG sink jobs when the tables come from different connectors or genuinely need independent schedules.

Create the empty job with `data_source.new_ingestion_job(name)`, then pass it as `sink_job=` to each feature group. A new feature group is registered as a target by its `.save()`, and one that exists already when `get_or_create_feature_group` returns it, both **locally**; nothing is created on the server until you call the job's `.save()`, so a failed or partial set of feature groups never leaves a half-built job behind. It is one job to schedule, run, and monitor instead of N.

```python
import hopsworks
from hopsworks.core import SinkJobConfiguration

project = hopsworks.login()
fs = project.get_feature_store()

ds = fs.get_data_source("my_connector")   # the source all targets pull from

# 1. create the ingestion job first
job = ds.new_ingestion_job(
    name="crm_nightly_ingest",
    table_parallelism=2,                  # tables copied concurrently: 1 up to the number of targets
    write_mode="APPEND",                  # job-level default for every target
)

# 2. pass it in as each feature group is created
accounts = fs.get_or_create_feature_group(
    "accounts", version=1, data_source=ds,
    sink_enabled=True, sink_job=job,
)                                         # an existing "accounts" is registered as a target here
contacts = fs.get_or_create_feature_group(
    "contacts", version=1, data_source=ds,
    sink_enabled=True, sink_job=job,
    sink_job_conf=SinkJobConfiguration(write_mode="MERGE"),   # override this table only
)
for fg in (accounts, contacts):
    if fg.id is None:                     # a new one is created, and registered, by save();
        fg.save()                         # saving one that exists is refused, so a rerun skips it

# 3. size each table's worker from the backend estimate (see "Size resources before ingesting")
for fg in (accounts, contacts):
    est = ds.estimate_ingestion_resources(fg, write_mode="MERGE" if fg.name == "contacts" else "APPEND")
    job.set_resource_config(fg, resource_config={"memory": est["recommendedMemoryMb"], "cores": est["recommendedCpuCores"]})

# 4. create the job with all its targets, then run it
job.save()   # ONE atomic create with both feature groups as targets
job.run()    # runs the multi-table job server-side (see hops-job to monitor)
```

A feature group's own `sink_job_conf` supplies that target's overrides: the settings the config was created with or assigned, whatever their value, so `SinkJobConfiguration(write_mode="APPEND")` appends under a job created with `write_mode="MERGE"`, and a feature group with a bare config (or none) inherits the job-level defaults. Each target's column mappings are generated automatically from its feature group's schema. Where the SDK sanitized a source column name (e.g. `"Total Amount"` -> `total_amount`), the mapping back to the original source column is added for you, just like a single-table sink job. For REST sources, the endpoint from the feature group's data source is carried onto its target automatically. Attach a schedule with `schedule_config=` on `new_ingestion_job` to run the whole set on a cadence.

Passing `sink_job=` to `get_or_create_feature_group` registers the feature group whether it is newly created or already exists, so re-running the same script rebuilds the full job. To add a feature group object you already hold (not via `get_or_create`), call `job.add_target(fg)` before `job.save()`. `add_target` does not read the feature group's own `sink_job_conf`: give the table's settings as keywords, so `job.add_target(fg, write_mode="APPEND")` appends that table under a job that merges, as `sink_job_conf=SinkJobConfiguration(write_mode="APPEND")` does through `sink_job=`.

### Control and monitor individual tables

A multi-table job runs one worker pod per table, and you can act on a single table by its index in the target list (the order you added them):

```python
execution = job.run()          # or job.job.get_executions()[0] for a running one

# Stream one table's live pod log (progress while it is still running), rather
# than the whole job's archived stdout/stderr from execution.download_logs().
podlog = execution.get_pod_logs(table_index=1, lines=200)
print(podlog.status, podlog.log)   # status: AVAILABLE / WAITING_FOR_POD / ...

execution.stop_table(1)        # stop just that table; the others keep running
execution.stop()               # stop the whole execution
```

To exclude a table from *future* runs (rather than stopping the current one), disable it on the job and re-run:

```python
job.set_table_enabled(fs.get_feature_group("contacts", 1), enabled=False)
job.run()                      # "contacts" is skipped; its config and mappings are kept
```

`set_table_enabled` works on a job object you hold; it re-saves the job when it has already been created. `enabled=False` at creation time (via a target or `sink_job_conf`) does the same up front.

### Size resources before ingesting

**Always** size an ingestion job's workers with `data_source.estimate_ingestion_resources` before its first run; never guess memory and CPU, and never leave the defaults unchecked. The backend derives a recommendation from the target feature group's schema and the runtime knobs you pass, so pass the same `write_mode`, `loading_strategy`, `transform_script_path`, batch sizes and worker counts the job will run with (a bigger batch or more workers raises the estimate). Leave `batch_size` and `sql_source_fetch_chunk_size` out unless you set them on the job too: the backend then applies the same per-source defaults as the job. `batch_size` is 800 rows for REST, CRM and Google Sheets sources, which the job writes while it pages the source, and 100000 for the others. `sql_source_fetch_chunk_size` applies to SQL sources only (default 50000); other sources are read page by page and ignore it. The estimate never recommends less than 2048 MB, and the backend refuses to save a job or a table with a lower `memory`: the worker needs that much to start and log in to Hopsworks, however small the batches are.

The estimate needs the feature group to exist, so call it after the feature group's `save()` and before the job runs:

```python
est = ds.estimate_ingestion_resources(
    fs.get_feature_group("contacts", 1),
    write_mode="MERGE",
)
print(est["recommendedMemoryMb"], est["recommendedCpuCores"], est["confidence"])
resources = {"memory": est["recommendedMemoryMb"], "cores": est["recommendedCpuCores"]}

# multi-table job: set it on the table's target, which keeps the target's column mappings and overrides
job.set_resource_config(fs.get_feature_group("contacts", 1), resource_config=resources)

# single-table sink job: merge it into the job's resources, keeping gpus, shmSize and diskGb
fg.sink_job.config["resourceConfig"] = {**(fg.sink_job.config.get("resourceConfig") or {}), **resources}
fg.sink_job.save()
```

Do not re-add a table with `job.add_target(fg, resource_config=...)` to set its resources: that replaces the target, dropping the column mappings and overrides it got from `sink_job=`. The returned dict also carries `peakStage`, `reasons`, and `warnings` explaining the recommendation; tell the user about any warning. Pass `configured_memory_mb`/`configured_cpu_cores` to have the estimate compare against resources you already plan to give the job.

## Ingest from Google Sheets

Google Sheets is an independent top-level connector (type `GOOGLE_SHEETS`) authenticated by a GCP service-account JSON keyfile.
Ingestion uses DLTHub under the hood; the sheet tab name maps to `range_names` and the spreadsheet ID maps to `spreadsheet_url_or_id` in the dlt config.

**Prerequisites**

1. Upload the service-account JSON keyfile to HopsFS (e.g. `Resources/gsheets-key.json`).
2. Share the spreadsheet with the service account email (`... @<project>.iam.gserviceaccount.com`) and enable the Google Sheets API in your GCP project.

**Create the connector (UI or SDK)**

In the UI: Storage Connectors → New → Google Sheets.
Fill in the keyfile path.
The spreadsheet ID is optional at connector level: you can leave it blank and provide it per feature group instead.

```python
# The connector only needs to be created once.
connector = fs.get_data_source("my_google_sheets_connector").storage_connector
```

**Ingest a sheet into a feature group**

Provide the sheet tab name via `DataSource.table`.
If the spreadsheet ID was not set on the connector, pass it via `DataSource.spreadsheet_id`.

```python
import hopsworks
from hsfs.core.data_source import DataSource

project = hopsworks.login()
fs = project.get_feature_store()

connector = fs.get_data_source("my_google_sheets_connector").storage_connector

fg = fs.create_feature_group(
    name="budget_actuals",
    version=1,
    primary_key=["id"],
    data_source=DataSource(
        storage_connector=connector,
        table="Q1 Actuals",           # sheet tab name (required)
        spreadsheet_id="1BxiMVs…",   # omit if already set on the connector
    ),
    sink_enabled=True,
)
fg.save()

fg.sink_job.run()   # copies the sheet into the managed feature group
```

**Multiple sheet tabs → multiple feature groups**

Each feature group targets one sheet tab. Reuse the same connector and vary `table` (and `spreadsheet_id` if the tabs live in different spreadsheets). As with any multi-table ingest, default to ONE multi-table job for all tabs (see [Ingest many tables with one job](#ingest-many-tables-with-one-job)) rather than one sink job per tab:

```python
ds = fs.get_data_source("my_google_sheets_connector")

job = ds.new_ingestion_job(name="gsheets_ingest", table_parallelism=2)

for tab, fg_name in [("Users", "gs_users"), ("Orders", "gs_orders")]:
    fg = fs.get_or_create_feature_group(
        name=fg_name,
        version=1,
        primary_key=["id"],
        data_source=DataSource(storage_connector=connector, table=tab),
        sink_enabled=True,
        sink_job=job,
    )                       # local: an existing feature group is registered as a target here
    if fg.id is None:
        fg.save()           # a new one is created, and registered, by save()
    est = ds.estimate_ingestion_resources(fg)   # size the tab's worker before the first run
    job.set_resource_config(fg, resource_config={"memory": est["recommendedMemoryMb"], "cores": est["recommendedCpuCores"]})

job.save()   # ONE atomic create with every tab as a target
job.run()    # one job copies all tabs, one worker pod per tab
```
