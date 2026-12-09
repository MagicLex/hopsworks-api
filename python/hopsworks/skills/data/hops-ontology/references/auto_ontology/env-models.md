# Building an ontology system: env and models

Part of [the build](README.md), which says how a phase starts and ends; the variables of [Before the first phase](README.md#before-the-first-phase) are set.

## env

The app and the jobs run in `python-feature-pipeline` itself when its image already ships the ontology app at `$AO_COMMIT`, and otherwise in `ontology-<first 8 characters of $AO_COMMIT>`, a clone of `python-feature-pipeline` with the app installed from the commit `$REF/requirements.txt` pins.
The clone is shared by the project's ontology systems: reuse it when another system already made it, and a newer pin makes a new one.
Move a system to a pin whose `relate-db` is newer than the image's only once the images ship that relate (`hops env libraries python-feature-pipeline --json` lists `relate-db`): the `relate` CLI stays at the image's release, and an older relate cannot open what a newer one writes.
The repository commits the built web UI, so the install needs no Node.
With `embedding_mode: cpu` the app and the jobs also need the CPU torch and sentence-transformers of the image, which a Hopsworks release that ships the ontology app carries; the models phase checks them.

1. **What the image ships.** `IMAGE_APP`, read in [Before the first phase](README.md#before-the-first-phase), says whether the image ships the pinned app.
2. **The image's environment.** When it ships the pinned app, `ENV=python-feature-pipeline`: nothing is cloned or installed.
3. **A clone.** Otherwise `ENV=ontology-${AO_COMMIT:0:8}`; cloning and installing the app's dependencies takes several minutes, so say so before it starts:

   ```bash
   cp $REF/requirements.txt .
   ```

   ```python
   import hopsworks

   ENV, SYSTEM_DIR = "<ENV>", "<SYSTEM_DIR>"
   env_api = hopsworks.login().get_environment_api()
   if env_api.get_environment(ENV) is None:
       env = env_api.create_environment(
           ENV,
           description="The ontology app for the project's ontology systems",
           base_environment_name="python-feature-pipeline",
           await_creation=True,
       )
       env.install_requirements(f"{SYSTEM_DIR}/requirements.txt", await_installation=True)
   print(ENV, "ready")
   ```

   `install_requirements` returning without an error is the success signal.
   A failed install leaves the clone behind without the package: read the error, delete the clone with `env_api.get_environment(ENV).delete()`, fix the cause and run the block again.

Record `env: {status: met, name: <ENV>, auto_ontology_commit: <AO_COMMIT>, cloned: <true for ontology-..., false for python-feature-pipeline>}`.
`hops factory system delete` deletes a clone only when no other system names it and no job or app runs in it, and never `python-feature-pipeline`.

## models

With `embedding_mode: cpu`, the default, the phase takes the embedding model from the project's Model Registry and deploys nothing: the app and the jobs load it themselves ([The embedding model on CPU](models-cpu.md#the-embedding-model-on-cpu)).
With `embedding_mode: deployment` it deploys that model as a Python deployment ([The CPU embedding deployment](models-cpu.md#the-cpu-embedding-deployment)).
Each model set to `local` it deploys with vLLM, below.
With no model set to `local` and the embedding model on the gateway, external or `hopsable`, there is nothing to do: set the phase `skipped`.
The models and the deployments are shared by every ontology system of the project: reuse what another system already made.
Each model comes from the project's Model Registry first, and is imported from Hugging Face only when the registry has no version of it and the cluster can download it: [A model the cluster cannot download](models-cpu.md#a-model-the-cluster-cannot-download).
One `nemotronllm` deployment serves every LLM role set to `local`.

| Role | Hugging Face id | Revision | Registry name | Deployment | vLLM config |
| --- | --- | --- | --- | --- | --- |
| embed (`embedding_mode: local`) | `nvidia/Nemotron-3.5-Embed-1B-BF16` | `e24ca1e346bcc53572bd7bdc02b3e8ebf66c197c` | `Nemotron_3_5_Embed_1B_BF16` | `nemotronembed` | `vllm/embed.yaml` |
| llm (`llm_mode` or `llm_fast_mode` local) | `RedHatAI/NVIDIA-Nemotron-3.5-Lightning-30B-A3B-FP8` | `bff279eb543e15f7c0e3f922661e66a1b78ac2e0` | `NVIDIA_Nemotron_3_5_Lightning_30B_A3B_FP8` | `nemotronllm` | `vllm/llm.yaml` |

The LLM checkpoint is about 32 GB, so an import of it takes a while: say so before it starts.
The two deployments share one GPU through time-slicing (a cluster prerequisite: the NVIDIA device plugin with `replicas: 2`), each requesting `nvidia.com/gpu: 1` and running one replica; their `gpu-memory-utilization` caps (0.12 and 0.80) are what keep them apart.
The configs carry no `served-model-name`: Hopsworks passes the deployment name, which is the `model` of every request.

```python
import os
import sys

import hopsworks
from hsml.llm.predictor import Predictor as VllmPredictor
from hsml.resources import PredictorResources, Resources
from hsml.scaling_config import PredictorScalingConfig

SLUG = "<slug>"
REF = os.path.join(os.path.dirname(hopsworks.__file__), "skills/data/hops-ontology/references/auto_ontology")
CONFIGS = "Resources/ontology-vllm"   # shared by the project's ontology systems, outlives each of them
WANTED = [  # embed for embedding_mode: local, llm for llm_mode or llm_fast_mode local; embed first
    ("embed", "nvidia/Nemotron-3.5-Embed-1B-BF16", "e24ca1e346bcc53572bd7bdc02b3e8ebf66c197c",
     "Nemotron_3_5_Embed_1B_BF16", "nemotronembed", "embed.yaml", 2, 8192),
    ("llm", "RedHatAI/NVIDIA-Nemotron-3.5-Lightning-30B-A3B-FP8", "bff279eb543e15f7c0e3f922661e66a1b78ac2e0",
     "NVIDIA_Nemotron_3_5_Lightning_30B_A3B_FP8", "nemotronllm", "llm.yaml", 4, 32768),
]

sys.path.insert(0, REF)
from model_source import model_for

project = hopsworks.login()
mr, ms, datasets = project.get_model_registry(), project.get_model_serving(), project.get_dataset_api()
if not datasets.exists(CONFIGS):
    datasets.mkdir(CONFIGS)
for role, repo, revision, registry_name, name, config, cores, memory in WANTED:
    model, verified = model_for(
        mr, registry_name, repo=repo, revision=revision, hf_token=os.environ.get("HF_TOKEN") or None,
        role="embedding model" if role == "embed" else "LLM",
    )
    print(role, model.name, model.version, "at the pinned revision" if verified else "REVISION NOT VERIFIED")
    datasets.upload(f"{REF}/vllm/{config}", CONFIGS, overwrite=True)
    deployment = ms.get_deployment(name)
    if deployment is None:
        # Built directly: hf_download registers the embedding model as TORCH, which deploy() would serve without vLLM.
        deployment = VllmPredictor(
            name=name,
            model_name=model.name,
            model_path=model.model_path,
            model_version=model.version,
            config_file=f"/Projects/{project.backing_name}/{CONFIGS}/{config}",
            description=f"The {role} model of the project's ontology systems, created by {SLUG}",
            resources=PredictorResources(
                requests=Resources(cores=cores, memory=memory, gpus=1),
                limits=Resources(cores=cores, memory=memory, gpus=1),
            ),
            scaling_configuration=PredictorScalingConfig(min_instances=1, max_instances=1),
        ).deploy()
    if not deployment.is_running():
        deployment.start(await_running=1800)
    print(role, model.name, model.version, deployment.name, deployment.get_state().status)
```

A `ModelUnavailable` from `model_for` stops the phase, and a model printed with `REVISION NOT VERIFIED` is one a user saved by hand: [A model the cluster cannot download](models-cpu.md#a-model-the-cluster-cannot-download) says what to do with each.
The description names the slug on purpose: `hops factory system delete --assets` keeps a shared deployment while any other system names it, and deletes it with the last one only when its description names that system.
A deployment that does not reach Running: read `hops deployment logs <name>`; out of GPU memory means the other deployment holds more than its cap, and no GPU means time-slicing is missing on the node.

Check that each local deployment answers one request, with the deployment name as the model:

```python
client = ms.get_deployment("nemotronllm").get_openai_client()
print(client.chat.completions.create(
    model="nemotronllm", max_tokens=16, messages=[{"role": "user", "content": "Say OK."}],
    extra_body={"chat_template_kwargs": {"enable_thinking": False}},
).choices[0].message.content)
client = ms.get_deployment("nemotronembed").get_openai_client()
print(len(client.embeddings.create(model="nemotronembed", input=["query: How many orders?"]).data[0].embedding))  # 2048
```

Record, leaving out what the models not set to local do not use:

```yaml
models: {status: met, revisions: {embed: e24ca1e346bcc53572bd7bdc02b3e8ebf66c197c, llm: bff279eb543e15f7c0e3f922661e66a1b78ac2e0}, configs: Resources/ontology-vllm}
embedding_model: {name: Nemotron_3_5_Embed_1B_BF16, version: <v>}
model: {name: NVIDIA_Nemotron_3_5_Lightning_30B_A3B_FP8, version: <v>}
serving:
  deployments:
    - {deployment: nemotronllm,   role: llm,   model: NVIDIA_Nemotron_3_5_Lightning_30B_A3B_FP8, model_version: <v>, shared: true}
    - {deployment: nemotronembed, role: embed, model: Nemotron_3_5_Embed_1B_BF16, model_version: <v>, shared: true}
```

With neither `llm_mode` nor `llm_fast_mode` local leave out `model` and the `nemotronllm` entry; with `embedding_mode` not local leave out the `nemotronembed` entry, and `embedding_model` unless a block below records it.
