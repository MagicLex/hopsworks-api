# Building an ontology system: compile and verify

Part of [the build](README.md), which says how a phase starts and ends; the variables of [Before the first phase](README.md#before-the-first-phase) are set.

## compile

```bash
hops ontology checkpoint $SLUG          # note the generation: the run publishes the ones after it
hops job history $SLUG-compile          # the run the ingest or the documents job started, if one did
```

When semantic compilation is on, the ingest run started a compile run as it ended, and with documents the documents run started another when its report's `compile` says `started` or `already active`: while that run is queued or running, wait for it instead of starting another; otherwise run `hops job run $SLUG-compile --wait`.
With documents, the run compiles the documents' descriptions of tables and columns into `models/generated.yml` and replaces the descriptions it generated on the feature groups with them.
A job started while another of the system's jobs runs waits up to 15 minutes for it to end before it fails.
It sends many LLM calls, to both roles as [Which LLM role each step uses](README.md#which-llm-role-each-step-uses) lists: on one GPU, expect tens of minutes for a few dozen tables; with a provider's model on the LLM gateway, such as OpenAI's, a few minutes for the example's six tables.

Compile profiles each feature group through Trino, finds keys and joins, writes the terms, their column attributes and the semantic foreign keys into the graph, and then generates the semantic project:

- **The project.** One per system, in the dbt format, named as `ontology.yaml`'s `semantic_project` says, with its root `Resources/ontology/<slug>/semantic`, which every member can read, recorded in `system.yaml` as `semantic_project: {id, name, root, created}`.
  An adopted project keeps its root, mode and `dbt_project.yml`, is recorded with `created: false`, and is refused while its `models/generated.yml` was generated from another system.
- **Its files.** `dbt_project.yml` and `models/time_spine.yml`, written once; `models/generated.yml`, every semantic model, entity, dimension, measure and metric compile generates, replaced whole at each run in one save; `models/drafted/<metric>.yml`, the metrics members confirm in chat; anything else under `models/`, what members write themselves, which compile never touches.
- **What it generates.** A semantic model per feature group, entities from its key and the joins, a dimension per column (time dimensions at the grain of a day), the measures and metrics the LLM proposes from the numeric columns, each kept only if the project still validates and the metric answers a one-row query, and the suggested questions as saved queries. A column tagged as personal data is defined like any other; the job log lists what was left out, and why.
- **Serving.** In `FOLLOW` the semantic layer serves each valid build; in `PINNED` compile promotes the first valid build once, and from then on a Data owner promotes builds in Hopsworks.
  Then the graph mirrors the served build: a `Metric` node per metric, with `READS` to what it reads, and on each column the group-by over it.

Then check the exit conditions, reading the accepted generation read-only:

```bash
hops ontology checkpoint $SLUG
# The owner's path, or the project's copy where the cluster mints no proxy token (`owner_path` is then null).
G=$(hops ontology checkpoint $SLUG --json | python -c "import json, sys; d = json.load(sys.stdin); print(d['owner_path'] or d['copy_path'])")
# Every eligible table has a Term; a table whose columns are all foreign keys legitimately gets none.
relate --read-only -d $G --json "MATCH (t:Table) WHERE NOT (t)-[:REPRESENTS]->(:Term) AND EXISTS { MATCH (t)-[:CONTAINS]->(c:Column) WHERE NOT (c)-[:FOREIGN_KEY]->(:Column) } RETURN t.name AS table"
relate --read-only -d $G "MATCH (:Table)-[:REPRESENTS]->(term:Term) RETURN count(DISTINCT term) AS terms"
relate --read-only -d $G --json "MATCH (o:Ontology) RETURN o.semantic_build AS build; MATCH (m:Metric) RETURN count(m) AS metrics"
```

An environment whose image has no `relate` CLI (`command -v relate` prints nothing) runs the same queries through the Python package:

```bash
python -c "import relate, sys; print(relate.connect(sys.argv[1], read_only=True).execute(sys.argv[2]).fetchall())" $G "MATCH (:Table)-[:REPRESENTS]->(term:Term) RETURN count(DISTINCT term) AS terms"
```

```python
import hopsworks
import yaml

record = yaml.safe_load(open("system.yaml"))["semantic_project"]
project = hopsworks.login().get_semantic_layer_api().get_project(record["name"])
build = project.get_build(project.serving().build_id)
print(project.id == record["id"], project.root_path, build.id, build.status, len(project.list_metrics()))
```

- **Graph.** `hops ontology checkpoint` prints a `generation` above the one it printed before the run, equal to `head generation`, and a `published at` after the run started.
  Where the cluster mints no proxy token it prints the project's copy, with neither of the last two: the `generation` above the earlier one is the check, and the copy is built as the run ends.
- **Terms.** The first query returns no table, and the second counts the Terms.
- **Semantic project.** The recorded project has that id and a root that ends in `/ontology/<slug>/semantic`, or the adopted project's root, it serves a `VALID` build with at least one metric, and the graph's `Ontology` node names that build or an earlier one of the same files.
  The semantic layer makes a new build of unchanged files when a feature group of the project is created or recreated, as the documents run and other systems do, so the served build can be later than the one compile mirrored (`mirrored build <n>` in its log) and still define the same: the count of `Metric` nodes then equals the served build's metrics, and no compile is run for it, whose log would only say `build <m> defines what build <n> did: the graph mirrors it already`.
- **Vectors.** Run `hops job run $SLUG-embed --wait` once: it renders every object of the graph's head, embeds those without a vector of their current text, deletes the vectors of objects that are gone and publishes the vectors store; `hops job logs $SLUG-embed --stdout` then says `Published the vectors as generation <n>, built for graph generation <m>`, with `<m>` the `head generation` and no `(behind it)`.

Compile also proposes which columns name an entity of a term (a customer's or a supplier's name), and ends by running entity resolution on the columns a person has certified in the app (a term's Entities section, where entities are also merged and split): each such term gets an online feature group `<slug_>_<term>_<key>_entity_alias`, version 1, with every spelling the sources use and the entity it names, and `<slug_>_<term>_<key>_entity_vectors`, version 1, with the embeddings of the spellings that are not personal data; `<slug>-resolve` runs it on its own.
The patterns in `writes` are how `hops factory system delete --assets` finds those groups; it deletes a group a pattern matches only when the group's description says `ontology system <slug>; term <term id>` with this system's slug and no other system names the group.

A condition that fails after one more compile and embed: set `compile` `unmet` with the numbers.
Record `compile: {status: met, terms: <n>, metrics: <n>, semantic_project: {name: <name>, build: <served build id>}, vectors: {generation: <n>, graph_generation: <m>}, tables_without_term: [], graph: {checkpoint: <checkpoint id>, generation: <n>, published_at: <UTC>, path: <owner path>, project_copy: Resources/ontology/<slug>/graph}}`.

## verify

Ask the questions: for `wwi` the five in `$REF/examples/wwi/questions.yaml`, otherwise three drawn from `requirements.description`.

```bash
time hops ontology ask $SLUG "How many orders were placed in March 2025?" --json
```

Each answer has its text, `semantic_query` (the kind, `metric_query` or `listing`, and the metrics, group-bys, filters and time range the chat asked of the semantic project, with the project and the build that answered), the SQL the semantic layer planned, which is the statement Trino ran, and its rows (at most 100, with `truncated`).
For `wwi`, compare each with `answer` in `questions.yaml`; its `sql` is the reference query over the source tables.
A question asked without `--conversation-id` is answered on its own, with no earlier turns.
Asked in a conversation (`--conversation-id <uuid>`), a follow-up changes the earlier query, and a question about what was shown runs no query: `semantic_query.kind` is then `redraw` (the earlier rows drawn again), `about_result` (answered from those rows and the served definitions) or `no_earlier_turn`, and `semantic_query.refers_to` names the turn.
A question no metric answers comes back with a drafted metric, `draft` in the answer, `pending_confirmation`: record it as drafted, with the draft's name, and leave it, since only the member who asked confirms a draft (`hops ontology draft confirm`).

With documents, also ask one question the documents answer, such as what a term one of them defines means:

```bash
hops ontology documents items $SLUG --kind Term --state extracted --json | python -c "import json, sys; print([i['name'] for i in json.load(sys.stdin)][:10])"
time hops ontology ask $SLUG "What does <one of those terms> mean?" --json
```

The answer's `semantic_query.kind` is `document`, or a query's kind with `with_documents` true, and its `passages` hold at least one with a `number`, which its text cites as `[<number>]`, the `name` of one of the system's documents and the `quote`; `hops ontology documents list $SLUG` lists the documents.
An answer without such a passage sets `verify` `unmet` with the question and the answer's kind.
With `proxy_tokens: disabled` in the `app` block, `hops ontology ask` is refused: ask each of these questions through the chat agent instead, with the block below, one conversation a question.
The reply's `metadata["ontology"]` then holds what the record needs, the `kind`, the `metrics`, the `sql` and the `rows` of its semantic query, and a drafted metric's name as `draft` with `state` `pending_confirmation`; the answer is `reply.text` up to its last line, the link to the kept answer; and the documents' question passes when `reply.citations` holds a passage, whose `title` is one of the system's documents.
Take the term to ask about from what the documents run reported, since `hops ontology documents items` is refused too.

Then ask again through the chat agent, as the app's **Chat** page does, the first of these questions whose answer ran a query (its kind is `metric_query` or `listing`), and a follow-up in the same conversation.
Never ask again a question that drafted a metric, which would draft it a second time under another name.
With `proxy_tokens: disabled` that question was already asked through the agent: send only the follow-up, in its conversation.

```python
import os
import getpass
import pathlib
import sys

import hopsworks
import yaml

SLUG = "<slug>"
REF = os.path.join(os.path.dirname(hopsworks.__file__), "skills/data/hops-ontology/references/auto_ontology")

sys.path.insert(0, REF)
from agent_deployment import name_for

AGENT = name_for(SLUG, yaml.safe_load(open("system.yaml")))
member = getpass.getuser()   # the agent answers for a member of the project
agent = hopsworks.login().get_agent_serving().get_agent(AGENT)
first = agent.chat("<the first question that ran a query>", subject=member, timeout=300)
print(first.text)
again = agent.chat("Show that as a table", conversation_id=first.conversation_id, subject=member, timeout=300)
print(again.text)
```

The first reply is the answer `hops ontology ask` gave, ending with a link to the kept answer in the app, and the second says it shows the first one's result again with no query run: the agent reaches the app, and the conversation carries from one question to the next.
A reply that says the app is not answering, or that names no member, sets `verify` `unmet` with that reply.

Then run `hops ontology status <slug>` (exits 0 when ready; left out with `proxy_tokens: disabled`) and `hops factory system status <slug>`, fix what fails, and run them again.

Record each question, answer, kind, metrics, SQL and time, and the documents' question with the documents it cites, and set `system.status: built`:

```yaml
verify:
  status: met
  questions:
    - {question: "How many orders were placed in March 2025?", answer: "14", kind: metric_query, metrics: [order_count], sql: "SELECT ...", seconds: 21.4, matches: true}
    - {question: "What does backorder mean?", kind: document, cited: [wwi_handbook.md], seconds: 6.2}
  last_run: {when: <UTC>, problems: []}
```

With `proxy_tokens: disabled`, tell the user that the `hops ontology` commands, but `checkpoint`, and the MCP tools are refused on this cluster until an administrator sets the variable `hopsable_proxy_enabled` to `true` or upgrades Hopsworks to 5.3, whose Terminals need no such variable, and that the app, its chat and the agent need nothing of it.
Tell the user where the app is (`hops app url <slug>`, and the system's App view in the Factory), that its **Chat** page is the chat of the system's agent deployment, which keeps each member's conversations, so a question can refer to an earlier answer, and takes a thumbs up or down on a reply, recorded with the turn's trace on the agent's page in Hopsworks, that `hops ontology ask` and the MCP tools ask it from a terminal, that the semantic project can be opened and extended in Hopsworks under `Resources/ontology/<slug>/semantic`, or an adopted one at its own root, that a chat answer with rows can be kept on the app's **Dashboard**, shared by the Data owners and Data scientists, and refreshed there without the LLM, and that Observers and Feature store restricted members get the catalog read-only, no chat and no dashboard, since both answer with the login of the member who runs the app.
With documents, tell them too that what the documents state is used at once, with its citation, and that a Data owner or Data scientist certifies or rejects it on the app's **Documents** page or with `hops ontology documents certify` and `reject`.
With `ui` in `ontology.yaml`, tell them that the app's own text is in that language, that text from its server, the chat's answers and the data stay as they are, and, when `<slug>-translate` failed, that the app shows English until it runs again ([The UI language](app-sources.md#the-ui-language)).
Tell them that a Data owner adds files for indexing later in the app's **Data** view, and that the **Terms** page's **Compact** list certifies or removes many Terms at once, as `hops ontology terms certify` and `remove` do.
