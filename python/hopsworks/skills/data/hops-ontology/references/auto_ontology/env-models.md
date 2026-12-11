# Building an ontology system: env and models

Part of [the build](README.md), which says how a phase starts and ends; the variables of [Before the first phase](README.md#before-the-first-phase) are set.

## env

The app and the jobs run in `python-agent-pipeline` itself when its image already ships the ontology app at `$AO_COMMIT`, and otherwise in `ontology-<first 8 characters of $AO_COMMIT>`, a clone of `python-agent-pipeline` with the app installed from the commit `$REF/requirements.txt` pins.
`AO_COMMIT`, the commit of the app the system runs, comes out of this phase: the image's when the image ships the app, else the one the clone is made for.
The agent image carries the CPU torch and sentence-transformers the embedding model on CPU needs, and the document readers; `python-feature-pipeline` no longer ships the app or torch.
The clone is shared by the project's ontology systems: reuse it when another system already made it, and a newer commit of the branch makes a new one.
Move a system to a commit whose `relate-db` is newer than the image's only once the images ship that relate (step 1's `relate`, the image's `relate --version`): the `relate` CLI stays at the image's release, and an older relate cannot open what a newer one writes.
The repository commits the built web UI, so the install needs no Node.

1. **What the image ships.** Run `$REF/app_commit.py` as a Python job in `python-agent-pipeline`, every time: it prints the app the image ships, its version and the commit pip recorded for it, the image's `HOPS_ONTOLOGY_EMBEDDING`, and the image's `relate` version:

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
   config["environmentName"] = "python-agent-pipeline"
   job = api.create_job(f"{SLUG}-app-commit", config)
   execution = job.run(await_termination=True)
   out, _ = execution.download_logs()
   print(open(out).read().strip().splitlines()[-1])    # {"version": "1.3.0", "commit": "<40 hex>", "embedding": null, "relate": "1.5.0"}
   job.delete()
   ```

   Delete `app_commit.py` from this directory afterwards, and keep the printed line as `IMAGE_APP`: [Before the first phase](README.md#before-the-first-phase) runs this step first, since the reqs phase reads its `embedding`.
   The image ships the pinned app when that `commit` is `$AO_COMMIT` and `agent` is true; an image that installed the app from a wheel records no commit and does not match a commit pin, and an image without the app prints `null` for both.
   On Hopsable the image also ships the pinned app when `commit` is null, `embedding` is `hopsable` and `agent` is true ([Before the first phase](README.md#before-the-first-phase)).
   Decide from this job, not from `hops env libraries python-agent-pipeline`: that list is what the platform recorded for the environment, and it can lag an image pushed after it.
2. **The image's environment.** When it matches, `ENV=python-agent-pipeline` and `AO_COMMIT` is the pinned commit: nothing is cloned or installed.
3. **A clone.** Otherwise `ENV=ontology-${AO_COMMIT:0:8}`; cloning and installing the app's dependencies takes several minutes, so say so before it starts.
   A cluster without internet access cannot reach GitHub: there, set `env` `unmet` and say that the cluster's `python-agent-pipeline` image must ship the app.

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
           base_environment_name="python-agent-pipeline",
           await_creation=True,
       )
       env.install_requirements(f"{SYSTEM_DIR}/requirements.txt", await_installation=True)
   print(ENV, "ready")
   ```

   `install_requirements` returning without an error is the success signal.
   Then run step 1's job once more with `config["environmentName"] = ENV`: its line must show `commit` equal to `$AO_COMMIT` and `"agent": true`.
   With another commit the install did not take; with `"agent": false` the environment cannot run the chat agent's launcher, so set `env` `unmet` and say which it is, since the app phase would otherwise deploy an agent that cannot start.
   A failed install leaves the clone behind without the package: read the error, delete the clone with `env_api.get_environment(ENV).delete()`, fix the cause and run the block again.

Record `env: {status: met, name: <ENV>, auto_ontology_commit: <AO_COMMIT>, cloned: <true for ontology-..., false for python-agent-pipeline>}`.
`hops factory system delete` deletes a clone only when no other system names it and no job or app runs in it, and never `python-agent-pipeline` or `python-feature-pipeline`.

### Moving a built system

A built system moves to the environment of a newer app when steps 1 to 3 above give another `AO_COMMIT` than its `env.auto_ontology_commit`: they give `ENV`, `python-agent-pipeline` or an `ontology-<commit>` clone of it.
A system built before the app moved, whose `env.name` is `python-feature-pipeline` or an `ontology-<commit>` clone of it, moves the same way, since `python-feature-pipeline`'s image no longer ships the app, torch or sentence-transformers.
Then, with the system's schedules paused and none of its jobs running (the app waits 30 s for a job's lease and then does not start), stop the app, move it and its jobs, translate the new commit's text when the UI language is not `en`, and start it:

```python
import hopsworks
import yaml

SLUG, ENV = "<slug>", "<ENV>"
project = hopsworks.login()
apps, jobs = project.get_app_api(), project.get_job_api()
apps.get_app(SLUG).stop()
# The app is the job named <slug>, so saving its configuration moves it as it moves the system's jobs; the names are
# listed, since another system's slug may start with this one's.
for name in [SLUG] + [f"{SLUG}-{job}" for job in ("ingest", "compile", "embed", "reset", "resolve", "documents", "translate")]:
    job = jobs.get_job(name)
    if job is not None:
        job.config["environmentName"] = ENV
        job.save()
        print(name, jobs.get_job(name).config["environmentName"])
translate = jobs.get_job(f"{SLUG}-translate")
if translate is not None and (yaml.safe_load(open("ontology.yaml")).get("ui") or {}).get("language", "en") != "en":
    # The new commit's app may have new or changed text, which the run translates, keeping the rest.
    execution = translate.run(await_termination=True)
    print(translate.name, execution.final_status)
    if execution.final_status != "SUCCEEDED":
        out, err = execution.download_logs()
        print(open(err or out).read()[-3000:])
apps.get_app(SLUG).run(await_serving=True)
print(apps.get_app(SLUG).environment_name)
```
Then run steps 1 and 5 of the [app](app-sources.md) phase again, after copying the agent's launcher as that phase does: they deploy the chat agent in `ENV` from the new commit's code, and give its chat app the page this skill ships.
A system built before it had a chat agent gets one this way: record it under `serving.deployments` and `chat: agent` in the `app` block, as the app phase says.

A translation that fails leaves the app in English for the text the run did not translate: tell the user with the log it printed, and run it again as [The UI language](app-sources.md#the-ui-language) says once the cause is fixed.
Then record the new `env` block and resume the schedules.
Tell the user which environment the system moved from and to.
A system that moved from `python-feature-pipeline` itself must move before its app next starts on an image without the app, or the app does not start.

## models

With `embedding_mode: cpu`, the default, the phase takes the embedding model from the project's Model Registry and deploys nothing: the app and the jobs load it themselves ([The embedding model on CPU](models-cpu.md#the-embedding-model-on-cpu)).
With `embedding_mode: deployment` it deploys that model as a Python deployment ([The CPU embedding deployment](models-cpu.md#the-cpu-embedding-deployment)).
Each model set to `local` it deploys with vLLM, below.
With no model set to `local` and the embedding model on the gateway or `hopsable`, there is nothing to do: set the phase `skipped`.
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
