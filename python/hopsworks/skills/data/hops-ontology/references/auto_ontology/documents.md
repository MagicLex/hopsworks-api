# Building an ontology system: documents

Part of [the build](README.md), which says how a phase starts and ends; the variables of [Before the first phase](README.md#before-the-first-phase) are set.

## documents

Without `requirements.documents` there is nothing to do: set the phase `skipped`.
A system that gains documents later runs this phase then, or gets them from the app's **Data** view, where a Data owner adds files for indexing: the app writes their entries into `ontology.yaml`, creates the documents job from the ingest job's configuration when the system has none, schedules it half an hour after ingest, also across midnight for a daily or weekly ingest (23:45 gives 00:15 the next day), records it in `system.yaml`, and starts it; a cadence it cannot follow is a setup error the app shows, and the job is then created without a schedule.

The `<slug>-documents` job reads the files of `ontology.yaml`'s `documents` entries through the dataset API, as the member who runs it:

- **Which files.** An entry is a directory, read with its subdirectories unless it says `recursive: false`, and then only the files directly in it, or one file; `include` and `exclude` are shell patterns matched against a file's path below the entry's directory, where `*` also matches `/`, and a file two entries cover belongs to the one with the longer path.
  A Data owner's **Remove** in the app drops a removed file's own entry and leaves the file out of every other entry that selects it with an `exclude` pattern that matches it alone, which it also lists under the entry's `removed`.
  Adding the file again in the app's **Data** view takes back only the patterns `removed` lists, and only for a file an added entry selects; an `exclude` pattern a person wrote stays.
  The system's owner alone deletes a document's file from the project, with **Delete files** in the app or `hops ontology documents delete <slug> <document>...`: the request is a row of the `document_requests` table, the next run deletes the file as the owner, and of what was extracted from it only what the request names goes with it, `passages` (`--passages`: its passages, page ledger and row) and `statements` (`--statements`: what it states in the graph, as for a removed file); `--all` is both, and neither leaves the file's content in the system, listed as `deleted` with what is `kept`, until a later request takes it.
  The deletion drops the file's own entry from `ontology.yaml` and leaves a directory's entry as it is; a file a later run finds at the path cancels the request and is read as any other, in place of what was kept.
  A Data owner other than the system's owner chooses in the app only what their own HopsFS user may read, which the app asks Hopsworks (`POST /project/{id}/factories/files/access`, ACL entries included), and an entry they add names them in `added_by`: the job, which reads as the owner, reads of it at each run only what they may read then, so a file they may no longer read leaves the index, also when another entry over a directory above it lists it, and while Hopsworks cannot say, the entry is not read, keeps its documents and fails the run.
  Keep `added_by` as it is; an entry the owner adds again in the app has none.
  It reads PDF (each page's text layer), DOCX (headings, paragraphs, lists and tables; not headers, footers or text boxes), XLSX (each sheet a table under its first non-empty row), PPTX (each slide's text frames and tables in order, under the slide's number and title, then its speaker notes; not charts, pictures or SmartArt), Markdown and plain text (`.pdf`, `.docx`, `.xlsx`, `.pptx`, `.md`, `.markdown`, `.txt`), and leaves out every other file.
- **Entries the app classifies.** An entry with `kinds: [auto]`, which the build writes for an item the member left without a kind, is classified by the first run from the beginning of its files' text, before they are read, and the result is stored: later runs read the entry by those kinds, and its owner changes a document's kinds in the app's **Data > Documents** or with `hops ontology documents kinds`.
  A file over 64 MB (refused before it is downloaded, or as soon as its download passes the limit), an encrypted PDF or one its parser cannot read is that document's error.
- **What changed.** A later run reads only a new or changed file, by its size and modification time, or by the content hash of the index feature group that a files ingestion or a SharePoint sync keeps for its directory, and a file whose entry's `language` or `role_addresses` changed; a file gone from every entry, or a file an entry names that was deleted, loses its passages and its statements, every indexed file too when no entry is left.
  The app asks for a run each time it changes the entries, counted in the `documents.runs` row of its `configurations` table with whether a run is open and who holds it, and starts one unless a run is open to read them; of two requests at once only the one that claims the start submits an execution, a failed start is given back to the next request, and a claim whose execution never appears is taken over after two minutes.
  When a run is done the job reads `ontology.yaml` again as HopsFS holds it then and, when a run was asked for during the run or its `documents` entries changed, such as by a removal in the app or an edit by hand, runs again with them in the same execution, at most four runs, each writing its report, the second as `<UTC time>-<execution id>-2.json`, and after the fourth starts the job again, exiting 1 when it could not, as when the job is no longer in the project, unless another request claimed the start of the next run; else the run closes, and a run asked for after that starts a new execution at once, even while Hopsworks still shows this one running.
  When `ontology.yaml` cannot be read again, three tries five seconds apart, the run stays open and the job exits 1, and the next request, finding no execution running, starts a run that reads the change.
- **Passages.** Each file is split along its headings, paragraphs and tables into passages of at most 1,000 characters, within one PDF page or sheet, a table's rows with its header row repeated.
  Before a passage is stored, e-mail addresses of persons, phone numbers with a country code and Swedish mobile numbers, Swedish personal and coordination numbers, US social security numbers, payment card numbers and IBANs are replaced by `[<kind>]`; an address that names a function, such as `registrator@` or `info@`, is kept, and an entry's `role_addresses`, such as `[planering, lager]`, adds words such an address may be made of, compared without case and with å, ä and ö as a, a and o; names and street addresses are not found.
  A change of an entry's `role_addresses` or `language` reads its files again on the next run: their passages are redacted again, embedded again where their text changed, and extracted again; a scanned page keeps an address replaced until it is scanned again.
  The passages are embedded with the system's embedding model and written into the online feature group `<slug_>_passages`, version 1, with an embedding index of the system's dimension, beside `<slug_>_documents`, one row per file, and `<slug_>_document_pages`, one row per page without text; a long slug is cut as the entity groups' is, and the job records the three names under `documents.writes` in `system.yaml`.
- **Pages without text.** A PDF page with fewer than 40 characters of text that draws an image, such as a scan, is recorded as skipped.
  With `scan: true` on its entry, the job renders it and the vision model, `llm.vision_model` or else `llm`'s model on the LLM's endpoint, transcribes it: one model call a page, about 2,600 input tokens and 10 to 14 s, at most 200 pages a run (`--scan-pages`), the rest on the next run.
  A page scanned once is never sent again while its content is unchanged, also when the file changes elsewhere; a failed page is tried again by the next run, three times in all; turning `scan` off keeps what was scanned.
  A member asks for a scan of one document from the app's **Documents** page or with `hops ontology documents scan <slug> <document>`, which the next run does.
- **What the documents state.** Then the job extracts, by each document's kinds, what it states into the graph, with the strong model (`llm`): from a glossary, terms with their definitions and synonyms, acronyms, and from a data dictionary, read in code with no model call, the descriptions of the system's tables and columns; from a guide, processes with their steps, the roles that perform them and the systems they use, and business rules; from either, the terms' `IS_A`, `PART_OF` and named `RELATED_TO` relationships.
  A relation makes no term: it is kept only when each end is a term of the ontology or one a document defines, and is counted under `relation:` and its end's reason otherwise, such as `relation: a term no document defines`.
  Each statement carries a citation, its passage and the quote, and is `extracted` until a member certifies or rejects it; a document is extracted again only when its content, its scanned pages or its kinds change, or when an upgrade of the app changed what it extracts.
  What the new rules no longer state then goes if it is still `extracted`; what a member certified, rejected or edited stays.
  A document whose kind is `other` is only indexed for search: its passages are searched and cited, nothing is extracted from it, and its passages do not count towards the system's language.
  The chat answers from the statements at once ([verify](compile-verify.md#verify)).
- **What is a term.** A term is a word of the organisation's own vocabulary that a document defines.
  Decided in code: a name of one or two characters is never a term; a row of a code list or an enumeration that says no more than its label is a code value, kept as a code of the term the list's heading or sheet names and left out when it names none; a table's or a column's name is the data dictionary's business, and so are a name that holds one (in backticks, with an underscore, or as `table.column`), a term whose defining sentence begins with one, and a table whose rows name the system's columns as `table.column`, which describes those columns; an abbreviation by itself is an acronym, and a synonym of the term its expansion names; a definition that only repeats the term's name, a synonym, a translation or its abbreviation in brackets is no definition, and such a term only adds its synonyms to a term it names; a column's name is no code of a term, nor is the term's own abbreviation when it has a definition.
  Judged by the model: a word any reader of business text understands, such as project or key, makes no new term, and neither does a label of the document's own notation, a value listed inside a sentence, or a phrase that describes a column or a quantity.
  A term's definition is the document's whole sentence that defines it, or an entry's text without its name; the extraction asks the model with temperature 0 and a fixed seed where it accepts them, which narrows the differences between runs without removing them.
  When it names a term the ontology already has, by name, synonym or a translation the document gives, that term gets the document's definition and stays under **Terms from data**.
  A match by meaning holds only when every word of one of the document's names for the term is a word of one of the ontology term's names, as Order line names Sales Order Line.
  Each term of a document that matches a term adds its own definition, and the term shows first the one a member certified, then the one that matched by name.
  The app's **Glossary** view holds the terms a document makes and those a member wrote, edited or certified, or whose addition from a document a member certified; every other term compile made for a table stays under **Terms from data**, whatever a document adds to it.
  A document extracted again states its terms afresh: the terms an older extraction made do not keep themselves.
  The report counts what was not made a term by its reason under `extraction.refused` (`code value`, `identifier`, `abbreviation`, `no definition`, `generic word`), with `extraction.refused_examples`.
- **Language.** What a document states is kept in the document's language and in its own words, the language its entry's `language` names or else the one most of its text is in.
  The descriptions compile generates are written in the system's language: `language` at the top level of `ontology.yaml`, an ISO 639-1 code, else the language most of the glossary and guide passages are in, which the first documents run records once and reports as `extraction.language`.
  The names of the terms compile makes for tables, and the semantic project's metric descriptions, are not translated.
- **Its leases.** The reading and the embedding hold a lease of their own, so a documents run started while another runs fails at once; the extraction takes the ontology's writer, as compile does, and waits up to 15 minutes for a job that holds it.
- **Compile.** When the extraction changed what compile reads, a term, a description or a synonym, and semantic compilation is on, the job starts `<slug>-compile` as it ends, so the semantic project takes the documents' descriptions; its report's `compile` says `started`, `already active` (a compile run waiting for the writer compiles what the documents published), `not needed`, `switched off`, or `not started: <why>`.

1. **The job.** Create `<slug>-documents` with the sources phase's block, its list of names `["documents"]`, and schedule it by `requirements.ingest_cadence`, half an hour after ingest:

   | Cadence | `<slug>-documents` |
   | --- | --- |
   | `daily` | `0 30 2 * * ?` |
   | `weekly` | `0 30 2 ? * MON` |
   | `on_demand` | no schedule |

2. **Wait for compile.** The compile run that ingest started must end first (`hops job history $SLUG-compile` shows it): the extraction matches each document's terms with the terms compile wrote, and takes the ontology's writer, which a running compile holds.
3. **The first run.** Say how long it will take, from the estimate `reqs` recorded, then run it and read its run report, which the job writes to `documents/runs/<UTC time>-<execution id>.json` in this directory, with `embed_estimate`, the passages it embedded and how long that took at the same rates (`measured_seconds`), beside what it extracted and whether it started compile:

   ```python
   import json
   from pathlib import Path

   import hopsworks

   SLUG = "<slug>"
   job = hopsworks.login().get_job_api().get_job(f"{SLUG}-documents")
   execution = job.run(await_termination=True)
   reports = sorted(Path("documents/runs").glob(f"*-{execution.id}.json"))
   if not reports:
       _, err = execution.download_logs()
       raise SystemExit(f"{execution.final_status}, no run report:\n{open(err).read()[-3000:]}")
   report = json.loads(reports[-1].read_text())
   for failure in report["failures"] + (report.get("extraction") or {}).get("failed", []):
       print("FAILED", failure["path"], failure["error"])
   if report["refused"]:
       print("REFUSED", report["refused"])
   print(execution.final_status, reports[-1].name, {k: v for k, v in report.items() if k not in ("failures", "changed")})
   ```

   A run fails when a document failed to be read or extracted, an entry could not be listed, or the vision model was refused; the job still writes the passages of every other document.
   A failed document's error says why, such as a file over 64 MB or an encrypted PDF: a file the parser cannot read is read again once it changes, and one that could not be downloaded, embedded or written is tried again by the next run.
   A refusal is `pages without text are not scanned: this model does not read images (<the provider's answer>). Set llm.vision_model in ontology.yaml to a model that reads images (now <model>).`: tell the user to set **Vision model, for scanned pages** in the factory to a model on the LLM's endpoint that reads images, such as `openai/gpt-5.4` on the gateway, or to turn the entry's scan off; the pages stay skipped until then, and a run after the change scans only them.
   `hops job run <slug>-documents --wait --args "--config <SYSTEM_DIR>/ontology.yaml --scan <path>"` scans one document's pages whatever its entry says.
   The extraction makes one model call per section of up to 6,000 characters, at most 200 a run (`--extract-calls`), and leaves the documents past that, listed in `extraction.waiting`, for the next run.
4. **Check.** The run's final status is `SUCCEEDED`; its report has no `failures`, no `refused` and no `extraction.failed`; `extraction.documents` counts the documents that were read; and `documents.writes` in `system.yaml` names `<slug_>_documents`, `<slug_>_passages` and `<slug_>_document_pages` at version 1.
   Each failure, or the refusal, sets the phase `unmet` with its words.
   `compile` in the report decides what the compile phase waits for.

Record, besides `writes`, which the job keeps in the same block, and the job in `features.pipelines`:

```yaml
features:
  pipelines:
    - {name: documents, job: {name: <slug>-documents, schedule: "0 30 2 * * ?", creator: <username>}}
documents: {status: met, files: <documents>, read: <read>, passages: <passages_written>, pages_skipped: <n>, pages_scanned: <n>, embed_estimate: {passages: <n>, seconds: <n>, measured_seconds: <n>}, extracted: <extraction.documents>, calls: <extraction.calls>, items: <extraction.items>, compile: <compile>, seconds: <sum of seconds>, report: documents/runs/<name>.json}
```

### Large document sets

- **OpenSearch's memory, not the job, bounds them.** The passages are rows of an embedding index in the cluster's OpenSearch, which every project's indexes share: 100,000 passages of 768 dimensions take about 1 GB of its disk and 290 MB of its k-NN memory.
  On OpenSearch's default memory, 4000Mi, a load of 100,000 such passages was stopped at about 34,000 as OpenSearch neared its limit, and OpenSearch keeps that memory until it restarts.
  The job cannot see or change how much is left: before a first run of more than about 30,000 passages, ask a cluster administrator to give OpenSearch more memory.
- **The first run of a large document set takes tens of minutes.** At a passage per 720 bytes, a megabyte of Markdown is about 1,400 passages, which the job embeds on CPU in about a quarter of an hour before the extraction begins, and the extraction holds the ontology's writer for as long as its model calls take: a compile or a reset started meanwhile waits up to 15 minutes before it fails, and the app refuses an edit after 10 seconds.
  The data dictionary's sections are read in code, so its size adds no model call.
- **Who reads passages and quotes.** Data owners and Data scientists search `<slug_>_passages` and see each statement's quote and place in the app and in `hops ontology documents items`; a Feature store restricted member searches it only once the feature group is granted to them, and an Observer never.
  Observers and Feature store restricted members see each statement with its document and a link to the file, and no quote; the project's copy of the graph holds the statements without their quotes and passages.
  A chat answer cites passages to whoever asks, a Data owner or a Data scientist, since the chat searches as the member who runs the app, and a turn's stored citations are read back by the member who asked it alone.
