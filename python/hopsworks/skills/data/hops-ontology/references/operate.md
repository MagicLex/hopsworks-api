# Operating an ontology system

## Restore an earlier generation

The history keeps earlier generations of the graph: the last five, every one younger than an hour, and the last of each of the previous seven days.
A job deletes the directories of the others.
A Data owner lists the generations still there and publishes one of them again as the newest, after a bad reset for example:

```bash
hops ontology history <slug>                     # newest first: checkpoint id, generation, state, when it was accepted, what it was restored from
hops ontology restore <slug> <checkpoint id>     # publish that generation again as the newest; the app serves it when the command returns
```

- A restore adds a generation and deletes nothing: the generation it replaces stays in the history and can be restored in turn.
- It is refused while one of the system's jobs runs (HTTP 423): run it again once the job has ended.
- The vectors are rebuilt for the restored generation in the background, and until then a search can miss objects the restore brought back.
- Retention is not a backup: every generation is in the system's directory, and the store has only the HopsFS backup the deployment makes of a project's files, if any.
- A copy of an accepted checkpoint directory is a complete backup.
  The history keeps the row of every generation it accepted after its directory is deleted, so a copy put back into `relate/graph/` of the system's directory under its own name, `checkpoint-<id>`, is restored by its id with `hops ontology restore <slug> <id>`.
  It is checked against the digest the history recorded before anything changes.

## When it does not answer

- **409 not compiled:** run `hops job run <slug>-compile --wait`, then `hops job run <slug>-embed --wait`.
- **No source ingested:** `hops job run <slug>-ingest --wait`; its log says which source failed, and why its sources stage stopped (a catalog Trino has not loaded yet, a catalog a Data scientist may not create, a changed key of a mount).
- **The semantic project serves no build:** `hops semantic builds <semantic project>` shows the builds and their issues; in `PINNED` a Data owner promotes one.
- **App not serving:** `hops app logs <slug>`, then `hops app start <slug>`.
- **An answer from stale terms:** an edit in the app reaches the vectors once it is saved; an object whose embedding failed is left out of searches until the app or `<slug>-embed` embeds it again.
- **A stale graph:** an edit in the app is in the accepted checkpoint once it is saved, and a job's work once the job publishes it; the project's copy follows when a job ends.
- **The app does not start, and its log says the system was built with an earlier layout:** delete the system and build it again ([Build one](../SKILL.md#build-one)).
- **A documents run failed:** its run report, `documents/runs/<time>-<execution id>.json` in the system's directory, lists each failed file with its error, and `refused` when the vision model does not read images, which `llm.vision_model` fixes.
- **The app shows English, though `ontology.yaml` names another UI language:** `hops job logs <slug>-translate` says why its last run failed; once fixed, `hops job run <slug>-translate --wait`, then `hops app stop <slug>` and `hops app start <slug>`.
- **The app or a job does not start with the embedding model on CPU:** its log names the fix: torch missing from its environment's image (choose `deployment` or `gateway` for the embedding model), a model version not in the Model Registry, or the `embedding.dimension` to set.

## Delete

`hops factory system delete <slug> --assets` deletes what `system.yaml` says the system created, after listing it:

- the documents feature groups `documents.writes` records;
- the app and its tables, the jobs, `<slug>-translate` among them, and the entity resolution groups (only those whose description says `ontology system <slug>; term <term id>` with this system's slug and that no other system's `system.yaml` names, so a system whose slug extends this one's, `sales-eu` for `sales`, keeps its own);
- the semantic project, by the id `system.yaml` records and only while the project of that name still has that id and root, and the definitions members wrote under its root, which the delete lists before it asks; an adopted project, recorded `created: false`, is kept;
- the Trino catalogs and the mounted feature groups the system created, never those it found, and a deleted catalog's connection secret when it is among the caller's secrets (else the delete says whose it is);
- the time spine when the system created it and no other semantic project is left;
- a cloned `ontology-<commit>` environment when no other system names it and no job, app or deployment runs in it (never `python-agent-pipeline` or `python-feature-pipeline`);
- the system's directory with the graph store and the vectors store in it, `Resources/<slug>`, and `Resources/ontology/<slug>`, the project's copy of the graph and the semantic project's root; of all three, the root of a semantic project that is still registered stays with the directories that lead to it, such as an adopted one or one a member created again under it, and a directory inside such a root stays whole, such as `Resources/<slug>` while a dbt project is rooted at `Resources`.

When the system's directory keeps such a root, its `system.yaml` stays until the registry entry is removed, so a delete that stops there can be run again.
A directory that holds the system's code directory or another registered system's code stays whole, and so does one that overlaps a pipeline input; whatever another system's `system.yaml` names is kept.
While the `system.yaml` of another registered system cannot be read, the delete keeps what that system could use (feature groups, feature views, data sources, mounts, catalogs, the time spine, a shared environment, the semantic project and the directories the pipelines write), keeps the repository, the code directory and the registry entry, and exits 1; run it again once that `system.yaml` can be read.
A system of a clone of the factory is deleted the same way.
The data sources and the example's tables are kept, and so are the shared models and deployments while another system names them; they go with the last one only when their description names it.
