# Building an ontology system: app and sources

Part of [the build](README.md), which says how a phase starts and ends; the variables of [Before the first phase](README.md#before-the-first-phase) are set.

## app

Copy the launchers, the agent's with the system's directory written into it, then deploy the system's chat agent, create the app in `$ENV`, translate its text when `ontology.yaml` has `ui`, start it, and give the agent its chat app.

```bash
cp $REF/app.py . && mkdir -p jobs && cp $REF/jobs/*.py jobs/
sed "s|<SYSTEM_DIR>|$SYSTEM_DIR|" $REF/agent.py > agent.py
```

1. **Deploy the chat agent.**
   The chat is an agent deployment of the Hopsworks agent SDK: it holds each member's conversations, traces every turn and records the thumbs a member gives a reply on its trace.
   It runs no model: it asks the app, which reads the ontology, for whoever is chatting, so it is small and makes no LLM call of its own.
   It is started here and not waited for, since the app's start below takes longer.
   Its name is the one `system.yaml` records for it, and a system that records none yet gets the name `agent_name` in [agent_deployment.py](agent_deployment.py) gives its slug: `<slug>agent` for a slug without dashes, else the slug without them, `agent` and the positions of its dashes joined by `x` (`sales-ontology` gives `salesontologyagent5`), so no two slugs share a name.
   A name longer than 46 characters, the most the deployment's Kubernetes objects take, gives way to the slug's first 29 letters and digits, `agent` and 12 hex digits of the slug's sha256: two long slugs share such a name only when those digits agree.
   A recorded name is used as it is, whatever its length.
   A deployment of that name that already exists is updated only when its description names this system; any other stops the block with an `AgentConflict` before anything is changed.

   ```python
   import sys

   import os
   import hopsworks
   import yaml
   from hsml.deployment_memory_config import DeploymentMemoryConfig
   from hsml.resources import PredictorResources, Resources

   SLUG, ENV = "<slug>", "<ENV>"
   REF = os.path.join(os.path.dirname(hopsworks.__file__), "skills/data/hops-ontology/references/auto_ontology")

   sys.path.insert(0, REF)
   from agent_deployment import check_agent, description, name_for

   AGENT = name_for(SLUG, yaml.safe_load(open("system.yaml")))
   project = hopsworks.login()
   existing = project.get_model_serving().get_deployment(AGENT)
   if existing is not None:
       check_agent(existing, SLUG)
   agent = project.get_agent_serving().deploy_agent(
       "agent.py",
       name=AGENT,
       environment=ENV,                        # the app's: it ships the agent's code and the agent SDK
       description=description(SLUG),
       framework="custom",                     # its steps are its own spans
       chat_config="hopsworks",                # it speaks the Hopsworks agent protocol
       tracing={"enabled": True},              # the thumbs are recorded on a turn's trace
       # The conversations only: the app plans a question with the turns it kept itself,
       # so nothing is folded or searched here, and the agent needs no model.
       memory=DeploymentMemoryConfig(long_term=False, search=False),
       resources=PredictorResources(limits=Resources(cores=None, memory=1024, gpus=None)),
   )
   try:
       agent.restart(await_running=5) if agent.is_running() else agent.start(await_running=5)
   except Exception as starting:               # still starting after the first poll, as expected
       print(type(starting).__name__, str(starting)[:200])
   print(agent.name, agent.id)
   ```

   Record the agent under `serving.deployments` at once, under the name it printed, as the end of this phase shows: step 5, verify and every later build read its name from there.
   An `AgentConflict` deploys and records nothing: leave the deployment it names as it is, tell the user what the message says, skip step 5 and record `chat: app`, as for an agent that did not start.

2. **Create it.**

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

3. **Its language.** With `ui` in `ontology.yaml`, run the block of [The UI language](#the-ui-language) now, once: it creates `<slug>-translate` and runs it, and the first page a member sees is then in that language.
   The job looks the app up as every job of the system does, so it runs after the app exists, and needs none of the app's tables, so it runs before the app first starts.
   A run that fails printed the end of its log: tell the user what it says and go on, since the app then shows English; [The UI language](#the-ui-language) says how to run it again.
4. **Start it.**

   ```python
   import hopsworks

   SLUG = "<slug>"
   apps = hopsworks.login().get_app_api()
   apps.get_app(SLUG).run(await_serving=True)
   app = apps.get_app(SLUG)
   print(app.state, app.serving, app.table_prefix, app.table_count)
   ```

5. **The agent's chat app.**
   The app's **Chat** page is the agent's chat app, a second Hopsworks app that runs the agent SDK's chat page (`@hopsworks/agent-chat`, in `python-app-pipeline`) with the ontology's page: the questions a conversation starts from, the chat's steps, and under each reply the answer's query, chart or table as the app shows them.
   Its page goes into the chat app's folder first, with the app's name written into it, so that the chat app's first start from that folder builds it.

   ```bash
   AGENT=$(python $REF/agent_deployment.py "$SLUG")   # the name step 1 recorded
   mkdir -p /Projects/<backing name>/Resources/chat-apps/${AGENT}_chat/web
   sed "s|<app>|$SLUG|" $REF/chat/web/main.jsx > /Projects/<backing name>/Resources/chat-apps/${AGENT}_chat/web/main.jsx
   cp $REF/chat/web/ontology.css /Projects/<backing name>/Resources/chat-apps/${AGENT}_chat/web/
   ```

   ```python
   import sys
   import time

   import os
   import hopsworks
   import yaml

   SLUG = "<slug>"
   REF = os.path.join(os.path.dirname(hopsworks.__file__), "skills/data/hops-ontology/references/auto_ontology")

   sys.path.insert(0, REF)
   from agent_deployment import name_for

   AGENT = name_for(SLUG, yaml.safe_load(open("system.yaml")))
   project = hopsworks.login()
   agent = project.get_agent_serving().get_agent(AGENT)
   status = agent.deployment.get_state().status
   for _ in range(120):                        # ten minutes at most; it was started in step 1
       if status in ("Running", "Failed", "Stopped"):
           break
       time.sleep(5)
       status = agent.deployment.get_state().status
   print(agent.name, status)
   agent.create_chat_app(f"{AGENT}_chat")      # the one it has, when it has one
   chat = agent.customize_chat_app()           # starts it again from Resources/chat-apps/<agent>_chat
   apps = project.get_app_api()
   for _ in range(60):                         # five minutes at most
       if apps.get_app(chat.name).serving:
           break
       time.sleep(5)
   print(chat.name, apps.get_app(chat.name).serving)
   ```

Serving means `/health` answered the readiness probe; a `table_count` above zero means the app created its tables on start.
With `embedding_mode: cpu` the app copies the model's files to its pod's disk and loads them before it serves, which each start of a pod waits for; it refuses to start, naming the fix, when its environment has no torch or sentence-transformers, the model's version is not in the Model Registry, or the model answers another size than `embedding.dimension`.
Every job but `<slug>-translate` refuses to start until the app has created its tables, so the app comes before the `sources` phase.
Then check it through the app proxy: `hops ontology status <slug>` prints the facts and, before ingest and compile, exits 1 with blockers such as no source ingested and the ontology not compiled, which is expected here; an HTTP error is not.
An error that names `hopsable_proxy_enabled` means the cluster mints this client no app proxy token (a Terminal's session gets one from Hopsworks 5.3; a client with an API key only with that variable set), which every `hops ontology` command but `checkpoint` needs: record `proxy_tokens: disabled` in the `app` block and go on, since the app serves, as step 4 printed.
The later phases say what replaces a `hops ontology` command then: `checkpoint` reads the project's copy of the graph, and verify asks its questions through the chat agent.
A Terminal refuses `kubectl port-forward` and `kubectl exec`, so nothing reaches the app around the proxy.
A failed start: `hops app logs <slug>`, fix, `hops app start <slug>`, at most five times.
The agent's state is `Running` once its pod answers; one that failed says why in `hops deployment logs <agent>`.
The chat app's log (`hops app logs <agent>_chat`) says when its page did not build, in which case it serves the SDK's default page: the chat still answers, without the ontology's starting questions or the results under the replies.
While the agent has no chat app that serves, the app's **Chat** page is the app's own chat, which asks the app directly and records no trace or feedback: when the agent or its chat app did not start, tell the user why, record `chat: app` in the `app` block, and go on.

Record `app: {status: met, name: <slug>, url: /hopsworks-api/pythonapp/<backing name>/<slug>/, table_prefix: <prefix>, chat: agent, ui: {language: <code>, translated: <true or false>}}`: the phase's block is the app's; `ui` only with `ui` in `ontology.yaml`, and `translated` false with the run's error when it failed; `proxy_tokens: disabled` only on a cluster that mints none.
Record the agent under `serving.deployments` as `{deployment: <agent>, role: agent, chat_app: <agent>_chat}`, with `<agent>` the name step 1 printed and never renamed afterwards, beside the system's model deployments: it is this system's own, so `hops factory system delete <slug> --assets` deletes it, Hopsworks deletes its chat app with it, and the delete removes the chat app's folder, `Resources/chat-apps/<agent>_chat`.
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
   - **Static catalogs**: the stage created the catalog and stopped with the time of Trino's next restart, after which Trino loads it. An administrator can apply it sooner: in Cluster settings, Query Engine, select the catalog under the pending catalogs, approve it and press **Restart Trino**, which interrupts running queries. Say so in the report, and resume this phase after that time or once the administrator has restarted Trino; never restart Trino.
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

