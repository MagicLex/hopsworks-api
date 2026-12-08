# Building an ontology system: reqs

Part of [the build](README.md), which says how a phase starts and ends; the variables of [Before the first phase](README.md#before-the-first-phase) are set.

## reqs

1. **The sales example.** With `requirements.example: wwi`, run the example setup as a Data owner (a Data scientist cannot create tables):

   ```bash
   python $REF/examples/wwi/setup.py
   ```

   It creates the `sales_*` tables in the project's online database, fills them from a fixed seed, creates the MySQL data source `sales_mysql` with SHARED credentials, and prints the one `sources` entry to use, `{"data_source": "sales_mysql", "tables": ["sales_state_provinces", ...]}`.
   That entry is the system's only source: the six tables by name, since every table of the project's online database would also take the project's feature groups.
2. **The platform.** The semantic layer and Trino must be on, and the build is told whether Trino loads a new catalog at once:

   ```python
   import hopsworks

   project = hopsworks.login()
   try:
       project.get_semantic_layer_api().get_projects()
       print("semantic layer: on")
   except Exception as err:
       print("semantic layer:", err)                     # HTTP 404 SEMANTIC_LAYER_DISABLED: it is off
   print(project.get_trino_catalog_api().get_capabilities())  # an error: Trino is off
   ```

   With `dynamicCatalogs` false, Trino loads a catalog the build creates only at its next restart, `nextScheduledRestart`: say so now, since the `sources` phase then stops until that time.
3. **The data sources.** Each must exist, have SHARED credentials, be of a type Trino reads, and have a project catalog created from it, or you must be allowed to create one, which takes a Data owner (`hops project list` prints your role):

   ```python
   import hopsworks

   project = hopsworks.login()
   fs = project.get_feature_store()
   trino = project.get_trino_catalog_api()
   catalogs = trino.get_catalogs()
   for name in ["<each requirements.data_sources[].name>"]:
       sc = fs.get_data_source(name).storage_connector          # None: the project has no data source by that name
       if sc is None:
           print(name, "MISSING")
           continue
       template = trino.get_catalog_template(name, fs.id)
       made = [c["name"] for c in catalogs if c.get("createdFromDataSource") == name or c["name"] == f"{project.name.lower()}__{name.lower()}"]
       print(name, sc.type, getattr(sc, "database_type", None), getattr(sc, "credentials_mode", "SHARED"),
             "catalog type:", template.get("connectorType") if template.get("supported", True) else f"none ({template.get('reason')})",
             "catalog:", made or "none yet")
   ```

   Refuse, setting `reqs` `unmet` with the reason, a missing data source; one with PROVIDED credentials, whose catalog would be private to one member and which the semantic layer does not read; one with no catalog type; and one without a catalog when you are not a Data owner: a Data owner creates the catalog from the data source, or builds the system.
   The ingest job reads a source's declared keys through its catalog only when a Data owner runs it, so a Data scientist's system takes Platform Intelligence's suggestion or a column named like a key instead.
4. **The feature groups.** Each picked one must exist at its version (`fs.get_feature_group(name, version)`).
   With `all_feature_groups`, the ingest job takes every cached, stream and external feature group but those of agents and of ontology systems, less what `feature_group_exclude` matches.
5. **The documents.** Each `requirements.documents` entry needs a `path` that exists in the project, a directory or a file, and its `kinds`, `glossary`, `guide` or both: the app and every job refuse an `ontology.yaml` whose entry has none.
   Set `reqs` `unmet` naming each entry that fails.
   Then estimate, from each file's size, the passages a first documents run embeds, which with the embedding model on CPU is the job's cost by far, and how long that takes at the embedding rates the job itself uses:

   ```python
   import fnmatch
   import math
   import os
   import re
   import zipfile
   from collections import Counter
   from pathlib import Path

   import hopsworks

   ENTRIES = [  # each requirements.documents entry, include and exclude split on commas
       {"path": "<path>", "include": [], "exclude": []},
   ]
   MODE = "<requirements.embedding_mode>"
   FILES = Path("/Projects", os.environ["HOPSWORKS_PROJECT_BACKING_NAME"])  # the project's files, the sandbox's mount
   READ = {".pdf", ".docx", ".xlsx", ".md", ".markdown", ".txt"}
   # Bytes of Markdown or text a passage takes, as the app's splitter cuts long text, and bytes of PDF per
   # passage, the median over a large set of PDFs, whose pages hold images and fonts beside their text.
   TEXT_BYTES, PDF_BYTES = 720, 24_000
   # Passages embedded a second: the documents job's EMBED_RATES, which gives hopsable and any other mode it does not
   # name the deployment rate, and its CPU_RATE_PER_CORE of 0.75 on the job's one whole core
   # (auto_ontology/jobs/documents.py), whose run report gives the same estimate as embed_estimate; a deployment's rate is
   # that of one instance.
   RATES = {"cpu": 0.75 * 1, "deployment": 1.5, "local": 1.5, "hopsable": 1.5, "gateway": 100.0, "external": 100.0}


   def passages(found: Path) -> int:
       """At least one passage a heading or sheet, since a passage never crosses one."""
       suffix = found.suffix.lower()
       if suffix == ".pdf":
           return math.ceil(found.stat().st_size / PDF_BYTES)
       if suffix in {".docx", ".xlsx"}:
           try:
               with zipfile.ZipFile(found) as archive:
                   parts = [n for n in archive.namelist() if n in ("word/document.xml", "xl/sharedStrings.xml") or n.startswith("xl/worksheets/")]
                   xml = b"".join(archive.read(n) for n in parts)
           except zipfile.BadZipFile:
               return 1  # the job reports it as that document's error
           text = len(re.sub(rb"<[^>]+>", b"", xml))
           sections = xml.count(b'w:val="Heading') + sum(n.startswith("xl/worksheets/") for n in parts)
       else:
           data = found.read_bytes()
           text, sections = len(data), len(re.findall(rb"^#", data, re.M))
       return max(math.ceil(text / TEXT_BYTES), sections, 1)


   datasets = hopsworks.login().get_dataset_api()
   seen, files, total = set(), Counter(), 0
   for entry in ENTRIES:
       if not datasets.exists(entry["path"]):
           print(entry["path"], "MISSING")
           continue
       root = FILES / entry["path"]
       for found in [root] if root.is_file() else sorted(root.rglob("*")):
           below = found.name if found == root else found.relative_to(root).as_posix()
           suffix = found.suffix.lower()
           if found in seen or not found.is_file() or suffix not in READ:
               continue
           if entry["include"] and not any(fnmatch.fnmatchcase(below, p) for p in entry["include"]):
               continue
           if any(fnmatch.fnmatchcase(below, p) for p in entry["exclude"]):
               continue
           seen.add(found)
           files[suffix] += 1
           total += passages(found)
   print("files:", dict(files), "passages:", total)
   print(f"embedding mode {MODE}: {RATES[MODE]} passages a second, about {math.ceil(total / RATES[MODE] / 60)} minutes")
   ```

   For the five example files of 3 to 38 KB, which make 20 passages, it gives 18.
   Tell the user the estimate.
   Above an hour, about 5,000 passages on CPU, recommend before going on, except on Hopsable, whose image imposes `hopsable`, `embedding_mode: deployment`, the same model on a Python deployment, to which the job sends four requests at a time and which adds instances, up to four, or the gateway's embedding model, which takes no CPU of the project; neither was measured on passages.
   Choose now: the first documents run creates the passages feature group with the embedding model's dimension.
   Above about 30,000 passages, also tell the user that the passages live in the cluster's OpenSearch, whose memory bounds them ([Large document sets](documents.md#large-document-sets)).
6. **Resources, for a Data scientist.** When you are a Data scientist, `Resources` must be editable by members (`project.get_dataset_api().get("Resources")` answers its `permission`, `EDITABLE`): the semantic project's root is under it, and a confirmed drafted metric is saved there as the member who runs the app.
   Ask a Data owner to make it editable otherwise, and set `reqs` `unmet` until then.
7. **Models on the LLM gateway.** The LLM gateway is the project's OpenAI-compatible endpoint, where a cluster administrator registers external providers with their keys and grants their models to projects, so no key is in the project.
   The app and the jobs reach it with their own Hopsworks credentials and refuse to start when it does not serve a model set to `gateway`; check it here first:

   ```python
   import hopsworks

   project = hopsworks.login()
   serving = project.get_model_serving()
   state = serving._serving_api._get_llm_gateway()  # get_llm_gateway() leaves out externalModels
   granted = sorted(m["name"] for m in state.get("externalModels") or [])
   print("available:", state["available"], "enabled:", state["enabled"], "blocked by:", state.get("reservedDeployment"))
   print("granted:", granted)
   # Only the roles set to gateway, each model after its default; llm.vision_model only when an entry scans and requirements.vision_model is set.
   for role, model in {"llm": "<model>", "llm_fast": "<model>", "embedding": "<model>", "llm.vision_model": "<model>"}.items():
       served = model in granted or ("/" not in model and serving.get_deployment(model) is not None)
       print(role, model, "ok" if served else "NOT SERVED")
   ```

   - `available: False`: the cluster does not publish the LLM gateway; the user asks a cluster administrator to turn it on.
   - `enabled: False`: the LLM gateway is switched off for the project; a Data owner switches it on in the project's settings, under **LLM gateway**, or with `project.get_model_serving().set_llm_gateway(True)`.
   - `blocked by` a deployment name: that deployment has the gateway's name and stops it for the project; it is renamed or deleted.
   - `NOT SERVED`: the user asks a cluster administrator to register the provider under **Cluster settings > LLM Providers** (`/settings/llm-providers`) and grant the model to the project; the name must be exactly one of `granted`: a provider registered as `hopsable-anthropic` makes `hopsable-anthropic/claude-sonnet-5-5`, and the build writes that name.
     The defaults' `hopsable-anthropic` is Hopsable's provider name (`LLM_PROVIDER_NAME` in Hopsable's configuration), which Hopsable passes to no build, and nothing sets `HOPS_ONTOLOGY_LLM_MODEL` or `HOPS_ONTOLOGY_LLM_FAST_MODEL`: when a default is `NOT SERVED` and `granted` holds the same model under another provider, write that granted name.

   Any of these sets `reqs` `unmet`, naming what to ask for; the `external` and `local` modes are the alternatives, except on Hopsable, whose LLM roles run on the gateway only.
   The gateway routes a request by its model name alone, so a granted embedding model answers `/embeddings`.
   An administrator registers it with the chat capability, since every registered model declares chat, messages or responses: the check takes a model by its name and never by its capabilities.
8. **External models.** Hopsable does not offer `external`: it meters model calls at the gateway, and an endpoint of the user's own is outside it; there, set `reqs` `unmet` for an answer of `external`, naming the gateway as the mode to choose.
   Elsewhere, each model set to `external` needs its account variables; check them by name only, never by value:
   `python -c "import hopsworks; hopsworks.login(); print(sorted(v.name for v in hopsworks.get_env_vars_api().get_env_vars(include_value=False)))"`.

   | Answer | Account variables it needs |
   | --- | --- |
   | `llm_mode: external` | `LLM_URL`, `LLM_MODEL`, `LLM_API_KEY` |
   | `llm_fast_mode: external` | with `llm_mode: external`: `LLM_FAST_URL` or `LLM_URL`; `LLM_FAST_MODEL` or `LLM_MODEL`; `LLM_FAST_API_KEY` when `LLM_FAST_URL` is set, else `LLM_API_KEY`; with `llm_mode` `gateway` or `local`: `LLM_FAST_URL`, `LLM_FAST_MODEL` and `LLM_FAST_API_KEY` |
   | `embedding_mode: external` | `EMBEDDING_URL`, `EMBEDDING_MODEL`, and `EMBEDDING_API_KEY` when the endpoint needs a key |

   The runtime builds no LLM client without a key, so an LLM endpoint that takes none still needs its key variable, set to any value.
   `LLM_API_KEY` is sent only to `LLM_URL`: `LLM_FAST_URL` is for a fast model on another endpoint, and needs `LLM_FAST_API_KEY` with it.
   With OpenAI's models: `LLM_URL` and `EMBEDDING_URL` are `https://api.openai.com/v1`, `LLM_MODEL` is `gpt-5.4`, `LLM_FAST_MODEL` is `gpt-5.4-mini`, `EMBEDDING_MODEL` is `text-embedding-3-small`, and `LLM_API_KEY` and `EMBEDDING_API_KEY` are the OpenAI key.
   Without `LLM_FAST_MODEL` the fast role runs on `LLM_MODEL`.
   The runtime asks a gateway or external embedding model for `requirements.embedding_dim` dimensions through the `dimensions` field of the embeddings request, so the model must take that field (OpenAI's text-embedding-3 models do) or return that size anyway.
   With `embedding_mode: local` the dimension is 2048 whatever the answer, since the local deployment returns 2048 dimensions and the runtime does not truncate them: when the answer was `"1024"`, say so in the phase's report.
   With `embedding_mode` `cpu` or `deployment` it is the size the model answers, whatever the answer: 768 for `intfloat/multilingual-e5-base` and 384 for `intfloat/multilingual-e5-small`, and the models phase measures it for any model; say so in the phase's report too.
   A missing variable sets `reqs` `unmet`, naming the variables.
   So does `embedding_deployment_model: registry` without an `embedding_registry_model`, naming the field.
9. **ontology.yaml.** Write `ontology.yaml` in this directory from `$REF/ontology.yaml.template`, the only file written from the answers:
   - `name` and `app` are the slug;
   - `embedding.mode` and `llm.mode` are `requirements.embedding_mode` and `requirements.llm_mode`; `embedding.mode` is `hopsable` whatever the answer when `IMAGE_APP` names `embedding` `hopsable`;
   - in cpu mode, the default, `embedding.model` is the registry name of `requirements.embedding_deployment_model`'s row in [The embedding model on CPU](models-cpu.md#the-embedding-model-on-cpu), `multilingual_e5_base` or `multilingual_e5_small`, and for `registry` `requirements.embedding_registry_model`; `embedding.query_prefix` and `embedding.passage_prefix` are the row's, e5's, and for `registry` `requirements.embedding_query_prefix` and `requirements.embedding_passage_prefix`, null when absent; `embedding.model_version` is the version the models phase writes; the app and the jobs load the model themselves and read no account variable;
   - in the other modes leave out `embedding.model_version`, `embedding.query_prefix` and `embedding.passage_prefix`; in gateway mode `embedding.model` and `llm.model` are `requirements.embedding_gateway_model` and `requirements.llm_gateway_model` (its default when left out, as the table above says), and the runtime reads no account variable; in external mode they are null, and the runtime reads `EMBEDDING_MODEL` and `LLM_MODEL`; in local mode `llm.model` is null and `embedding.model` is `nvidia/Nemotron-3.5-Embed-1B-BF16` with `embedding.deployment` `nemotronembed`;
   - in hopsable mode `embedding` is `{mode: hopsable, dimension: 384}` alone: the platform model's project and name come from the image's `HOPSABLE_EMBEDDING_PROJECT` and `HOPSABLE_EMBEDDING_MODEL`;
   - in deployment mode `embedding.model` is `requirements.embedding_deployment_model` and `embedding.deployment` its deployment in [The embedding model on CPU](models-cpu.md#the-embedding-model-on-cpu), `e5baseembed` or `e5smallembed`, and for `registry` `embedding.model` is `requirements.embedding_registry_model` and `embedding.deployment` the deployment named after it there; the runtime calls that deployment and reads no account variable;
   - `llm_fast` stays commented out when `requirements.llm_fast_mode` is `requirements.llm_mode` and, in gateway mode, `requirements.llm_fast_gateway_model` is `requirements.llm_gateway_model`: the cheap role then takes `llm`'s mode and model, and in external mode still reads each `LLM_FAST_*` variable before its `LLM_*` one; otherwise uncomment it, with `mode` the answer, `deployment: nemotronllm`, and `model` the fast model on the gateway in gateway mode (`requirements.llm_fast_gateway_model`, or its default), else null; compare the gateway models after their defaults are applied, so both roles on the gateway with no model answered write `llm_fast`;
   - `embedding.dimension` is `requirements.embedding_dim` as a number, 2048 in local mode, and in cpu and deployment mode 768 for e5-base, 384 for e5-small and the answer for a registry model until the models phase writes the size the model answers; `embedding.request` stays `v1-prefix`;
   - `sources` has one `data_source` entry per data source: `tables: all` when its `tables` answer is empty, with `exclude` split on commas, else `tables` split on commas and no `exclude`; `database` only when answered;
   - then, when any feature group is picked, one `feature_groups` entry listing them as `{name, version}`, or with `all_feature_groups` the entry `{feature_groups: all, exclude: [...]}`; no entry otherwise;
   - `semantic_project.name` is `requirements.semantic_project`, or `<slug_>` when it is empty, and `semantic_project.mode` is `requirements.semantic_mode`;
   - `llm.vision_model` is `requirements.vision_model`, null when it is empty, and the job then scans with `llm`'s model;
   - `documents` has one entry per `requirements.documents` item, in its order: `path` without a leading or trailing `/`, `kinds` and `scan` as answered, `include` and `exclude` split on commas and `language` only when answered, and `role_addresses` only when the item has it; no `documents` key without an item;
   - `pii_detection` and `describe_tables` are their answers;
   - `entity_resolution_pii` is false: entity resolution leaves columns tagged as personal data alone unless an administrator sets it true later.
   Before a build with `describe_tables`, tell the user once that 50 rows of each table it mounts go to the cluster's Platform Intelligence model.
   `tables: all` over the project's own online database leaves out the tables of apps, of agents and of the platform, reads each feature group through its offline table instead of its online one, and, unless a `feature_groups` entry is written, stands for every feature group of the project too.

Record `reqs: {status: met, data_sources: [{name, type, credentials: SHARED, catalog: <name, or "created by the sources phase">}], feature_groups: <the picked ones, or all>, documents: {entries: <n>, files: <n>, passages_estimate: <n>, embed_minutes: <n>}, semantic_project: {name, mode}}`, `documents` only with documents.
