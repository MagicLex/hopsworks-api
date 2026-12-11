# Building an ontology system: reqs, continued

The end of [the reqs phase](reqs.md#reqs): steps 1 to 9 are done, and the variables of [Before the first phase](README.md#before-the-first-phase) are set.

10. **ontology.yaml.** Write `ontology.yaml` in this directory from `$REF/ontology.yaml.template`, the only file written from the answers:
    - `name` and `app` are the slug;
    - `embedding.mode` and `llm.mode` are `requirements.embedding_mode` and `requirements.llm_mode`; `embedding.mode` is `hopsable` whatever the answer when `IMAGE_APP` names `embedding` `hopsable`;
    - in cpu mode, the default, `embedding.model` is the registry name of `requirements.embedding_deployment_model`'s row in [The embedding model on CPU](models-cpu.md#the-embedding-model-on-cpu), `multilingual_e5_base` or `multilingual_e5_small`, and for `registry` `requirements.embedding_registry_model`; `embedding.query_prefix` and `embedding.passage_prefix` are the row's, e5's, and for `registry` `requirements.embedding_query_prefix` and `requirements.embedding_passage_prefix`, null when absent; `embedding.model_version` is the version the models phase writes; the app and the jobs load the model themselves and read no account variable;
    - in the other modes leave out `embedding.model_version`, `embedding.query_prefix` and `embedding.passage_prefix`; in gateway mode `embedding.model` is `requirements.embedding_gateway_model` and `llm.model` the name of `requirements.llm_gateway_model`, and the runtime reads no account variable; in local mode `llm.model` is null and `embedding.model` is `nvidia/Nemotron-3.5-Embed-1B-BF16` with `embedding.deployment` `nemotronembed`;
    - in hopsable mode `embedding` is `{mode: hopsable, dimension: 384}` alone: the platform model's project and name come from the image's `HOPSABLE_EMBEDDING_PROJECT` and `HOPSABLE_EMBEDDING_MODEL`;
    - in deployment mode `embedding.model` is `requirements.embedding_deployment_model` and `embedding.deployment` its deployment in [The embedding model on CPU](models-cpu.md#the-embedding-model-on-cpu), `e5baseembed` or `e5smallembed`, and for `registry` `embedding.model` is `requirements.embedding_registry_model` and `embedding.deployment` the deployment named after it there; the runtime calls that deployment and reads no account variable;
    - `llm_fast` stays commented out when `requirements.llm_fast_mode` is `requirements.llm_mode` and, in gateway mode, `requirements.llm_fast_gateway_model` names the same model as `requirements.llm_gateway_model`: the cheap role then takes `llm`'s mode and model; otherwise uncomment it, with `mode` the answer, `deployment: nemotronllm`, and `model` the fast model on the gateway in gateway mode (`requirements.llm_fast_gateway_model`, or its default), else null; compare the gateway models after their defaults are applied, so both roles on the gateway with no model answered write `llm_fast`;
    - `embedding.dimension` is `requirements.embedding_dim` as a number, 2048 in local mode, and in cpu and deployment mode 768 for e5-base, 384 for e5-small and the answer for a registry model until the models phase writes the size the model answers; `embedding.request` stays `v1-prefix`;
    - `sources` has one `data_source` entry per data source: `tables: all` when its `tables` answer is empty, with `exclude` split on commas, else `tables` split on commas and no `exclude`; `database` only when answered;
    - then, when any feature group is picked, one `feature_groups` entry listing them as `{name, version}`, or with `all_feature_groups` the entry `{feature_groups: all, exclude: [...]}`; no entry otherwise;
    - `semantic_project` for a new project has `name`, the answer's `name` or the older answer's text, or `<slug_>` when neither is given, and `mode`, `requirements.semantic_mode`; for an adopted one, `{create: false, name, id}`, it has `name`, `root`, the project's `root_path` as the semantic layer gives it, and `adopted: true`, and no `mode`, which the project keeps; never `create` or `id`: compile finds the project by its name and root and records its id in `system.yaml`;
    - `llm.vision_model` is `requirements.vision_model`, null when it is empty, and the job then scans with `llm`'s model;
    - `documents` has one entry per `requirements.documents` item, in its order, and no `documents` key without an item:
      - `path` without a leading or trailing `/`;
      - `kinds` from `kind`: `glossary` as `[glossary]`, `guide` as `[guide]`, `both` as `[glossary, guide]` and `other` as `[other]`, alone; an item without a kind as `[auto]`, alone, which the app classifies from the entry's text on the first documents run ([documents](documents.md#documents)); an older item's `kinds` as answered;
      - `recursive: false` only for a directory item that says so;
      - `include` and `exclude` as lists, an older item's split on commas, each only when not empty;
      - `scan: true` when `requirements.documents_scan` is true, or an older item's own `scan` is;
      - `language`, `requirements.documents_language` or an older item's own, only when answered;
      - `role_addresses` only when the item has it;
      - never `dir` or `kind`: the app and every job refuse an entry with a key they do not know;
      - never `removed`, which only the app's **Remove** writes, or `added_by`, which only the app writes ([documents](documents.md#documents)); when you write `ontology.yaml` again for a system that has one, keep each entry's `exclude`, `removed` and `added_by` as they are;
    - `pii_detection` and `describe_tables` are their answers;
    - `ui: {language: <code>}` is `requirements.ui_language` when it is `fr`, `es`, `de` or `it`, with `jobs.translate: <slug>-translate`; leave both out for `en` or no answer, since the app shows English without them;
    - `jobs.documents` is `<slug>-documents` when `documents` has an entry, and left out without one: the app finds the documents job by this name, to show and start its runs ([documents](#documents));
    - `entity_resolution_pii` is false: entity resolution leaves columns tagged as personal data alone unless an administrator sets it true later.
    Before a build with `describe_tables` (the form's default), tell the user once that the build samples up to 50 rows of each table it mounts, before personal data is detected, for the project's default LLM, which Platform Intelligence calls, to write the feature descriptions.
    `tables: all` over the project's own online database leaves out the tables of apps, of agents and of the platform, reads each feature group through its offline table instead of its online one, and, unless a `feature_groups` entry is written, stands for every feature group of the project too.

Record `reqs: {status: met, data_sources: [{name, type, credentials: SHARED, catalog: <name, or "created by the sources phase">}], feature_groups: <the picked ones, or all>, documents: {items: <n>, files: <n>, passages_estimate: <n>, embed_minutes: <n>}, semantic_project: {name, new: <true or false>, mode}, ui_language: <code>}`, `documents` only with documents, an adopted project's own `mode`, and `ui_language` `en` for no answer.

