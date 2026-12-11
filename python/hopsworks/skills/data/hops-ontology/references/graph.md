# The ontology graph

A system's ontology is a relate graph store: a lineage of checkpoints, each a closed relate store with an empty write-ahead log, and a history in the app's tables that accepts one of them at a time as the next generation.
The app publishes each edit, and every job each of its steps, as a new `checkpoint-<id>` directory in `relate/graph/` of the system's directory.
A checkpoint never reuses an earlier name and is never written again: a HopsFS mount keeps the file sizes of a path it has read, so a store rewritten under the same path would read back corrupt in a long-lived pod.
That directory also holds uploads that were never accepted and the generations kept after the head, so its newest entry is not the graph: `hops ontology checkpoint <slug>` names the accepted checkpoint.
It keeps the labels and relationship types of NVIDIA Auto-Ontology, whose store these tables were ported from, without its SQL statements, SQL attributes and predictive analyses, and adds `Metric` and `READS`, which mirror the system's semantic project.

## Query the ontology graph

The ontology is a [relate](https://github.com/relatedb/relate) graph store, queried with Cypher from any job, app, agent or terminal without the app.
The app publishes each edit and every job each of its steps as a new checkpoint, and a history in the app's tables accepts one generation at a time.
`relate/graph/` also holds uploads that were never accepted and older generations, so never take the newest directory there: `hops ontology checkpoint <slug>` names the accepted checkpoint.

- **The owner** reads the accepted checkpoint itself, in the system's directory, the `owner reads` path; it holds everything, sample values and rules included.
- **Every other member**, Observers included, reads the project's copy: the newest `checkpoint-<generation>-v<version>-<id>` in `Resources/ontology/<slug>/graph/` of the project, built from the accepted generation when a job ends and about 30 s after the app serves an edit, which leaves out what an Observer may not see.
  Only complete copies carry that name, and the names sort by generation, so the last one listed is the newest; `<version>` is the version of the rules the copy was built under, and each build removes older copies, copies of other versions and those an earlier system of the slug left.
  An Observer cannot mint the app's proxy token, so `hops ontology checkpoint <slug>` lists this directory with the Observer's own permissions and names the newest copy whose `publication.json` names it, its generation and the checkpoint it copies (`copy_path` in `--json`), without the owner's path or the head generation.

In the app, **Settings > Cypher** runs one read-only statement at a time, for up to 10 seconds and 1,000 rows, on the same stores: the owner on the generation the app serves or on the project's copy, every other member on the project's copy.
The `relate` CLI and the `relate-db` package are in `python-feature-pipeline`, `python-app-pipeline`, `python-agent-pipeline` and the terminal images; the terminals also carry relate's own skill for its CLI and Cypher dialect.

```bash
hops ontology checkpoint <slug>                                          # generation, publication time, and both paths
G=$(hops ontology checkpoint <slug> --json | python -c "import json, sys; print(json.load(sys.stdin)['owner_path'])")
# Every other member: G=$(ls -d /Projects/$HOPSWORKS_PROJECT_BACKING_NAME/Resources/ontology/<slug>/graph/checkpoint-* | tail -1)
relate --read-only -d $G --json "MATCH (t:Table)-[:REPRESENTS]->(term:Term) RETURN t.name AS table, term.name AS term, term.synonyms AS synonyms"
```

```python
import json
import subprocess

import relate

graph = json.loads(subprocess.run(["hops", "ontology", "checkpoint", "<slug>", "--json"], capture_output=True, text=True, check=True).stdout)
db = relate.connect(graph["owner_path"], read_only=True)  # loads the generation into memory once
for row in db.execute("MATCH (m:Metric)-[:READS]->(t:Table) RETURN m.name AS metric, m.origin AS origin, t.name AS reads"):
    print(row)
db.close()
```

- **Always `--read-only` / `read_only=True`.** A writable open writes a log into the checkpoint, which then no longer matches its `publication.json`, and the app and the jobs refuse it; nothing written there is ever accepted.
- **relate 1.5.0 refuses a checkpoint or a project copy that relate 1.4.0 wrote** until the app or a job has published the graph again; relate's message names a writable open as the repair, which is the open the bullet above forbids.
  Run `hops ontology checkpoint` again once the app serves on relate 1.5.0.
- **A read-only handle keeps the generation it loaded.** For a newer one, run `hops ontology checkpoint` again and open what it names; a checkpoint's directory is never reused, and an old one is deleted once it is past retention.
- Each checkpoint has `publication.json` beside the store: its generation, publication time, graph model and counts.
- The labels, properties and relationships, and more queries: the sections below.

## Which directory to read

| Reader | Directory | Holds |
| --- | --- | --- |
| The owner | `owner reads` of `hops ontology checkpoint <slug>` | everything below, and what the project's copy leaves out |
| Every other member, Observers included | the newest `checkpoint-<generation>-v<version>-<id>` in `Resources/ontology/<slug>/graph/` of the project (`members read`) | the labels, properties and relationship types below, and no relationship properties |

The project's copy is built from the accepted generation when a job ends and about 30 s after the app serves an edit, so for that long it can be the generation before.
Its names sort by generation and only complete copies carry them, so the last one listed is the newest; `<version>` is the version of the rules the copy was built under, and each build removes older copies, copies of other versions and those an earlier system of the slug left.
Its `CustomAnalysis` nodes are the analyses the app lists to an Observer: not rejected, with a SQL statement or a structured query.
Both kinds hold `publication.json` beside the store: the system, the generation, the publication time, the graph model (3) and the counts per label and relationship type.
A system's sources are feature groups (ontology.yaml schema version 2): `Database` is the feature store, `Schema` the data source a table is mounted from or `feature_groups` for those picked directly, `Table` a feature group and `Column` a feature.

## Nodes

Every node has an `id`; a property whose value is null is absent.

| Label | What it is | Properties in the project's copy |
| --- | --- | --- |
| `Database` | The feature store the system reads | `name`, `description`, `owner_id` |
| `Schema` | A data source the tables are mounted from, or `feature_groups` | `name`, `description`, `owner_id`, `source` (JSON: the `ontology.yaml` entry that selected it) |
| `Table` | A feature group | `name`, `description`, `description_certified`, `owner_id`, `table_type` |
| `Column` | A feature | `name`, `description`, `description_certified`, `data_type`, `ordinal_position`, `dimension` (the served build's group-by over it, such as `order__status`) |
| `Term` | A business term | `name`, `description`, `synonyms` (list), `name_certified`, `description_certified`, `owner_id`, `created`, `modified`, `created_by`, `modified_by` |
| `ColumnAttribute` | A term's property, held by a column | `name`, `description`, `datatype`, `source_column`, `term_name`, `table_id`, `certified`, and the four audit properties |
| `Metric` | A metric of the semantic project's served build | `name`, `label`, `description`, `type` (`simple`, `ratio`, `derived`, `cumulative`, `conversion`), `origin` (`generated`, `drafted` or `authored`) |
| `CustomAnalysis` | A suggested question, carried as a saved query of the semantic project | `name`, `description`, `origin`, `state`, `structured_query` |
| `Tag` | A label such as `PII` | `name`, and the four audit properties |
| `Acronym` | A glossary acronym | `name`, `description`, `created_at`, `updated_at` |

The owner's checkpoint also has:

- on `Column`, `sample_values`, `distinct_values`, `source_column` (the source's name for it), `format`, `is_unique`, `is_nullable` and `distinct_ratio`; on `Table`, `pk`, `is_junction_table`, `feature_group`, `feature_group_version`, `feature_group_id`, `feature_store` and `semantic_model`; on `Metric`, `build_id` and `fingerprint`; on `Term` and `ColumnAttribute`, `source`;
- the labels `Rule` (a tagging rule and its search), `Group` and `Account` (user groups and their members), `TermFamily` and `Zone`, and `Ontology`, the store's record of its schema and of the build the graph mirrors (`semantic_build`, `semantic_digest`);
- on every node and relationship, where the fact came from: `src` (such as `source_catalog`, `model`, `person` or `rule`), `src_ref`, `at` (when), `by` (who) and `gen` (the operation that first wrote it).
  The `Ontology` node, the store's record of its schema, is the exception and carries none of them.

## Relationships

| Type | From, to |
| --- | --- |
| `CONTAINS` | `Database` to `Schema`, `Schema` to `Table`, `Table` to `Column` |
| `FOREIGN_KEY` | `Column` to the `Column` it references |
| `REPRESENTS` | `Table` to the `Term` it holds rows of |
| `HAS_ATTRIBUTE` | `Column` to the `ColumnAttribute` it is an instance of |
| `SEMANTIC_FK` | `Column` to the `ColumnAttribute` on another table it refers to |
| `PROPERTY_OF` | `ColumnAttribute` to its `Term` |
| `READS` | `Metric` to each `Table` and `Column` it reads |
| `TAGGED` | `Term`, `Table`, `Column` or `ColumnAttribute` to a `Tag` |

The owner's checkpoint also has `APPLIES` (`Rule` to `Tag`), `HAS_MEMBER` (`Group` to `Account`), `MEMBER_OF` (`Term` to `TermFamily`), `NAMES` (`Column` to the `Term` whose entities it names, with its review state) and `ZONE_OF`, and relationship properties such as `TAGGED`'s `tagged_by`, `tagged` and `rule_id`, and `SEMANTIC_FK`'s `use_in_join_paths`.

## Queries

```cypher
// What the graph holds
MATCH (n) UNWIND labels(n) AS label RETURN label, count(*) AS n ORDER BY label;

// The tables behind a business term, matched on its name or a synonym
MATCH (t:Table)-[:REPRESENTS]->(term:Term)
WHERE toLower(term.name) = 'customer' OR 'customer' IN [s IN term.synonyms | toLower(s)]
RETURN t.name AS table, term.description AS meaning;

// The metrics of the semantic project that read a term's tables, and the group-bys over their columns
MATCH (:Term {name: 'Order'})<-[:REPRESENTS]-(t:Table)
OPTIONAL MATCH (m:Metric)-[:READS]->(t)
OPTIONAL MATCH (t)-[:CONTAINS]->(c:Column) WHERE c.dimension IS NOT NULL
RETURN t.name AS table, collect(DISTINCT m.name) AS metrics, collect(DISTINCT c.dimension) AS group_bys;

// How two tables join through declared foreign keys
MATCH (:Table {name: 'sales_orders'})-[:CONTAINS]->(c:Column)-[:FOREIGN_KEY]-(k:Column)<-[:CONTAINS]-(t:Table {name: 'sales_customers'})
RETURN c.name AS orders_column, k.name AS customers_column;

// Every column tagged PII, with its table
MATCH (t:Table)-[:CONTAINS]->(c:Column)-[:TAGGED]->(:Tag {name: 'PII'})
RETURN t.name AS table, c.name AS column;

// Tables with no term, leaving out those whose columns are all foreign keys
MATCH (t:Table)
WHERE NOT (t)-[:REPRESENTS]->(:Term)
  AND EXISTS { MATCH (t)-[:CONTAINS]->(c:Column) WHERE NOT (c)-[:FOREIGN_KEY]->(:Column) }
RETURN t.name AS table;
```

From the CLI, end each statement with `;` to run several at once, and add `--json` for rows a script can parse.
