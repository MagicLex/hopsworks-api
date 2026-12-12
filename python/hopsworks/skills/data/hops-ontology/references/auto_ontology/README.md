# Building an ontology system

The build of the `ontology` factory, phase by phase, for Claude Code in a Hopsworks terminal, run as `/hops-factory-ontology <slug>` in the system's directory.
Each phase starts with `status: running` and `started` in its block of `system.yaml` and ends with `status: met` and `finished`, written as the factory command says (never in place: `hops factory system write-doc`).
Names and shapes are fixed by the HWORKS-3744 contract; nothing here may rename them.

## Before the first phase

The system's directory is in the project's files, which the app and the jobs read from HopsFS: in a Hopsable sandbox, `Users/<user>/systems/<slug>` under the project's mount, `/Projects/$HOPSWORKS_PROJECT_BACKING_NAME` (`cat /run/hopsfs/status.json` says `mounted`), never `/workspace`.
Run the build from it:

```bash
SLUG=<slug>                                  # the system, also the app's name
SLUG_=${SLUG//-/_}                           # feature groups and the semantic project use underscores
REF=$(python -c "import hopsworks, pathlib; print(pathlib.Path(hopsworks.__file__).parent / 'skills/data/hops-ontology/references/auto_ontology')")
SYSTEM_DIR=$(python -c "import os, pathlib; files = pathlib.Path('/Projects', os.environ['HOPSWORKS_PROJECT_BACKING_NAME']); print(pathlib.Path.cwd().resolve().relative_to(files.resolve()))")
echo "$SYSTEM_DIR"                           # project-relative, such as Users/meb10000/systems/sales-ontology; an error: not in the project's files
AO_COMMIT=$(grep -o '@[0-9a-f]\{40\}' $REF/requirements.txt | tr -d @)
echo "$AO_COMMIT"                            # the commit of the ontology app the system runs
```

Then read which ontology app `python-feature-pipeline` ships, which the reqs and env phases decide on: `hops env libraries python-feature-pipeline --json` lists `auto-ontology-server` when its image ships an app at all; then run `$REF/app_commit.py` there as a Python job, which prints the app's version, the commit pip recorded for it, and the image's `HOPS_ONTOLOGY_EMBEDDING`:

```bash
cp $REF/app_commit.py .
```

```python
import hopsworks

SLUG, SYSTEM_DIR = "<slug>", "<SYSTEM_DIR>"
project = hopsworks.login()
api = project.get_job_api()
config = api.get_configuration("PYTHON")
config["appPath"] = f"/Projects/{project.backing_name}/{SYSTEM_DIR}/app_commit.py"
config["environmentName"] = "python-feature-pipeline"
job = api.create_job(f"{SLUG}-app-commit", config)
execution = job.run(await_termination=True)
out, _ = execution.download_logs()
print(open(out).read().strip().splitlines()[-1])    # {"version": "1.3.0", "commit": null, "embedding": "hopsable"}
job.delete()
```

Delete `app_commit.py` from this directory afterwards, and keep the printed line as `IMAGE_APP`.
The image ships the pinned app when its `commit` is `$AO_COMMIT`, or when its `commit` is null and its `embedding` is `hopsable`: Hopsable's image installs the pinned commit from an archive, which records no commit, and marks it with `HOPS_ONTOLOGY_EMBEDDING=hopsable`.
Any other image that installed the app from a wheel records no commit and does not match the pin.
With `embedding` `hopsable` the app and the jobs embed on Hopsable's platform embedding model whatever `ontology.yaml` names, so the build takes `embedding_mode: hopsable` whatever the answer, and says so in the reqs phase's report when the answer was another mode.

A system's sources are feature groups: the tables of a SQL data source, which the ingest job mounts as external feature groups and reads through the project's Trino catalog of the data source, and cached, stream or external feature groups picked directly.
Its jobs compile business terms into a relate graph store whose root is `relate/graph/` in this directory, with a project copy in `Resources/ontology/$SLUG/graph/` that every member reads, and its vectors into a second relate store, `relate/vectors/`, which whoever can read this directory reads: only the owner when it is in their home folder.
The vectors store's text holds sample values, so it has no project copy.
Compile also generates the system's semantic project under `Resources/ontology/$SLUG/semantic`, whose metrics the chat queries through the Hopsworks semantic layer.
A system with documents, glossaries and guides in project directories, has a sixth job, `<slug>-documents`, which reads them into passages in three feature groups of the system and what they state into the graph, which the chat answers from with citations ([documents](documents.md#documents)).
The jobs record what they create in this directory's `system.yaml`, which the factory wrote: the catalogs and mounts under `sources`, the semantic project under `semantic_project`, the documents feature groups under `documents.writes`.
Never move or rename `system.yaml`: a job that does not find it beside `ontology.yaml` records nothing, and `hops factory system delete` then keeps what the system created.
A system built before `ontology.yaml` schema version 2 is not upgraded: its app refuses to start on the new app; delete it with `hops factory system delete <slug> --assets` and build it again.

The form's answers are in `requirements`, each under its field id:

| Key | Values |
| --- | --- |
| `requirements.data_sources` | a list of `{name, tables, exclude, database}`: `tables` comma-separated, empty for every table; `exclude` comma-separated names or patterns, only with every table; `database` empty unless the data source lists several |
| `requirements.feature_groups` | the picked feature groups, each with its `name` and `version` |
| `requirements.all_feature_groups` | true for every feature group of the project instead of the picked ones |
| `requirements.feature_group_exclude` | comma-separated names or patterns, only with `all_feature_groups` |
| `requirements.documents` | a list of `{path, kinds, scan, include, exclude, language}`, empty for a system without documents: `path` a project directory or file; `kinds` `[glossary]`, `[guide]` or both; `scan` true or false; `include` and `exclude` comma-separated patterns, `language` such as `sv`, each empty when not answered; an entry may also carry `role_addresses`, a list of words, which the form does not ask for and only a change asked for in the system's chat adds |
| `requirements.semantic_project`, `requirements.semantic_mode` | the semantic project's name, empty for `<slug_>`; `FOLLOW` or `PINNED` |
| `requirements.describe_tables` | true or false |
| `requirements.llm_mode`, `requirements.llm_fast_mode`, `requirements.embedding_mode` | `gateway` (the form's default for the LLM roles), `external` or `local`, and for `embedding_mode` also `cpu` (the form's default), the model loaded on CPU by the app and the jobs, `deployment`, a CPU deployment in the project, and `hopsable`, Hopsable's platform embedding model (384 dimensions), which an image with `embedding` `hopsable` in `IMAGE_APP` imposes; an answer without `llm_fast_mode` takes `llm_mode` for it; `external` is not offered on Hopsable, which meters LLM calls at the gateway |
| `requirements.vision_model` | the model that reads scanned pages, on the LLM's endpoint: a model on the gateway, on `LLM_URL`, or a deployment of the project for a local LLM; empty for the LLM's own model |
| `requirements.llm_gateway_model`, `requirements.llm_fast_gateway_model`, `requirements.embedding_gateway_model` | the model on the LLM gateway of each role set to `gateway`: `<provider>/<model>` as a cluster administrator registered it, or the name of a vLLM deployment of the project. Left out, `llm_gateway_model` is `$HOPS_ONTOLOGY_LLM_MODEL`, else `hopsable-anthropic/claude-sonnet-5-5`, and `llm_fast_gateway_model` is `$HOPS_ONTOLOGY_LLM_FAST_MODEL`, else `hopsable-anthropic/claude-haiku-5-5`; `embedding_gateway_model` has no default |
| `requirements.embedding_deployment_model` | with `embedding_mode` `cpu` or `deployment`, `intfloat/multilingual-e5-base` (the form's default), `intfloat/multilingual-e5-small`, or `registry`, a sentence-transformers model already in the project's Model Registry; the rows of [The embedding model on CPU](models-cpu.md#the-embedding-model-on-cpu) |
| `requirements.embedding_registry_model`, `requirements.embedding_registry_version` | with `embedding_deployment_model: registry`, the model's name in the Model Registry and its version, absent for the newest |
| `requirements.embedding_query_prefix`, `requirements.embedding_passage_prefix` | with `embedding_deployment_model: registry`, the text the model expects before a question and before a stored text, absent for none; the form drops a trailing space, so a prefix ending in `:` gets one back (e5's are `query: ` and `passage: `) |
| `requirements.embedding_dim` | the string `"1024"` (the default) or `"2048"`; `embedding_mode: local` always gets 2048, and `embedding_mode` `cpu` or `deployment` the size the model answers |
| `requirements.ingest_cadence`, `requirements.compile_cadence` | `daily`, `weekly` or `on_demand` |
| `requirements.pii_detection` | true or false |
| `requirements.example` | `wwi` for the sales example, else absent |
| `requirements.description` | who asks questions, and about what |

An example system never asks: a gap goes under `unavailable` and is named at the end.

## Phase files

Run the phases in order, each from its file, read whole:

- [reqs](reqs.md)
- [env and models](env-models.md)
- [models on CPU and models the cluster cannot download](models-cpu.md)
- [app and sources](app-sources.md)
- [documents](documents.md)
- [compile and verify](compile-verify.md)

## Which LLM role each step uses

`llm` is the strong role and `llm_fast` the cheap one.
A call on `llm_fast` that fails after its retries is made again on `llm`, and a step whose `llm_fast` client cannot be built uses `llm`.

| Step | Where | Role |
| --- | --- | --- |
| Detect the columns that hold personal data | ingest, with `pii_detection` | `llm_fast` |
| Transcribe a page without text | documents, with `scan` | `llm.vision_model`, else `llm`'s model, on `llm`'s endpoint |
| What a document states, and which of the system's terms a document's term is | documents | `llm` |
| A table's term, with its description and synonyms | compile | `llm_fast` |
| Suggest foreign keys | compile | `llm_fast` |
| Joins between terms (semantic foreign keys) | compile | `llm` |
| Descriptions of columns and of their column attributes | compile | `llm_fast` |
| The columns that name a term's entities | compile | `llm_fast` |
| The measures and metrics of the semantic project | compile | `llm` |
| Suggested questions of the semantic project | compile | `llm` |
| Entity resolution: which spellings name one entity | compile, resolve | `llm` |
| The chat's semantic query, a drafted metric, or an answer from the documents with its citations | app | `llm` |
| The answer in words, and a query's answer merged with what the documents state | app | `llm_fast` |
| Rewrite a follow-up question to stand alone | app | `llm_fast` |
| Charts of an answer | app | `llm_fast` |
| Entity coverage of a question | app | `llm` |
