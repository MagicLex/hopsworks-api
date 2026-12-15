# Building an ontology system: app and sources

Part of [the build](README.md), which says how a phase starts and ends; the variables of [Before the first phase](README.md#before-the-first-phase) are set.

## app

Copy the launchers verbatim, then create the app in `$ENV`, translate its text when `ontology.yaml` has `ui`, and start it.

```bash
cp $REF/app.py . && mkdir -p jobs && cp $REF/jobs/*.py jobs/
```

1. **Create it.**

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
   print(app.name, app.state)
   ```

2. **Its language.** With `ui` in `ontology.yaml`, run the block of [The UI language](#the-ui-language) now, once: it creates `<slug>-translate` and runs it, and the first page a member sees is then in that language.
   The job looks the app up as every job of the system does, so it runs after the app exists, and needs none of the app's tables, so it runs before the app first starts.
   A run that fails printed the end of its log: tell the user what it says and go on, since the app then shows English; [The UI language](#the-ui-language) says how to run it again.
3. **Start it.**

   ```python
   import hopsworks

   SLUG = "<slug>"
   apps = hopsworks.login().get_app_api()
   apps.get_app(SLUG).run(await_serving=True)
   app = apps.get_app(SLUG)
   print(app.state, app.serving, app.table_prefix, app.table_count)
   ```

Serving means `/health` answered the readiness probe; a `table_count` above zero means the app created its tables on start.
With `embedding_mode: cpu` the app copies the model's files to its pod's disk and loads them before it serves, which each start of a pod waits for; it refuses to start, naming the fix, when its environment has no torch or sentence-transformers, the model's version is not in the Model Registry, or the model answers another size than `embedding.dimension`.
Every job but `<slug>-translate` refuses to start until the app has created its tables, so the app comes before the `sources` phase.
Then check it through the app proxy: `hops ontology status <slug>` prints the facts and, before ingest and compile, exits 1 with blockers such as no source ingested and the ontology not compiled, which is expected here; an HTTP error is not.
A failed start: `hops app logs <slug>`, fix, `hops app start <slug>`, at most five times.

Record `app: {status: met, name: <slug>, url: /hopsworks-api/pythonapp/<project>/<slug>/, table_prefix: <prefix>, ui: {language: <code>, translated: <true or false>}}`: the phase's block is the app's; `ui` only with `ui` in `ontology.yaml`, and `translated` false with the run's error when it failed.
With `<slug>-translate`, also record `{name: translate, job: {name: <slug>-translate}}` under `features.pipelines`, beside the jobs the sources phase records.

### The UI language

The app's own text, its menus, labels and messages, is written in English, the catalog the app ships.
With `ui: {language: <code>}` in `ontology.yaml`, `fr`, `es`, `de` or `it`, the job `<slug>-translate` runs the module `auto_ontology.jobs.translate_ui`, which sends that catalog to the system's LLM (`llm`) and writes the translation to `ui/messages.<code>.json` in this directory, with the English catalog's hash, so that a later run translates only the text that is new or changed, or whose saved translation fails one of its checks as they are now.
The app reads it as it starts, and shows English for whatever it lacks: a key the run left out or could not translate, a translation that fails those checks, or the whole text when the file is missing.
Text the app's server composes, such as an error, the chat's answers and the data, such as term names and documents, stay as they are.

The job is a Python job in `$ENV` like the system's other jobs, with the default arguments `--config <SYSTEM_DIR>/ontology.yaml` and no schedule; the block creates it when the system has none and runs it once:

```python
import hopsworks
import yaml

SLUG, SYSTEM_DIR, ENV = "<slug>", "<SYSTEM_DIR>", "<ENV>"
language = (yaml.safe_load(open("ontology.yaml")).get("ui") or {}).get("language", "en")
project = hopsworks.login()
api = project.get_job_api()
name = f"{SLUG}-translate"
if language == "en":
    print("ontology.yaml has no ui.language: the app shows English")
else:
    if api.get_job(name) is None:
        config = api.get_configuration("PYTHON")
        config["appPath"] = f"/Projects/{project.backing_name}/{SYSTEM_DIR}/jobs/translate.py"
        config["environmentName"] = ENV
        config["defaultArgs"] = f"--config {SYSTEM_DIR}/ontology.yaml"
        config["resourceConfig"].update(cores=2.0, memory=4096, gpus=0)
        api.create_job(name, config)
    execution = api.get_job(name).run(await_termination=True)
    print(name, language, execution.final_status)
    if execution.final_status != "SUCCEEDED":
        out, err = execution.download_logs()
        print(open(err or out).read()[-3000:])
```

**Changing the language later.** Set `ui` in `ontology.yaml` to `{language: <code>}`, with `jobs.translate: <slug>-translate`, or remove both for English.
A system built before the app had a UI language has no `jobs/translate.py` in this directory, which the job runs: copy it from the skill first, as the app phase copies the launchers.

```bash
mkdir -p jobs && cp $REF/jobs/translate.py jobs/
```

Run the block above, which creates `<slug>-translate` when the system has none, then restart the app, which reads the catalog as it starts: `hops app stop <slug>` and `hops app start <slug>`.
Record the new language in the `app` block, and the job under `features.pipelines` when the block created it.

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
    - {name: translate, job: {name: <slug>-translate}}
  writes:
    - {feature_group: "<slug_>_*_entity_alias", version: 1}
    - {feature_group: "<slug_>_*_entity_vectors", version: 1}
sources: {status: met, tables: <n>}
```

`on_demand` records no `schedule`, and the `translate` entry, which the app phase recorded, stays only when that phase created `<slug>-translate`.

