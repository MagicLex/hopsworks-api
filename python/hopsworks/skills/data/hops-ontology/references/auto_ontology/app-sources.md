# Building an ontology system: app and sources

Part of [the build](README.md), which says how a phase starts and ends; the variables of [Before the first phase](README.md#before-the-first-phase) are set.

## app

Copy the launchers verbatim, then create and start the app in `$ENV`.

```bash
cp $REF/app.py . && mkdir -p jobs && cp $REF/jobs/*.py jobs/
```

```python
import hopsworks

SLUG, SYSTEM_DIR, ENV = "<slug>", "<SYSTEM_DIR>", "<ENV>"
apps = hopsworks.login().get_app_api()
app = apps.get_app(SLUG) or apps.create_app(
    SLUG,
    app_path=f"{SYSTEM_DIR}/app.py",        # project-relative: the app runs in <SYSTEM_DIR> on its mount and reads ./ontology.yaml
    environment=ENV,
    memory=3072,                            # four chats at once peak near 2.4 GB with the embedding model in the app
    cores=1.0,                              # the app and one job, 2.2 cores, fit a 4.15-core project quota
    app_kind="CUSTOM",
    entrypoint_command="python app.py",
    app_port=8080,
    readiness_probe_path="/health",
    db_access=True,
    idle_scale_to_zero=False,
    sign_identity=True,                     # the app reads each caller's name, and so their project role, from the proxy
    description=f"Ontology app of the ontology system {SLUG}",
)
app.run(await_serving=True)
app = apps.get_app(SLUG)
print(app.state, app.serving, app.table_prefix, app.table_count)
```

Serving means `/health` answered the readiness probe; a `table_count` above zero means the app created its tables on start.
With `embedding_mode: cpu` the app copies the model's files to its pod's disk and loads them before it serves, which each start of a pod waits for; it refuses to start, naming the fix, when its environment has no torch or sentence-transformers, the model's version is not in the Model Registry, or the model answers another size than `embedding.dimension`.
The jobs refuse to start until the app has created them, so the app comes before the `sources` phase.
Then check it through the app proxy: `hops ontology status <slug>` prints the facts and, before ingest and compile, exits 1 with blockers such as no source ingested and the ontology not compiled, which is expected here; an HTTP error is not.
A failed start: `hops app logs <slug>`, fix, `hops app start <slug>`, at most five times.

Record `app: {status: met, name: <slug>, url: /hopsworks-api/pythonapp/<project>/<slug>/, table_prefix: <prefix>}`: the phase's block is the app's.

## sources

1. **The time spine.** A cumulative or offset metric needs the day time spine, `time_spine_day` version 1, which the semantic project's `models/time_spine.yml` binds by name.
   When `hops fg list` has none, create it, which takes seconds:

   ```bash
   hops semantic time-spine create --start 2000-01-01 --end 2040-12-31
   ```

   Record `time_spine: {feature_group: time_spine_day, version: 1, created: <true when you created it, false when it was there>}`.
   `hops factory system delete` deletes the spine only when the system created it and no other semantic project remains in the project, since any of them may read it.
2. **The jobs.** Create the five jobs, each a PYTHON job in `$ENV` with 1.2 cores, 4096 MB and no GPU, whose default arguments name `ontology.yaml` by its project-relative path:

   ```python
   import hopsworks

   SLUG, SYSTEM_DIR, ENV = "<slug>", "<SYSTEM_DIR>", "<ENV>"
   project = hopsworks.login()
   api = project.get_job_api()
   for name in ["ingest", "compile", "embed", "reset", "resolve"]:
       job_name = f"{SLUG}-{name}"
       if api.get_job(job_name) is None:
           config = api.get_configuration("PYTHON")
           config["appPath"] = f"/Projects/{project.backing_name}/{SYSTEM_DIR}/jobs/{name}.py"
           config["environmentName"] = ENV
           config["defaultArgs"] = f"--config {SYSTEM_DIR}/ontology.yaml"
           config["resourceConfig"].update(cores=1.2, memory=4096, gpus=0)
           api.create_job(job_name, config)
       # create_job's response carries no creator; read the job back for it.
       print(job_name, api.get_job(job_name).creator["username"])
   ```

   Schedule ingest and compile by their cadences, ingest an hour before compile:

   | Cadence | `<slug>-ingest` | `<slug>-compile` |
   | --- | --- | --- |
   | `daily` | `0 0 2 * * ?` | `0 0 3 * * ?` |
   | `weekly` | `0 0 2 ? * MON` | `0 0 3 ? * MON` |
   | `on_demand` | no schedule | no schedule |

   ```bash
   hops job schedule $SLUG-ingest "0 0 2 * * ?"
   hops job schedule $SLUG-compile "0 0 3 * * ?"
   ```

   A scheduled run starts as the job's creator, so record each job's creator.
3. **Ingest.** Run it; the first ingest of a source takes a few minutes, most of it the wait for a new catalog:

   ```bash
   hops job run $SLUG-ingest --wait
   ```

   Its first stage, the sources stage, runs before the job takes the ontology's writer, so a wait for a catalog never blocks the app's edits.
   For each `data_source` entry it uses the project's Trino catalog created from the data source, or creates one and waits, up to five minutes, until a statement on it answers, which is the test, since the catalog's status lags it.
   It reads each table's keys before mounting it, since a feature group's key cannot change: the source's declared keys through the catalog, which Trino answers only in a Data owner's run, else Platform Intelligence's suggestion where it is on, else a column named like a key; a key is kept only when a probe shows it unique and never null, and a table without one is mounted without a key.
   It mounts each selected table that no feature group reads yet, named after the table, its features named after the columns with Trino's types and no statistics, and an event time only for a date or timestamp column.
   It reads a table some feature group already reads through that feature group, and extends only the mounts it created: a column the source gained is added to them, and a changed key or type stops the stage, since it needs a new version of the feature group.
   It records each catalog and each mount in this phase's block, `sources.catalogs` and `sources.mounts`, with `created: true` for what it made and `created: false` for what it found; never edit them.
   Then ingest reads the feature groups and their features into the catalog, detects personal data when `pii_detection` is on, embeds them into the vectors store, and starts `<slug>-compile` as it ends.
4. **When the stage stops.** Its log says why, and the phase is `unmet` with that reason:
   - **Static catalogs**: the stage created the catalog and stopped with the time of Trino's next restart, after which Trino loads it; an administrator can apply it sooner. Resume this phase after that time; never restart Trino.
   - **No catalog, and a Data scientist's run**: a Data owner creates the catalog from the data source, or runs the job once.
   - **A changed key or type** of a mount the system created: a new version of the feature group is needed; tell the user.
5. **Check.** The run ends `SUCCEEDED` (else `hops job logs $SLUG-ingest --stdout`); `sources.catalogs` in `system.yaml` has an entry for every `data_source` entry; every mount in `sources.mounts` exists at its version (`fs.get_feature_group(name, version)`); `hops ontology status <slug>` lists every source with its tables (`sources`) and the feature store with `catalog_present` true; and no `Published the vectors as generation <n>, built for graph generation <m>` line of `hops job logs $SLUG-ingest --stdout` ends with `(behind it)`, which would mean an embedding failed and `hops job run $SLUG-embed --wait` embeds what it left out.

Record, besides what the job wrote into the block:

```yaml
features:
  pipelines:
    - {name: ingest,  job: {name: <slug>-ingest,  schedule: "0 0 2 * * ?", creator: <username>}}
    - {name: compile, job: {name: <slug>-compile, schedule: "0 0 3 * * ?", creator: <username>}}
    - {name: embed,   job: {name: <slug>-embed}}
    - {name: reset,   job: {name: <slug>-reset}}
    - {name: resolve, job: {name: <slug>-resolve}}
  writes:
    - {feature_group: "<slug_>_*_entity_alias", version: 1}
    - {feature_group: "<slug_>_*_entity_vectors", version: 1}
sources: {status: met, tables: <n>}
```

`on_demand` records no `schedule`.
