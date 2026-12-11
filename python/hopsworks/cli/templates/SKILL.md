---
name: hops
description: Use when working with Hopsworks — feature groups, feature views, training datasets, storage connectors, models, deployments, projects, jobs, and datasets. Auto-invoke when the user discusses feature engineering, feature store operations, ML pipelines, model serving, external data sources, Superset, or needs to interact with Hopsworks.
allowed-tools: Bash(hops *)
---

# Hopsworks CLI

You have access to the `hops` CLI to interact with the user's Hopsworks cluster.
Run read-only commands directly and confirm before destructive actions.
Every group and command takes `-h` (or `--help`): `hops -h` lists the groups, `hops fg -h` the commands of a group, `hops fg create -h` the options of one command.
Read the help of a command before guessing its flags.
For SDK and concept questions, search the docs through the `hopsworks-docs` MCP server (`https://mcp.hopsworks.ai/mcp`); `hops setup` registers it in `.mcp.json`.

## Current Context

Project:
!`hops project info --json 2>/dev/null`

Feature Groups:
!`hops fg list --json 2>/dev/null`

Feature Views:
!`hops fv list --json 2>/dev/null`

Jobs:
!`hops job list --json 2>/dev/null`

## Authentication

```bash
hops setup                 # Browser token flow (first run on a new machine)
hops login --api-key ...   # Scripted fallback (CI, containers)
hops project use <name>    # Switch active project
```

Inside a Hopsworks terminal pod, authentication is automatic via JWT.

## Projects

```bash
hops project list                         # List projects
hops project use <name>                   # Switch active project
hops project info                         # Current project details: owner, your role, backing name, feature store
hops project leave --yes                  # Leave the active project (members only; the owner cannot)
hops project members list                 # Members, their role, the owner, pending invites
hops project members add <email> --role "Data scientist"  # Data owners add, set and remove
hops project members invite <email> --role "Data scientist"  # No account yet (add answers "not found"): joins once signed up, 14 days
hops project members set <email> --role "Data owner"
hops project members remove <email> --yes # Pauses the schedules of jobs they created; --keep-schedules; cancels an invite
hops project members transfer <email> --yes  # Owner only, to a Data owner; the new owner pays
hops project members usage --since 7d     # CPU and memory each member used (use, not the bill); Data owners see all
hops project costs --window month         # Kubernetes cost of the project (data owners); --project NAME, --json
```

## Platform administration

```bash
hops admin costs --window week            # Cost of every namespace (HOPS_ADMIN, API key with the ADMIN scope)
hops admin costs --by department          # The same, one row per department
```

## Feature Groups

```bash
hops fg list                              # List all feature groups
hops fg info <name> [--version N]         # Show details + schema + tags
hops fg preview <name> [--limit 10]           # Preview data rows
hops fg feature list <name>                   # List features with types
hops fg stats compute <name>            # Compute statistics (turns them on, waits for the job)
hops fg search <name> --vector "0.1,..."  # KNN similarity search
hops fg keyword list <name>                   # List keywords (plain labels)
hops fg keyword add <name> <kw>           # Attach a keyword
hops fg keyword remove <name> <kw>        # Remove a keyword
hops fg lineage <name> [--version N]      # Upstream/downstream lineage
hops fg delete <name> --version N --yes                  # Delete
hops fg delete <name> --version N --force --yes          # Delete even if feature views depend on it (leaves them in place)
hops fg delete <name> --version N --delete-feature-views --yes # Delete + also delete dependent feature views
```

`lineage` shows parent feature groups, the storage connector, and the data
source upstream, plus generated feature views and feature groups downstream.

### Create

```bash
hops fg create <name> --primary-key <cols> [flags]
```

Flags:
- `--primary-key <cols>` — comma-separated primary-key columns (required)
- `--features "name:type[:description],..."`: the schema (bigint, double, boolean, timestamp, string, `array<float>`); the optional third field is a per-column description
- `--partition-key <cols>` — comma-separated partition columns
- `--online` — enable online storage (Kafka + RonDB + Spark materialization)
- `--event-time <col>` — event-time column for time-travel queries
- `--embedding "col:dim[:metric]"` — vector column, auto-enables online (metrics: cosine, l2, dot_product)
- `--description <text>` — free-form description
- `--version <n>` — explicit version (backend auto-assigns when omitted)
- `--data-source <name>`: store the offline data on this S3, GCS or ADLS data source, in a new folder `hopsable/<name>_<8 hex>/` that `hops fg info` shows as Location. The only way to make a managed group on a data source. `hops fg delete` deletes every object under that Location: ask the user first, naming it

### External Feature Groups

An external feature group reads from a data source in place; Hopsworks stores only its metadata.
Give one source spec:

```bash
# SQL / warehouse sources (Snowflake, BigQuery, Redshift, JDBC, ...)
hops fg create-external <name> --connector <ds> --query "SELECT ... FROM ..." --primary-key <cols> --no-statistics
# Object storage (S3, ADLS, GCS): a file or a prefix
hops fg create-external <name> --connector <ds> --path sales/ --data-format parquet --primary-key <cols> --no-statistics
# MongoDB collection
hops fg create-external <name> --connector <ds> --database <db> --table <collection> --primary-key <cols> --no-statistics
```

- A HubSpot, Salesforce or Shopify source is never mounted: `create-external` refuses it, since no Python read, preview or SQL works on such a group. A Google Analytics source reads its report sync instead (hops-data-sources, google-sources.md). Copy the others with `hops fg ingest <name> --connector <ds> --table <resource> --primary-key <cols> --no-statistics` (skill hops-data-sources).
- Mount with `--no-statistics`: statistics start a job that reads the whole source, and the mount waits for it. Compute them later with `hops fg stats compute <name>` (it turns statistics on and waits for the job) and read them with `hops fg stats info <name>`.
- Always pass `--features "id:bigint,city:string,..."` for a SQL or warehouse source (`--query`, `--table`), with the names and types `hops datasource preview <ds> --table <table>` shows. Without it Hopsworks reads the schema by running the source query, which on a large table runs until the source's statement timeout and fails. For the other sources it is optional.
- To look at a source table, mount a LIMIT query with `--no-statistics` and `hops fg preview` it (or `hops datasource preview <ds> --table T`). Never read a data source with a database driver and a credential copied from a secret; report a failed read. A query is written against the source's schema (`schema.table`), not the `--database` name. `hops datasource infer-metadata` is optional (needs the cluster's platform intelligence key) and comes after the look.
- `--online` enables the online store; rows then go in with `hops fg insert`, offline data stays in the source.
- `hops fg list` shows every type in its TYPE column (`managed`, `stream`, `external`, `spine`); `--type external` lists only external groups.
- `hops fg info <name>` shows the connector, query or path, and the access state.
- `hops fg test-access <name>` checks that the stored credentials can read the source.
- `hops fg delete` on an external group removes its metadata only; the source table is untouched.

### Insert

```bash
hops fg insert <name> --file data.csv     # Load CSV / JSON
hops fg insert <name> --generate 100      # Synthetic rows from the schema
cat data.json | hops fg insert <name>     # Stdin JSON
```

`--online` skips offline materialization (writes only to Kafka/RonDB).

### Derive

```bash
hops fg derive enriched \
  --base transactions \
  --join "products LEFT product_id=id p_" \
  --join "customers LEFT customer_id" \
  --primary-key order_id
```

Join spec: `"<fg>[:<ver>] <INNER|LEFT|RIGHT|FULL> <on>[=<right_on>] [prefix]"`.

## Feature Views

```bash
hops fv list
hops fv info <name> [--version N]
hops fv preview <name> [--limit 10] [--td-version N]   # First rows, keys and event time, untransformed
hops fv create <name> --feature-group <fg> [--except <cols>] [--join <spec>] [--transform <fn:col>]
hops fv lookup <name> --entry "id=42,region=eu"       # Online vector lookup
hops fv read <name> [--limit 100] [--output data.parquet]
hops fv lineage <name> [--version N]               # Parent FGs + generated models
hops fv delete <name> --version N --yes
```

## Training Datasets

```bash
hops td list <fv> [--fv-version N]
hops td compute <fv> [--fv-version N]                   # Materialize
hops td compute <fv> [--fv-version N] --split "train:0.8,test:0.2"
hops td read <fv> [--fv-version N] --td-version N [--split train] [--output train.parquet]
hops td lineage <fv> [--fv-version N] [--td-version N]   # Parent FGs + trained models
hops td delete <fv> [--fv-version N] [--td-version N] --yes
```

In CSV exports from `fv read` and `td read`, arrays and structs are stored as JSON inside each cell. Nested binary values that contain valid UTF-8 become strings. Other binary values become arrays of byte values, so the bytes `ff 8a` appear as `[255, 138]`.

## Transformations

```bash
hops transformation list
hops transformation create --file scaler.py
hops transformation create --code '@udf(float)
def double_it(value):
    return value * 2'
```

## Models

```bash
hops model list
hops model info <name> [--version N]
hops model register <name> <path> [flags]
hops model download <name> [--version N] [--output dir]
hops model lineage <name> [--version N]   # Upstream feature view + training dataset
hops model delete <name> --version N --yes
```

Register flags:
- `--framework <sklearn|tensorflow|torch|python|llm>` (default: python)
- `--metrics "accuracy=0.95,auc=0.91"`
- `--feature-view <name>` + `--td-version <n>` — provenance + auto schema
- `--input-example <file>` — JSON file with a sample input
- `--description <text>`

## Deployments

```bash
hops deployment list
hops deployment info <name>                     # Status (live) and Restarts of the predictor's pods
hops deployment info <name> --stable 60         # exit 1 unless Running with no restart for 60 s
hops deployment create <model> [--version N] [--script predict.py]
hops deployment start <name> [--no-wait] [--timeout 600]   # prints each status; a stuck one fails naming it and its reason
hops deployment stop <name>
hops deployment predict <name> --data '{"instances": [[1,2,3]]}'
hops deployment predict <name> --data '{...}' --via-api --timing --json   # through the Hopsworks API: {status, ms, response}
hops deployment env <name>                       # Predictor env vars, KEY=VALUE
hops deployment set-env <name> K=V... [--unset K]...   # Merge, save as a new version, wait for Running (--timeout 300)
hops deployment update <name> [--script p.py] [--no-schema] [--model-version N] [--env E] [--cores C] [--memory MB] [--gpus G] [--min-instances N] [--max-instances N]   # Change it as a new version (--cores requests C/2); never delete and recreate
hops deployment versions <name>                  # Versions, active one, env key names and digest
hops deployment rollback <name> <version>        # Activate an earlier version
hops deployment logs <name> [--component predictor] [--tail 50]
hops deployment lineage <name>                  # Served model + its FV/TD lineage
hops deployment delete <name> --yes
```

**Tips**
- The serving and training images run scikit-learn 1.8.0 (pandas-training-pipeline pins it to match the KServe sklearn server; pandas-inference-pipeline is built on it): train with that version.
- Deployment names must be alphanumeric only.
- `set-env`, `update` and `rollback`: `refused` means nothing changed; `unknown` means the write was sent and may still apply, so read `hops deployment versions <name>` before trying again. The deployment verbs work with a SERVING-only key when `HOPSWORKS_PROJECT_ID` is set.
- Artifact layout at inference time: predictor script at `/mnt/artifacts/`, model at `/mnt/models/`.

## Jobs

```bash
hops job list
hops job info <name>
hops job create <name> --type python --app-path Resources/jobs/x.py [--env <environment>]
hops job run <name> [--wait] [--start-timeout 600] [--args "..."]   # --wait prints each state; stuck before RUNNING past --start-timeout, it fails and leaves the execution
hops job stop <name>
hops job logs <name> [--execution ID]
hops job history <name>
hops job wait <name> [--execution ID] [--timeout 840]   # returns when the run ends; exits 1 with the log tail if it failed
hops job schedule set <name> "0 0 * * * ?"              # Quartz 6-field cron
hops job schedule info <name>
hops job schedule pause <name>                           # stops firing; cron and settings kept
hops job schedule resume <name>
hops job schedule delete <name> --yes
hops job delete <name> --yes
```

## LLM gateway

```bash
hops llm gateway status [--project <name>] [--json]   # access, block reason, base URLs, default model, external models
hops llm gateway enable|disable [--project <name>]    # Data owner only
```

To call a model from a deployed app, agent or job, use the project's LLM gateway: the base URL (`baseUrls.openai` for OpenAI clients, `baseUrls.anthropic` for Anthropic clients) and a model from `hops llm gateway status` (one of its `External models`, or `default` when it shows a `Default model` and `Default routes: yes`), or, inside the workload, the injected `HOPSWORKS_LLM_OPENAI_BASE_URL`, `HOPSWORKS_LLM_ANTHROPIC_BASE_URL` and `HOPSWORKS_LLM_MODEL`. Authenticate with the project's API key (`SERVING_API_KEY` inside the workload). These variables exist where Hopsworks injects them. Where one is missing, take the base URL from `hops llm gateway status` and pass the project's API key as a project secret, read in the workload with `hopsworks.get_secrets_api().get_secret("<name>").value`. Never ask the user for a provider key unless they want to use their own.

Claude 5 models reject `temperature`: send only `model`, `messages` and `max_tokens`.

`Access: off` names its reason: `off` is the Data owner's switch (`access on` turns it back on); `credit`, `cap`, `metering`, `admin` and `budget` are set by the platform and stay in force whatever the switch says. `Access: unavailable` means Hopsworks could not read the block: run `status` again. A 403 on `access` means the caller is not the project's Data owner or the API key lacks the SERVING scope; "does not support" means the cluster has no access switch.

## Storage Connectors

```bash
hops datasource list
hops datasource info <name>
hops datasource databases <name>
hops datasource tables <name> --database X
hops datasource preview <name> --table T [--database X]
hops datasource delete <name> --yes
```

### Create

```bash
hops datasource create jdbc <name> --url "jdbc:..." --user u --password - < pw.txt   # secret from stdin, never on the command line
hops datasource create s3 <name> --bucket b --access-key ... --secret-key - [--region eu-west-1]
hops datasource create snowflake <name> --url ... --user u --password - \
  --database D --schema S --warehouse W [--role R]
# instead of --password: --token T, --private-key - < key.p8 or --private-key-file key.p8 [--passphrase P], or --generate-key --egress-ip IP
hops datasource create bigquery <name> --parent-project billing-proj --project-id gcp-proj \
  --dataset D --key-path /Projects/<backing name>/Resources/key.json
```

## Superset

Wraps `project.get_superset_api()`. Use this for dashboards.

```bash
hops superset dataset list
hops superset dataset create --database-id N --table-name T [--schema S] [--sql "SELECT ..."]

hops superset chart list
hops superset chart types [TYPE]               # chart types; one type's config schema
hops superset chart generate --dataset N --type xy --x event_time --y 'SUM(amount)' [--group-by c] [--time-grain P1D] [--name X] [--preview]
hops superset chart generate --dataset N --config @chart.json

hops superset dashboard list
hops superset dashboard create "My Dashboard" [--published]
```

`chart generate` goes through Superset's MCP service, which validates the config against the dataset before it saves the chart.

## Semantic Layer

Wraps `project.get_semantic_layer_api()`: metrics defined in YAML next to a dbt project, over feature groups.
The `hops-semantic` skill covers the YAML and every command; `hops semantic --help` lists them.

```bash
hops semantic list
hops semantic init <name> [--from-fg <fg>[:<version>] ...] [--path <dir>] [--repo new|<url>]   # scaffold, register, compile
hops semantic create <name> --path <dbt project dir> [--mode FOLLOW|PINNED] [--tag NAME=VALUE]
hops semantic info <name>                                   # settings, the build queries use, and whether it is stale
hops semantic compile <name> [--wait]                       # --wait shows the issues and exits 1 on an INVALID or FAILED build
hops semantic test <name> [--metrics a,b] [--no-compile]    # compile, then run each metric once on Trino; exit 1 on any failure
hops semantic metrics <name> [--group-by a,b]
hops semantic dimensions <name> [--metrics a,b]
hops semantic query <name> --metrics a,b [--group-by metric_time__month,customer__country] [--where "..."] [--order-by -a] [--limit N] [--explain]
hops semantic dashboard <name> --metrics a,b [--group-by customer__country] [--title T]   # Superset dashboard on your own semantic connection
hops semantic export run <name> <export> [--wait]           # run an export's job now (Data Owner)
```

## File system (HopsFS)

A project's display name is never part of a path, schema or URL: use its backing name, shown by `hops project info` with the feature store name.

```bash
hops files list [path]
hops files mkdir /Projects/<backing name>/newdir
hops files upload ./file.txt /Projects/<backing name>/Resources/
hops files download /Projects/<backing name>/Resources/out.log --output ./
hops files delete /Projects/<backing name>/stale --yes

# Share a dataset with another project (Data Owner role required in source project)
hops files share Resources/my_dir --target other_project [--permission READ_ONLY|EDITABLE|EDITABLE_BY_OWNERS]
hops files unshare Resources/my_dir --target other_project
```

## Project files

A Hopsable sandbox can mount the project. `cat /run/hopsfs/status.json` says whether it is up:
with `"state": "mounted"` and `"mountpoint": "/Projects/${HOPSWORKS_PROJECT_BACKING_NAME:-$HOPSWORKS_PROJECT}"`,
read and write the project's files under that path with plain file tools (`ls`, `cat`, `cp`, pandas). Any other
state, no such file, or another mountpoint: use `hops files`. A `/Projects` directory alone is not
a mount. Sharing is always `hops files share` / `unshare`. A small file written through the mount
costs about as much as an upload, so a git work tree stays off it.
Errno 122 (Disk quota exceeded) on a write to the project's files, in a job or a notebook, means the project's storage quota is reached: tell the user that limit is reached and how to ask for more, which a refused `hops files upload` prints. Do not retry the write.

After an online insert, wait for ingestion (wait_for_online_ingestion); an "Online writes paused" error means the project's online storage quota is reached: tell the user, do not retry.

## Search

```bash
# Project-scoped search across feature groups, feature views, training datasets, features,
# datasets, semantic layer metrics, semantic projects and saved queries, jobs, apps, models, deployments,
# agents and data sources
hops search "transactions"

# Global search across every project the caller can see
hops search "transactions" --global

# Restrict to one entity type: feature_group, feature_view, training_dataset, feature,
# dataset, metric, semantic_project, saved_query, job, app, model, deployment, agent, data_source
hops search "transactions" --type feature_group
hops search "fraud" --type model
hops search "revenue" --type metric   # DETAIL leads with the metric's semantic project
hops search "sales" --type semantic_project   # DETAIL is the semantic project's root path
hops search "revenue" --type saved_query   # DETAIL leads with the saved query's semantic project

# Filter by keyword and/or schematized tag (repeatable)
hops search "transactions" --keyword fraud --keyword production
hops search --tag "ownership:owner=jim" --tag "lifecycle:env=prod"
```

## Session (teleport)

Move a coding agent session between this machine and a Hopsworks terminal pod (Claude Code is pre-installed in the pod image). `push` hands the session you are in to the pod, which lands it on its own; `pull` reclaims it; `new` starts a fresh one on the pod; `mirror` streams the live pod terminal to your laptop.

```bash
hops session push [SESSION_ID]     # Hand the current session to the pod (baton hand-off)
hops session push --fork           # Copy instead of hand off (local stays canonical)
hops session start [--prompt "..."]  # Start a fresh session on the pod
hops session pull [SESSION_ID]     # Reclaim a session onto this machine
hops session pull --force          # Steal the baton from a live pod
hops session list [--all]          # Show sessions and where each lives
hops session stop                  # Stop the pod terminal from the CLI
hops session extend [--hours N]    # Give the pod terminal more time (CLI-started ones last 12h)
hops session mirror [--write]      # Attach to the live pod terminal
hops git provider list             # Git provider tokens registered with Hopsworks
hops git provider set --provider github --username <you>   # Register a personal access token (prompted, hidden)
hops git provider login            # Browser login saved as the account's GitHub provider (no delete_repo; gh's own login is untouched)
```

Notes:
1. Push and new wait briefly for the pod's landing ack, then print `Landed on pod`. On a cold start (the push that boots the pod) it may print `Not landed yet`; it still lands via the pod boot shell.
2. The watcher lands a pushed session only once a terminal is open (a tmux session exists). Open the terminal tab first, then run `hops session start`.
3. Sessions stage per working directory (a slug of the cwd). `claude --resume` resolves only from a path that hashes to the same slug, which `pull` prints for you.
4. `push` can sync your git checkout to the pod. It asks once how the pod should authenticate: an existing SSH key, a new passphrase-free key it generates for Hopsworks (`ssh-keygen`, then `gh ssh-key add` when the GitHub CLI is logged in; Linux/macOS/WSL only), or a provider personal access token registered with Hopsworks (the pod clones over HTTPS; the only option for an HTTPS remote). The answer is remembered in `~/.hops.toml`.

## Context and LLM Integration

```bash
hops context              # Markdown summary for LLM ingestion
hops context --json       # Same content as JSON
```

## Global Flags

```
--host <url>              # Override Hopsworks host
--api-key <key>           # Override API key
--project <name>          # Override project
--json                    # Machine-readable output
```

## Working with Hopsworks Efficiently

1. Start with `hops project list` then `hops project use <name>`.
2. Use `hops fg list` and `hops fv list` to discover resources.
3. Use `hops fg info <name>` before writing code that depends on a schema.
4. Use `hops context` for a full snapshot when you are about to plan work.
5. Use `--json` whenever parsing output programmatically.
6. Feature group and feature view names are case-sensitive.
