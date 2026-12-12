---
name: hops-ontology
description: Use when building an ontology system with the `ontology` factory or using one, an auto-generated business glossary and chat over the project's feature groups and SQL data sources, answered through the Hopsworks semantic layer (Auto-Ontology on Hopsworks). Auto-invoke on "ontology", "text-to-SQL", "ask my database", "business glossary", "hops ontology", "drafted metric", "/hops-factory-ontology". Input data sources with SHARED credentials or feature groups, glossaries and guides in project directories, and a question; output a Python app, jobs, a relate graph store and a vectors store, a semantic project, an embedding model from the Model Registry that the app and the jobs load on CPU by default, vLLM deployments only for models set to local, a CPU embedding deployment only for embeddings set to deployment, and answers with their semantic query and SQL, or with citations of the documents.
---

# Ontology systems

An ontology system reads the project's feature groups, among them the tables of its SQL data sources mounted as external feature groups, compiles them with an LLM into business terms, generates a semantic project of metrics and dimensions over them, and answers questions about the data through the Hopsworks semantic layer.
Each system of the `ontology` factory is one ontology, named by its slug:

| Part | Name |
| --- | --- |
| Python environment | `python-feature-pipeline` when its image ships the ontology app at the pinned commit; otherwise `ontology-<commit>`, a clone of it with the app installed from that commit, shared by the project's ontology systems |
| Python app (API, UI, chat) | `<slug>`, a custom app in that environment |
| App tables (settings, conversations, drafted metrics, the graph's history) | `<app table_prefix><table>` in the project's online database |
| Jobs | `<slug>-ingest`, `<slug>-compile` (both scheduled), `<slug>-embed`, `<slug>-reset`, `<slug>-resolve`, and with documents `<slug>-documents` (scheduled) |
| Sources | external feature groups mounted from a data source's tables, reached through the project's Trino catalog of the data source, and cached, stream or external feature groups picked directly; `system.yaml` records each catalog and mount with whether the system created it |
| Semantic project | named in `ontology.yaml` (`<slug_>` by default), root `Resources/ontology/<slug>/semantic`, `FOLLOW` or `PINNED`, recorded in `system.yaml` by its id |
| Time spine | `time_spine_day` v1, created by the build when the project has none |
| Documents (online feature groups), only with documents | `<slug_>_passages` v1: the documents' passages and their embeddings, in an embedding index; `<slug_>_documents` v1: one row per file; `<slug_>_document_pages` v1: the PDF pages without text, skipped or scanned; `system.yaml` records them under `documents.writes` |
| Entity aliases (online feature groups) | `<slug_>_<term>_<key>_entity_alias` v1: every spelling of a term's entities in the sources, and the entity it names; `<slug_>_<term>_<key>_entity_vectors` v1: their embeddings, personal data left out. `<slug_>` is the slug with underscores, and `<key>` is 8 hex digits of the term's id, so a renamed term keeps its groups |
| Ontology graph (relate) | the store: `checkpoint-<id>` directories in `relate/graph/` of the system's directory, which whoever can read that directory reads: only the owner when it is in their home folder; the project's copy, which every member reads: `checkpoint-<generation>-v<version>-<id>` directories in `Resources/ontology/<slug>/graph/` of the project |
| Ontology vectors (relate) | the vectors store: `checkpoint-<id>` directories in `relate/vectors/` of the system's directory, derived from the graph, which whoever can read that directory reads: only the owner when it is in their home folder; its text holds sample values, so it is never copied to the project's copy |
| Models and vLLM deployments, only for models set to local, shared by the project's ontology systems | `Nemotron_3_5_Embed_1B_BF16` as `nemotronembed`, `NVIDIA_Nemotron_3_5_Lightning_30B_A3B_FP8` as `nemotronllm` |
| Embedding model on CPU in the app and the jobs, the default, shared by the project's ontology systems | `multilingual_e5_base` (or `multilingual_e5_small`, or a model the user saved into the Model Registry) in the Model Registry, which the app and each job load themselves; no deployment |
| Model and CPU deployment, only for embeddings set to deployment, shared by the project's ontology systems | `multilingual_e5_base` as `e5baseembed` (or `multilingual_e5_small` as `e5smallembed`, or a model the user saved into the Model Registry as `mr<name>embed`), a Python deployment in the environment `ontology-embedding`, a clone of `python-agent-pipeline` |

The system uses two LLM roles, each on the project's LLM gateway (`gateway`, the default), on an OpenAI-compatible endpoint of your own (`external`), or local, and an embedding model, which by default the app and the jobs load on CPU in their own processes (`cpu`) from the project's Model Registry, and which can also be on the gateway, external, local, or a CPU deployment of the project (`deployment`).
On Hopsable, whose `python-feature-pipeline` image sets `HOPS_ONTOLOGY_EMBEDDING=hopsable`, the embedding model is Hopsable's platform model (`hopsable`, 384 dimensions, no CPU or deployment in the project) whatever the answers say, and `external` is not offered: Hopsable meters model calls at the gateway.
`llm` is the strong role, for SQL generation and compilation, and `llm_fast` the cheap one, for descriptions, personal data detection, foreign key suggestions, follow-up questions and charts; [references/auto_ontology/README.md](references/auto_ontology/README.md) lists which step uses which.
A model on the LLM gateway is named `<provider>/<model>`: `llm` defaults to `$HOPS_ONTOLOGY_LLM_MODEL`, else `hopsable-anthropic/claude-sonnet-5-5`, and `llm_fast` to `$HOPS_ONTOLOGY_LLM_FAST_MODEL`, else `hopsable-anthropic/claude-haiku-5-5`, when the answers name none; an embedding model on the gateway is one a cluster administrator registered the provider under **Cluster settings > LLM Providers** and granted the model to the project, or is a vLLM deployment of the project.
The app and the jobs call the gateway with their own Hopsworks credentials, so the provider's key stays with the cluster, and they refuse to start when the gateway is off for the project or does not serve the model.
An external model is an OpenAI-compatible endpoint from the account variables: `LLM_URL`, `LLM_MODEL` and `LLM_API_KEY` for `llm`; `LLM_FAST_URL`, `LLM_FAST_MODEL` and `LLM_FAST_API_KEY` for `llm_fast`, each falling back to the `LLM_*` one when unset and `llm` is external too; `EMBEDDING_URL`, `EMBEDDING_MODEL` and `EMBEDDING_API_KEY` for the embedding model.
`LLM_API_KEY` is sent only to `LLM_URL`, so a fast model on an endpoint of its own needs `LLM_FAST_API_KEY`.
With OpenAI, `LLM_URL` and `EMBEDDING_URL` are `https://api.openai.com/v1`, `LLM_MODEL` is `gpt-5.4`, `LLM_FAST_MODEL` is `gpt-5.4-mini`, `EMBEDDING_MODEL` is `text-embedding-3-small` at 1,024 dimensions, `LLM_API_KEY` and `EMBEDDING_API_KEY` are the OpenAI key, and `LLM_FAST_URL` and `LLM_FAST_API_KEY` stay unset.
A local model is a vLLM deployment in the project, for sites that keep their data in the cluster: one GPU, time-sliced, serves the LLM for both roles and the embedding model.
The embedding model on CPU is `intfloat/multilingual-e5-base` (768 dimensions, English and Swedish, the default), `intfloat/multilingual-e5-small` (384, for English-only sites or little CPU), or any sentence-transformers model already in the project's Model Registry, with its query and passage prefixes.
In `cpu` mode the app holds one copy of it and each running job another, in an environment whose image carries CPU torch: `python-feature-pipeline` from a Hopsworks release that ships the ontology app.
In `deployment` mode one Python deployment of 2 cores and 3 GB serves it to every system of the project, with one instance always up and up to four during a first build: the choice for a large catalog or several systems in one project.
[references/auto_ontology/README.md](references/auto_ontology/models-cpu.md#the-embedding-model-on-cpu) says when each mode is the right one.
Every model the project runs itself, the embedding model on CPU among them, comes from the project's Model Registry when a version of it is there, and is imported from Hugging Face only when it is not.
A cluster that cannot reach Hugging Face, such as an air-gapped one, needs each such model saved into the Model Registry by hand before the app can run, or another model chosen in the factory; [references/auto_ontology/README.md](references/auto_ontology/models-cpu.md#a-model-the-cluster-cannot-download) says how.
In an air-gapped install the LLM gateway serves models hosted in Hopsworks, an embedding model among them.

## Contract
- **Input:** SQL data sources with SHARED credentials of a type Trino reads (MySQL, PostgreSQL), feature groups of the project, or both; the semantic layer and Trino switched on; for models on the LLM gateway, the gateway switched on for the project and the models granted to it; the account variables of each external model; for the embedding model on CPU, the default, an image of `python-feature-pipeline` that carries CPU torch; for local models, a GPU node with time-slicing; for models the project runs itself on a cluster that cannot reach Hugging Face, the models in the project's Model Registry.
- **Output:** a running app that answers questions through the system's semantic project, with the semantic query and the SQL it planned, and drafts a metric for a question no metric answers.
- **Pre-condition:** a Data owner builds it (the example creates tables, a new catalog needs a Data owner, and delete needs a Data owner); `hopsable_proxy_enabled` on the cluster for the CLI and MCP tools.

## Build one

```bash
hops factory run ontology                          # asks the form's questions here
hops factory run ontology --preset wwi-example     # the sales example: its own tables and data source
```

Then `/hops-factory-ontology <slug>` in the system's directory builds it, phase by phase (reqs, env, models, app, sources, documents, compile, verify), from [references/auto_ontology/README.md](references/auto_ontology/README.md).
The build copies the app and job launchers in [references/auto_ontology/](references/auto_ontology/) verbatim and writes only `ontology.yaml` (schema version 2, [the template](references/auto_ontology/ontology.yaml.template)) from the answers: the code is the `auto_ontology` package the environment ships.

```yaml
sources:
  - data_source: sales_mysql                 # its tables, mounted as external feature groups
    tables: [sales_orders, sales_order_lines]  # or all, with exclude: [tmp_*]
  - feature_groups:                          # or all, with exclude
      - {name: web_events, version: 2}
semantic_project: {name: sales_ontology, mode: FOLLOW}   # or PINNED
```

`tables: all` over the project's own online database leaves out the tables of apps, agents and the platform, reads each feature group through its offline table instead of its online one, and stands for every feature group of the project unless a `feature_groups` entry is given.

Documents are entries of project directories or files, each with what it is: a `glossary` (terms, definitions, synonyms, acronyms, a data dictionary's descriptions of tables and columns), a `guide` (a how-to or handbook: processes, their steps, roles and systems, business rules), or both.
The `<slug>-documents` job reads PDF (the text layer), DOCX, XLSX, Markdown and text into passages of at most 1,000 characters, replaces personal identifiers in them, and embeds them into `<slug_>_passages`; later runs read only changed files.
It then extracts what each document states into the graph, each statement with its citation, `extracted` until a member certifies or rejects it, and starts compile when that changed a term or a description.
A term is the organisation's own vocabulary: the job makes no term of a code value or a code list's label (kept as a code of the term the list names), a table or column name, an abbreviation by itself (an acronym, and a synonym of the term it expands to), a word defined only by its translation, or an everyday word such as project, whose definition goes to the term it names, which stays under **Terms from data**.
What a document states is kept in the document's language; the descriptions compile generates are written in the system's language, `language` at the top level of `ontology.yaml` (such as `sv`), else the language most of the documents' passages are in.
A PDF page without text is skipped unless the entry has `scan: true` or a member asks for a scan, and then read once by `llm.vision_model`, one model call a page.
Files in SharePoint, Google Drive or an object store are read from the project directory their sync or files ingestion copies them into.
The build estimates from the files' sizes how long the first run embeds, at the job's own rates, which on CPU make a large document set want the CPU deployment or the gateway's embedding model; the passages of every system share the cluster's OpenSearch, whose memory bounds a large set ([the README](references/auto_ontology/documents.md#documents): the estimate, the run report, large document sets).

```yaml
language: sv                                 # optional: the system's language; from the documents when absent
documents:
  - path: Resources/handbooks                # a directory, with its subdirectories, or one file
    kinds: [glossary, guide]                 # required
    scan: false                              # read PDF pages without text with llm.vision_model
    include: ["*.pdf", "*.docx"]             # optional, as are exclude and language
    role_addresses: [planering]              # optional: words of role e-mail addresses to keep
llm: {mode: gateway, model: hopsable-anthropic/claude-sonnet-5-5, vision_model: null}   # null scans with the LLM itself
```

A system built before schema version 2, whose sources were the ontology's own connections, is not upgraded: its app refuses to start.
Delete it with `hops factory system delete <slug> --assets` and build it again.
A system built on relate 1.4.0 is upgraded in place when its app and jobs move to an app on relate 1.5.0: the app as it starts, or a job as it checks the store out, publishes the graph's head and the vectors again as generations relate 1.5.0 opens read-only, and the project's copy is built from them.
Move it while none of its jobs runs: the app waits 30 s for a job's lease and then does not start.

## Use one

```bash
hops ontology status <slug>                                    # can it answer, and what blocks it; exits 1 when not
hops ontology ask <slug> "Which state has the most customers, and how many?"  # the answer, its semantic query, its SQL and up to 100 rows
hops ontology ask <slug> "And in Texas?" --conversation-id <uuid>  # a follow-up in a saved conversation
hops ontology draft info <slug> <draft id>                     # a metric chat drafted for you, and where its confirmation stands
hops ontology draft confirm <slug> <draft id> --hash <hash>    # add it to the semantic project and answer the question with it
hops ontology checkpoint <slug>                                # the accepted checkpoint of the ontology graph, and where to read it
hops ontology history <slug>                                   # the earlier generations a Data owner can restore
hops ontology documents list <slug>                            # each document: kinds, pages with text, scanned, skipped, passages, statements
hops ontology documents items <slug> --kind Term --state extracted   # what the documents state, with the quote it is cited by
hops ontology documents certify <slug> <kind> <id>             # or reject: a member's decision on a statement
hops ontology documents scan <slug> <document>                 # read its PDF pages without text on the next documents run
hops ontology documents kinds <slug> <document> glossary guide # what a document is read as; --reset gives back its entry's
hops semantic metrics <semantic project>                       # every metric the system's semantic project serves
hops app url <slug>                                            # the app: catalog, terms, graph, chat
```

The app is also the App view of the system on its Factory page, at `/hopsworks-api/pythonapp/<project>/<slug>/`.

Chat answers through the semantic layer, as the member who runs the app: it picks metrics, group-bys, filters and a time range from what the served build offers, or a listing of rows with no metric, and the semantic layer plans the SQL, which Trino runs.
`hops ontology ask` prints the answer, the semantic query (its kind, the project and build, the metrics and the rest of the request), the planned SQL and the rows.
With documents, chat also answers from what they state: a question about them alone (kind `document`), or a query's result with what the documents say beside it, in one reply; each statement a document makes is numbered, and `ask` prints the citations under the answer, each with its document, place, quote and the link that opens the file, and `--json` carries them as `passages`.
A citation says where a statement came from, not that it is right.
A question no metric answers comes back with a drafted metric, `pending_confirmation`, in words and as YAML: only the member who asked sees it and confirms it, naming its hash.
Confirmation saves it as `models/drafted/<metric>.yml` and compiles; it is then `completed` with the answer, `pending_promotion` in a `PINNED` project until a Data owner promotes the build, or `failed` with the semantic layer's message.
A draft that computes a metric the project serves is refused with the reason.
Chat, its earlier turns and the dashboard treat a column tagged as personal data like any other: they group, filter and show by what the served build offers over it.

The MCP server (`hopsworks-mcp`) has the same reads as tools, each taking the slug as `system`: `check_readiness`, `search_terms`, `get_term`, `get_term_columns`, `get_term_metrics` (a term's metrics and dimensions), `list_system_metrics` (every metric of the system's semantic project), `describe_table`, `check_answerable` (a cheap pre-flight), `ask_question` (slow: tens of seconds, steps reported as progress; its `passages` are the answer's citations), `list_documents` and `list_document_items` (what the documents state).
Prefer a term's metrics to inventing arithmetic, and check readiness when an answer comes back empty.

The CLI and the tools reach the app through the Hopsworks app proxy with a proxy token minted for the caller, so the app sees the caller's name and applies the caller's project role.

Query the ontology graph with Cypher: [references/graph.md](references/graph.md#query-the-ontology-graph).
Restore an earlier generation, when it does not answer, and delete: [references/operate.md](references/operate.md).

## The semantic project

Compile generates the system's semantic project from the ontology, in the dbt format, under `Resources/ontology/<slug>/semantic`:

| File | Written by |
| --- | --- |
| `dbt_project.yml`, `models/time_spine.yml` | compile, once |
| `models/generated.yml` | compile, replaced whole at every run: a semantic model per feature group, entities from keys and joins, dimensions from columns, the metrics the LLM proposes, the suggested questions as saved queries |
| `models/drafted/<metric>.yml` | the app, when a member confirms a drafted metric |
| any other file under `models/` | members, in Hopsworks; compile never touches it |

Compile defines over a column tagged as personal data what it defines over any other column.
A member adds or changes a definition in a file of their own under `models/`; it is compiled with the rest, and the graph mirrors the served build, so the app lists it with origin `authored` next to the `generated` and `drafted` ones.
The graph's `Metric` nodes, with `READS` to the tables and columns they read, and each column's `dimension` mirror the served build.

## Roles

| Project role | In the app |
| --- | --- |
| Data owner | everything: compilation and PII settings, reset, restore, tags and rules, prompts, analytics, chat, drafted metrics, documents: certify, reject, scan, kinds, with quotes |
| Data scientist | read, catalog edits, saved analyses, chat, drafted metrics, documents: certify, reject, scan, kinds, with quotes |
| Observer, Feature store restricted | the catalog and tags, read-only, without sample values, and what the documents state without quotes; no chat, since chat answers with the login of the member who runs the app |
| Not a member | refused |

Only Data owners and Data scientists can mint the proxy token, so only they can use `hops ontology` and the MCP tools; `hops ontology checkpoint` alone also answers an Observer, from the project's copy.

## Next steps
- [hops-factory](../../platform/hops-factory/SKILL.md): the factory definitions and `hops factory system`.
- [hops-data-sources](../hops-data-sources/SKILL.md): creating the SQL data sources an ontology reads.
- [hops-semantic](../hops-semantic/SKILL.md): the semantic layer the system's semantic project lives in.
- [hops-app](../../dashboards/hops-app/SKILL.md): the custom app the system runs.
