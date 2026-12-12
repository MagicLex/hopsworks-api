# A pretrained model from the Hub

`hops model search` finds it and `hops model import <id>` registers it server-side (public models only). Serve it on `torch-inference-pipeline` (transformers and PIL are in it) with a small predictor that loads `MODEL_FILES_PATH`. Read `hops project info` for the free quota first, and ask `--cores 1 --memory 3072` for a CPU model under 500 MB: the default asks more than a busy project has free and is refused (412, 240058). KServe hands each instance to `predict` inside a list. Measured on the dev cluster (372 MB vision model): import 27 s, start 22 s, a first answer 5 s on 1 core, too slow for a live video feed: there the page's own model answers (hops-app `references/pretrained.md`).
Variables: `hops deployment env|set-env|versions|rollback <name>` and `predict ... --via-api --timing --json`: read [references/set-env.md](references/set-env.md) first.

A predictor script changed in place is not served by a stop and start: each deployment version keeps a copy of its script. Run `hops deployment update <name> --script <path>` (a new version), or `deployment.save()` in the SDK, then start.
