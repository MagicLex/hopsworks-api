# Building an ontology system

The build of the `ontology` factory, phase by phase, for the system's agent (Claude Code or GitHub Copilot) in a Hopsworks terminal, run as `/hops-factory-ontology <slug>` in the system's directory.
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

Then run step 1 of the env phase, [What the image ships](env-models.md#env), once now, and keep its printed line as `IMAGE_APP`: the reqs phase reads its `embedding`, and the env phase decides from it.
The image ships the pinned app when its `commit` is `$AO_COMMIT`, or when its `commit` is null and its `embedding` is `hopsable`: Hopsable's image installs the pinned commit from an archive, which records no commit, and marks it with `HOPS_ONTOLOGY_EMBEDDING=hopsable`.
With `embedding` `hopsable` the app and the jobs embed on Hopsable's platform embedding model whatever `ontology.yaml` names, so the build takes `embedding_mode: hopsable` whatever the answer, and says so in the reqs phase's report when the answer was another mode.

The app and the jobs keep their data in this directory, beside the code: the graph and the vectors (`relate/`), each member's chat answers and the questions asked (`chats/`, `analytics/`), the dashboard's results (`dashboard/`) and the chat agent's key (`agent/`).
None of it is ever committed, so the repository ignores them before its first commit of a phase:

```bash
for d in relate/ chats/ analytics/ dashboard/ agent/; do grep -qxF "$d" .gitignore 2>/dev/null || echo "$d" >> .gitignore; done
```

A system's sources are feature groups: the tables of a SQL data source, which the ingest job mounts as external feature groups and reads through the project's Trino catalog of the data source, and cached, stream or external feature groups picked directly.
Its jobs compile business terms into a relate graph store whose root is `relate/graph/` in this directory, with a project copy in `Resources/ontology/$SLUG/graph/` that every member reads, and its vectors into a second relate store, `relate/vectors/`, which whoever can read this directory reads: only the owner when it is in their home folder.
The vectors store's text holds sample values, so it has no project copy.
Compile also generates the system's semantic project under `Resources/ontology/$SLUG/semantic`, or into an existing semantic project of the project that the system adopted, whose metrics the chat queries through the Hopsworks semantic layer.
A system with documents, glossaries, guides and other files in project directories, has a sixth job, `<slug>-documents`, which indexes them for search as passages in three feature groups of the system, and reads what the glossaries and guides state into the graph, which the chat answers from with citations ([documents](documents.md#documents)).
A system whose app shows another language than English has the job `<slug>-translate`, which translates the app's own text with the system's LLM into `ui/messages.<language>.json` in this directory, before the app first starts ([The UI language](app-sources.md#the-ui-language)).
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
| `requirements.documents` | the files and directories to index for search, empty for a system without documents: a file `{path, kind}`, with `dir: false` or no `dir`, and `kind` `glossary`, `guide`, `both` or `other`, or no `kind` when the member left it for the app to classify, and a directory `{path, dir: true, kind, recursive, include, exclude}`, read with its subdirectories unless `recursive` is false, which is the only value written, and `include` and `exclude` lists of shell patterns below it, each absent when empty; answers written before the form had a files field have the older shape, `{path, kinds, scan, include, exclude, language}` with `kinds` `[glossary]`, `[guide]` or both, `include` and `exclude` comma-separated, and `scan` and `language` per item, which the build reads as well; an item of either shape may also carry `role_addresses`, a list of words, which the form does not ask for and only a change asked for in the system's chat adds |
| `requirements.documents_scan`, `requirements.documents_language` | for every item: true or false, whether the job reads PDF pages without text with the vision model; the documents' language, such as `sv`, absent when not answered |
| `requirements.semantic_project`, `requirements.semantic_mode` | `{create: true}` for a new project named `<slug_>`, `{create: true, name}` for a new one of that name, or `{create: false, name, id}` for an existing semantic project of the project, which the system adopts; older answers give the name as text, empty for `<slug_>`; `FOLLOW` or `PINNED`, only for a new project, since an adopted one keeps its own |
| `requirements.describe_tables` | true or false |
| `requirements.llm_mode`, `requirements.llm_fast_mode`, `requirements.embedding_mode` | `gateway` (the form's default for the LLM roles) or `local`, and for `embedding_mode` also `cpu` (the form's default), the model loaded on CPU by the app and the jobs, `deployment`, a CPU deployment in the project, and `hopsable`, Hopsable's platform embedding model (384 dimensions), which an image with `embedding` `hopsable` in `IMAGE_APP` imposes; an answer without `llm_fast_mode` takes `llm_mode` for it; Hopsable meters LLM calls at the gateway |
| `requirements.vision_model` | the model that reads scanned pages, on the LLM's endpoint: a model on the gateway, or a deployment of the project for a local LLM; empty for the LLM's own model |
| `requirements.llm_gateway_model`, `requirements.llm_fast_gateway_model` | the model on the LLM gateway of each LLM role set to `gateway`, as the form picked it: `{source: DEFAULT}` for the project's default model (the form's default), or `{source: PROJECT \| SHARED \| EXTERNAL, id}` as `ModelServing.get_llm_models()` lists it, such as `{source: EXTERNAL, id: openai/gpt-5.4}`; an older answer is the model's name as text |
| `requirements.embedding_gateway_model` | with `embedding_mode: gateway`, the embedding model on the LLM gateway as text: `<provider>/<model>`, such as `openai/text-embedding-3-small` (the form's default), or the name of a deployment of the project |
| `requirements.embedding_deployment_model` | with `embedding_mode` `cpu` or `deployment`, `intfloat/multilingual-e5-base` (the form's default), `intfloat/multilingual-e5-small`, or `registry`, a sentence-transformers model already in the project's Model Registry; the rows of [The embedding model on CPU](models-cpu.md#the-embedding-model-on-cpu) |
| `requirements.embedding_registry_model`, `requirements.embedding_registry_version` | with `embedding_deployment_model: registry`, the model's name in the Model Registry and its version, absent for the newest |
| `requirements.embedding_query_prefix`, `requirements.embedding_passage_prefix` | with `embedding_deployment_model: registry`, the text the model expects before a question and before a stored text, absent for none; the form drops a trailing space, so a prefix ending in `:` gets one back (e5's are `query: ` and `passage: `) |
| `requirements.embedding_dim` | the string `"1024"` (the default) or `"2048"`; `embedding_mode: local` always gets 2048, and `embedding_mode` `cpu` or `deployment` the size the model answers |
| `requirements.ingest_cadence`, `requirements.compile_cadence` | `daily`, `weekly` or `on_demand` |
| `requirements.pii_detection` | true or false |
| `requirements.example` | `wwi` for the sales example, else absent |
| `requirements.description` | who asks questions, and about what |
| `requirements.ui_language` | the language of the app's own text: `en` (the form's default), `fr`, `es`, `de` or `it`; absent, in answers written before the form asked it, for `en` |

An example system never asks: a gap goes under `unavailable` and is named at the end.

## system.yaml

Besides the phase blocks, record these keys exactly as shown, here for the slug `sales-ontology`: every name containing `sales-ontology` or `sales_ontology` follows the slug, the models and deployments keep their names, and every model version is the one the models phase imported or reused.
The schedules are for `daily`; `weekly` is `0 0 2 ? * MON`, `0 30 2 ? * MON` and `0 0 3 ? * MON`, and `on_demand` records no `schedule`; the `documents` pipeline is there only with documents, and the `translate` pipeline only with a UI language other than `en`.
The example has every model local: with neither `llm_mode` nor `llm_fast_mode` local leave out `model` and the `nemotronllm` deployment; with `embedding_mode` not local leave out the `nemotronembed` deployment and record `embedding_model` and any deployment of it as the README's models phase does, none for an embedding model on the gateway or external.
`time_spine.created` is true only when the sources phase created the feature group.

```yaml
app: {name: sales-ontology, url: /hopsworks-api/pythonapp/<backing name>/sales-ontology/}
features:
  pipelines:
    - {name: ingest, job: {name: sales-ontology-ingest,  schedule: "0 0 2 * * ?", creator: <username>}}
    - {name: compile, job: {name: sales-ontology-compile, schedule: "0 0 3 * * ?", creator: <username>}}
    - {name: documents, job: {name: sales-ontology-documents, schedule: "0 30 2 * * ?", creator: <username>}}
    - {name: embed, job: {name: sales-ontology-embed}}
    - {name: reset, job: {name: sales-ontology-reset}}
    - {name: resolve, job: {name: sales-ontology-resolve}}
    - {name: translate, job: {name: sales-ontology-translate}}
  writes:
    - {feature_group: "sales_ontology_*_entity_alias", version: 1}
    - {feature_group: "sales_ontology_*_entity_vectors", version: 1}
time_spine: {feature_group: time_spine_day, version: 1, created: true}
embedding_model: {name: Nemotron_3_5_Embed_1B_BF16, version: <imported version>}
model: {name: NVIDIA_Nemotron_3_5_Lightning_30B_A3B_FP8, version: <imported version>}
serving:
  deployments:
    - {deployment: nemotronllm, role: llm, model: NVIDIA_Nemotron_3_5_Lightning_30B_A3B_FP8, model_version: <imported version>, shared: true}
    - {deployment: nemotronembed, role: embed, model: Nemotron_3_5_Embed_1B_BF16, model_version: <imported version>, shared: true}
    - {deployment: salesontologyagent5, role: agent, chat_app: salesontologyagent5_chat}
```

The jobs record the rest, and nothing else writes it: the ingest job's sources stage records each Trino catalog and each mounted feature group under `sources.catalogs` and `sources.mounts`, with `created: true` for what it made and `created: false` for what it found; compile records the semantic project as `semantic_project: {id, name, root, created}`; the documents job records its three feature groups under `documents.writes`.
`hops factory system delete <slug> --assets` deletes by these records: the semantic project by its id, the documents groups, and only the catalogs, mounts and time spine the system created.
An adopted semantic project is recorded with `created: false`, and the delete keeps it and the files under its root.
Of the system's directory, `Resources/$SLUG` and `Resources/ontology/$SLUG`, the delete keeps the root of every semantic project still registered with the directories that lead to it, and keeps whole one that lies inside such a root.
When the system's directory keeps such a root, its `system.yaml` stays until the registry entry is removed, so a delete that stops there can be run again.
A directory that holds the system's code directory or another registered system's code stays whole, and so does one that overlaps a pipeline input; whatever another system's `system.yaml` names is kept.
While the `system.yaml` of another registered system cannot be read, the delete keeps what that system could use, the repository, the code directory and the registry entry, and exits 1, so it can be run again once that `system.yaml` can be read.
A system of a clone of this factory (`hops factory clone ontology <name>`) is deleted the same way, since its `requirements.system_type` is still `ontology`.
The app records the `documents` pipeline too when it creates the documents job for files added in its **Data** view.

## Phase files

Run the phases in order, each from its file, read whole:

- [reqs](reqs.md)
- [reqs, continued: ontology.yaml](reqs-yaml.md)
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
| The app's own text in the UI language | translate, with `ui` | `llm` |
