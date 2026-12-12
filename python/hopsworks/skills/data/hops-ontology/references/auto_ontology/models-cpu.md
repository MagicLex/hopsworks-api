# Building an ontology system: models on CPU and models the cluster cannot download

Part of [the build](README.md), which says how a phase starts and ends; the variables of [Before the first phase](README.md#before-the-first-phase) are set.

### The embedding model on CPU

With `embedding_mode` `cpu` or `deployment` the embedding model is a sentence-transformers model on CPU, for sites that keep their data in the cluster and have no GPU: a multilingual E5 model, or one already in the project's Model Registry.
Each text gets its input type's prefix before it is embedded, and the vectors are L2-normalised.

| `requirements.embedding_deployment_model` | Revision | Registry name | Prefixes | Dimension | Deployment, in deployment mode |
| --- | --- | --- | --- | --- | --- |
| `intfloat/multilingual-e5-base` (the default; English and Swedish) | `d128750597153bb5987e10b1c3493a34e5a4502a` | `multilingual_e5_base` | `query: `, `passage: ` | 768 | `e5baseembed` |
| `intfloat/multilingual-e5-small` (English-only sites, or little CPU) | `614241f622f53c4eeff9890bdc4f31cfecc418b3` | `multilingual_e5_small` | `query: `, `passage: ` | 384 | `e5smallembed` |
| `registry`, a sentence-transformers model a user saved into the Model Registry | none | `requirements.embedding_registry_model`, at `requirements.embedding_registry_version` or the newest version | `requirements.embedding_query_prefix`, `requirements.embedding_passage_prefix`, none when absent | the size it answers | `deployment_name(<registry name>)` of [model_source.py](model_source.py): `mr`, the name's letters and digits in lowercase (at most 24), and `embed`, such as `mrallminilml6v2embed` for `all_MiniLM_L6_v2` |

A registry model's files are a sentence-transformers model directory, with its `modules.json`, saved as [A model the cluster cannot download](#a-model-the-cluster-cannot-download) shows; it is never imported from Hugging Face, and its speed was not measured.

| `embedding_mode` | The right one for |
| --- | --- |
| `cpu`, the default | Most systems, and an air-gapped cluster: no deployment and no endpoint outside the project. The app loads one copy of the model as it starts and its chat workers embed through it; each job loads its own copy as it starts and frees it when its step ends. |
| `deployment` | A large catalog, since the deployment adds instances, up to four, during a first build, where a job embeds on its own one core; or several systems in one project, which then share one copy of the model instead of one in each app. |
| `gateway` | An embedding model a cluster administrator registered on the LLM gateway, such as OpenAI's, or one hosted in Hopsworks in an air-gapped install: no CPU or memory for it in the project. |
| `external` | An OpenAI-compatible embeddings endpoint of your own outside Hopsworks; not offered on Hopsable, which meters model calls at the gateway. |
| `hopsable` | A Hopsable cluster, whose image imposes it: Hopsable's platform embedding model, 384 dimensions, through its embedder deployment; no CPU, memory or deployment in the project. |
| `local` | A GPU node with time-slicing, which also serves the LLM. |

On 2 cores e5-base embeds about 5 texts per second and e5-small about 25: a first build of 36,000 objects takes 1.9 to 2.6 hours with e5-base on one job or one instance, less as a deployment adds instances, and 24 to 44 minutes with e5-small; one question takes about 35 ms with e5-base.
A system's job has 1.2 cores and embeds on one of them, which the build's estimate counts at half the 2-core rate.
A chat question asked during a build goes before the build's next pass, so each of its embedding calls waits at most for the pass in progress, which is sized to take under a second with e5-base on 2 cores.
The CPU deployment's process holds e5-base in about 1.3 GB under load; in `cpu` mode the app's pod, which has 3 GB, and each running job, which has 4 GB, hold a copy each.
An import of the model from Hugging Face, 1.1 GB for e5-base, takes several minutes: say so before it starts.
With any of these models entity resolution joins two spellings by its rules or by the LLM's decision, and never on their embeddings' similarity alone: no threshold was measured for them, and e5-base scores two different customers of one chain 0.97.

#### In the app and the jobs

With `embedding_mode: cpu` the app and the jobs load the model from the Model Registry in their own processes, in `$ENV`, whose image carries CPU torch and sentence-transformers: `python-feature-pipeline` from a Hopsworks release that ships the ontology app.
They write each text's prefix from `embedding.query_prefix` and `embedding.passage_prefix`, and the vectors store is named after the model's registry name and version, so another version rebuilds the vectors.
The block takes the model from the registry, or imports it, and runs [embedding_dimension.py](embedding_dimension.py) as a Python job in `$ENV`, which loads the model as the app does and prints the size of its vectors; it deploys nothing.
It copies the script into this directory for the job and deletes the copy however the job ends:

```python
import json
import os
import shutil
import sys

import hopsworks

SLUG, SYSTEM_DIR, ENV = "<slug>", "<SYSTEM_DIR>", "<ENV>"
REF = os.path.join(os.path.dirname(hopsworks.__file__), "skills/data/hops-ontology/references/auto_ontology")
# The row of requirements.embedding_deployment_model; for registry, REPO and REVISION are None and VERSION is requirements.embedding_registry_version.
REPO, REVISION, REGISTRY_NAME, VERSION = (
    "intfloat/multilingual-e5-base", "d128750597153bb5987e10b1c3493a34e5a4502a", "multilingual_e5_base", None,
)

sys.path.insert(0, REF)
from model_source import model_for

project = hopsworks.login()
model, verified = model_for(
    project.get_model_registry(), REGISTRY_NAME, repo=REPO, revision=REVISION, version=VERSION,
    hf_token=os.environ.get("HF_TOKEN") or None,
)
if REVISION and not verified:
    print(model.name, model.version, "REVISION NOT VERIFIED")
shutil.copy(f"{REF}/embedding_dimension.py", "embedding_dimension.py")
try:
    api = project.get_job_api()
    config = api.get_configuration("PYTHON")
    config["appPath"] = f"/Projects/{project.backing_name}/{SYSTEM_DIR}/embedding_dimension.py"
    config["environmentName"] = ENV
    config["resourceConfig"].update(cores=1.2, memory=4096, gpus=0)  # as the system's jobs
    job = api.get_job(f"{SLUG}-embedding-dimension") or api.create_job(f"{SLUG}-embedding-dimension", config)
    execution = job.run(args=f"{model.name} {model.version}", await_termination=True)
    out, err = execution.download_logs()
    job.delete()
finally:
    os.remove("embedding_dimension.py")
if not execution.success:
    raise SystemExit(open(err).read()[-3000:])
print(model.name, model.version, json.loads(open(out).read().strip().splitlines()[-1]))  # {"dimension": 768, ...}
```

A `ModelUnavailable` from `model_for` stops the phase before the script is copied or any job runs: [A model the cluster cannot download](#a-model-the-cluster-cannot-download).
A job that fails with `No module named 'torch'` or `No module named 'sentence_transformers'` ran in an environment whose image has no CPU torch, one of a Hopsworks release before it: set `models` `unmet` and tell the user to choose `deployment` or `gateway` for the embedding model in the factory.
Any other failure: the error the block prints names it.

Write into `ontology.yaml` `embedding.model_version`, the version the block printed, and `embedding.dimension`, the size it printed, for any model, and say so in the phase's report when the size differs from the number `reqs` wrote.

Record, with the e5-small names for that model:

```yaml
models: {status: met, revisions: {embed: d128750597153bb5987e10b1c3493a34e5a4502a}, dimension: 768, load_seconds: <s>, peak_mib: <MiB>}
embedding_model: {name: multilingual_e5_base, version: <v>}
```

For a registry model, `revisions` gives way to `prefixes: {query: <prefix>, passage: <prefix>}`, and `embedding_model` names the registry name and the version loaded.
A model of a pinned row whose revision is not verified adds `revision_verified: false` to the block.
With local LLM roles beside it, the `nemotronllm` entry and `model` are recorded as well.

### The CPU embedding deployment

With `embedding_mode: deployment` the model of [The embedding model on CPU](#the-embedding-model-on-cpu) is served by a Python deployment of the project, shared by its ontology systems.
The deployment runs [embedding_predictor.py](embedding_predictor.py) in a clone of `python-agent-pipeline`, which carries CPU torch and sentence-transformers, so nothing is installed.
The predictor answers KServe `:predict`, not the OpenAI API: the app and the jobs call it through the Hopsworks client, with each text's input type, and it writes the model's prefixes itself, from the deployment's environment variables `EMBEDDING_QUERY_PREFIX` and `EMBEDDING_PASSAGE_PREFIX`, which default to e5's.

Each instance has 2 cores and 3 GB, and runs one forward pass at a time.
One instance is always up, so a chat question never waits for a cold start, and the autoscaler adds instances, up to four, while their CPU stays above 70%, as during a first build of a large catalog.
Cloning the environment takes several minutes: say so before it starts.
When the predictor script shipped with the skill differs from the one the deployment's instances started with, whose hash the deployment's `EMBEDDING_PREDICTOR_SHA256` records, or the deployment's environment from the row's prefixes, the block below saves the deployment, which replaces its instances one by one, about a minute each; the deployment is shared by the project's systems, so say so first.

```python
import hashlib
import os
import sys

import hopsworks
from hsml.python.predictor import Predictor as PythonPredictor
from hsml.resources import PredictorResources, Resources
from hsml.scaling_config import PredictorScalingConfig, ScaleMetric

SLUG = "<slug>"
REF = os.path.join(os.path.dirname(hopsworks.__file__), "skills/data/hops-ontology/references/auto_ontology")
ENV = "ontology-embedding"            # shared by the project's ontology systems, outlives each of them
SCRIPTS = "Resources/ontology-embedding"
# The row of requirements.embedding_deployment_model; for registry, REPO and REVISION are None.
REPO, REVISION, REGISTRY_NAME, VERSION, NAME = (
    "intfloat/multilingual-e5-base", "d128750597153bb5987e10b1c3493a34e5a4502a", "multilingual_e5_base", None, "e5baseembed",
)
PREFIXES = {"EMBEDDING_QUERY_PREFIX": "query: ", "EMBEDDING_PASSAGE_PREFIX": "passage: "}

sys.path.insert(0, REF)
from model_source import check_deployment, model_for

project = hopsworks.login()
mr, ms = project.get_model_registry(), project.get_model_serving()
env_api, datasets = project.get_environment_api(), project.get_dataset_api()
model, verified = model_for(
    mr, REGISTRY_NAME, repo=REPO, revision=REVISION, version=VERSION, hf_token=os.environ.get("HF_TOKEN") or None,
)
if REVISION and not verified:
    print(model.name, model.version, "REVISION NOT VERIFIED")
deployment = ms.get_deployment(NAME)
if deployment is not None:
    check_deployment(deployment, model)
if env_api.get_environment(ENV) is None:
    env_api.create_environment(
        ENV,
        description="CPU embedding model of the project's ontology systems",
        base_environment_name="python-agent-pipeline",
        await_creation=True,
    )
if not datasets.exists(SCRIPTS):
    datasets.mkdir(SCRIPTS)
script = f"/Projects/{project.backing_name}/{SCRIPTS}/embedding_predictor.py"
with open(f"{REF}/embedding_predictor.py", "rb") as shipped:
    predictor_sha256 = hashlib.sha256(shipped.read()).hexdigest()
datasets.upload(f"{REF}/embedding_predictor.py", SCRIPTS, overwrite=True)
# One worker per instance: the predictor gives every core to one copy of the model.
# The hash records the script the instances started with: they run a copy made when the deployment was saved, and the file in SCRIPTS is shared by every CPU embedding deployment.
wanted = {"KSERVE_WORKERS": "1", "EMBEDDING_PREDICTOR_SHA256": predictor_sha256, **PREFIXES}
if deployment is not None and any((deployment.env_vars or {}).get(k) != v for k, v in wanted.items()):
    # A deployment reads its script and environment when an instance starts: saving it replaces the instances one by one.
    deployment.script_file = script
    deployment.env_vars = {**(deployment.env_vars or {}), **wanted}
    deployment.save(await_update=600)
if deployment is None:
    deployment = PythonPredictor(
        name=NAME,
        model_name=model.name,
        model_path=model.model_path,
        model_version=model.version,
        script_file=script,
        environment=ENV,
        description=f"The CPU embedding model of the project's ontology systems, created by {SLUG}",
        resources=PredictorResources(
            requests=Resources(cores=2, memory=3072, gpus=0),
            limits=Resources(cores=2, memory=3072, gpus=0),
        ),
        scaling_configuration=PredictorScalingConfig(
            min_instances=1, max_instances=4, scale_metric=ScaleMetric.CPU, target=70
        ),
        env_vars=wanted,
    ).deploy()
if not deployment.is_running():
    deployment.start(await_running=900)
answer = deployment.predict(data={"instances": [{"text": "How many orders?", "input_type": "query"}]})
print(deployment.name, model.name, model.version, "dimension", len(answer["predictions"][0]))  # 768 for e5-base, 384 for e5-small
```

The description names the slug for the same reason as the vLLM deployments'.
A deployment that does not reach Running, or a predict call that fails: read `hops deployment logs <name>`; the predictor refuses a malformed request with HTTP 400 and names what it expected.
A `ModelUnavailable` from `model_for` stops the phase before anything is created: [A model the cluster cannot download](#a-model-the-cluster-cannot-download).
A `DeploymentConflict` from `check_deployment` stops it before anything is created or saved: the deployment of that name already serves another model for the project's other systems (two registry names that differ only in case and punctuation, or after their first 24 letters and digits, get one name), or another version of this one, and is left as it is; set `models` `unmet` with its message and tell the user what it says.

The dimension the block prints is the system's: set `embedding.dimension` in `ontology.yaml` to it, for any model, and say so in the phase's report when it differs from the number `reqs` wrote.

Record, with the e5-small names for that model:

```yaml
models: {status: met, revisions: {embed: d128750597153bb5987e10b1c3493a34e5a4502a}, dimension: 768, environment: ontology-embedding, scripts: Resources/ontology-embedding}
embedding_model: {name: multilingual_e5_base, version: <v>}
serving:
  deployments:
    - {deployment: e5baseembed, role: embed, model: multilingual_e5_base, model_version: <v>, shared: true}
```

For a registry model, `revisions` gives way to `prefixes: {query: <prefix>, passage: <prefix>}`, and `embedding_model` and the deployment entry name the registry name, the version served and the deployment `deployment_name` gives it.
A model of a pinned row whose revision is not verified adds `revision_verified: false` to the block; a registry model has no pinned revision and records none.
With local LLM roles beside it, the `nemotronllm` entry and `model` are recorded as well.

### A model the cluster cannot download

`model_for` in [model_source.py](model_source.py) takes each model from the project's Model Registry, under its registry name: the newest version whose description names the pinned revision, as an import from Hugging Face writes it, else the newest version under that name, which a user saved by hand.
A model saved by hand whose description does not name the revision is served as it is, and the blocks print `REVISION NOT VERIFIED` for it: say in the phase's report that its revision is not verified, naming its version.
Only when the registry has no version under the name does `model_for` import the model from Hugging Face, and first it asks `huggingface.co` for the model's revision from the terminal, with a 10 s timeout.
The import runs in the backend, so it can fail even when the terminal reaches Hugging Face, and a failed import counts the same.

When the registry has no version and the import is not possible, `model_for` raises `ModelUnavailable`, and the phase stops: set `models` `unmet` with its message and tell the user, in plain words, that the model (its repository and revision) is not in the project's Model Registry and the cluster cannot download it.
They put it there under the registry name of its row above before the app can run, as below; or they choose another model in the factory: for embeddings, a model on the LLM gateway, which in an air-gapped install serves an embedding model hosted in Hopsworks, or a sentence-transformers model already in the Model Registry (`embedding_deployment_model: registry`).
Nothing after the models phase runs until then; the build resumes at `models`.

On a machine with internet access, download the model directory at the pinned revision, here e5-base, keeping only the safetensors weights: the other formats are copies of the same weights, and the download's cache directory is not part of the model:

```python
import shutil
from pathlib import Path

from huggingface_hub import snapshot_download

directory = snapshot_download(
    "intfloat/multilingual-e5-base",
    revision="d128750597153bb5987e10b1c3493a34e5a4502a",
    local_dir="multilingual-e5-base",
    ignore_patterns=[
        "onnx/*",
        "openvino/*",
        "pytorch_model.bin",
        "tf_model.h5",
        "rust_model.ot",
        "flax_model.msgpack",
    ],
)
shutil.rmtree(Path(directory) / ".cache", ignore_errors=True)
```

Bring the directory into the project, such as to `Resources/multilingual-e5-base`, and save it as a Python model under the registry name, with the repository and the revision in its description, from a terminal or a notebook of the project:

```python
import hopsworks

mr = hopsworks.login().get_model_registry()
model = mr.python.create_model(
    "multilingual_e5_base",
    description="intfloat/multilingual-e5-base at revision d128750597153bb5987e10b1c3493a34e5a4502a",
)
model.save("Resources/multilingual-e5-base")  # moves the directory into the registry
```

A machine that reaches both Hugging Face and the cluster saves the downloaded directory directly, after `hopsworks.login(host=..., project=..., api_key_value=...)`.
The Nemotron models of local mode are saved the same way, under their own registry names, repositories and revisions, and without `ignore_patterns`.
Any other sentence-transformers model is saved the same way, under a name the user chooses, and served with `embedding_deployment_model: registry`, that name and the model's prefixes.
