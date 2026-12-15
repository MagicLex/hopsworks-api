# Documents of an ontology system

Part of [hops-ontology](../SKILL.md#build-one): the `documents` entries of `ontology.yaml`, what the `<slug>-documents` job reads from them, and where the build covers them.

Documents are entries of project directories or files, each with what it is: a `glossary` (terms, definitions, synonyms, acronyms, a data dictionary's descriptions of tables and columns), a `guide` (a how-to or handbook: processes, their steps, roles and systems, business rules), both, or `other`, alone, a file that is only indexed for search: its passages are searched and cited, and nothing is extracted from it.
Every file an entry covers is indexed for search, and the Data owners and Data scientists of the project search and read its passages.
The factory's form picks the files and directories in a file browser, each with its kind, which **Classify** guesses with Platform Intelligence, or none, and a directory with or without its subdirectories (`recursive: false`) and with patterns, which **Which files** makes from words; it counts the files and passages and warns above 200 files or 5,000 passages.
An item left without a kind becomes an entry with `kinds: [auto]`, which the app classifies from its files' text on the system's first documents run and keeps; the owner changes a document's kinds in the app's **Data > Documents**.
A Data owner adds files for indexing later in the app's **Data** view, which writes the entries into `ontology.yaml` and starts the documents job, creating it from the ingest job when the system has none.
A Data owner removes indexed files there too: the app drops a file's own entry and leaves the file out of every other entry with an `exclude` pattern, which it also lists under the entry's `removed`; adding the file again in the app takes back only the patterns `removed` lists.
An entry a Data owner other than the system's owner adds names them in `added_by`, and the documents job reads of it only what their own HopsFS user may read at each run.
Keep an entry's `exclude`, `removed` and `added_by` as they are when you change it by hand.
The `<slug>-documents` job reads PDF (the text layer), DOCX, XLSX, PPTX, Markdown and text into passages of at most 1,000 characters, replaces personal identifiers in them, and embeds them into `<slug_>_passages`; later runs read only new or changed files and the files of an entry whose language or role addresses changed, and a deleted file loses its passages and statements.
It then extracts what each document states into the graph, each statement with its citation, `extracted` until a member certifies or rejects it, and starts compile when that changed a term or a description.
A term is the organisation's own vocabulary: the job makes no term of a code value or a code list's label (kept as a code of the term the list names), a table or column name, an abbreviation by itself (an acronym, and a synonym of the term it expands to), a word defined only by its translation, or an everyday word such as project, whose definition goes to the term it names, which stays under **Terms from data**.
What a document states is kept in the document's language; the descriptions compile generates are written in the system's language, `language` at the top level of `ontology.yaml` (such as `sv`), else the language most of the documents' passages are in.
A PDF page without text is skipped unless the entry has `scan: true` or a member asks for a scan, and then read once by `llm.vision_model`, one model call a page.
Files in SharePoint, Google Drive or an object store are read from the project directory their sync or files ingestion copies them into.
In `python-agent-pipeline` and the terminals, `pdftotext -l 2 <file>.pdf - | head -c 4000` reads a PDF's first pages from bash, for example to classify a document before adding it.
The build estimates from the files' sizes how long the first run embeds, at the job's own rates, which on CPU make a large document set want the CPU deployment or the gateway's embedding model; the passages of every system share the cluster's OpenSearch, whose memory bounds a large set ([the README](auto_ontology/documents.md#documents): the estimate, the run report, large document sets).

```yaml
language: sv                                 # optional: the system's language; from the documents when absent
documents:
  - path: Resources/handbooks                # a directory, with its subdirectories, or one file
    kinds: [glossary, guide]                 # required: [auto], alone, for the app to classify on its first run
    scan: false                              # read PDF pages without text with llm.vision_model
    include: ["*.pdf", "*.docx"]             # optional, as are exclude and language
    role_addresses: [planering]              # optional: words of role e-mail addresses to keep
    # removed: [old_returns.pdf]             # written by the app's Remove, beside the same pattern in exclude
    # added_by: curator                      # written by the app for an entry a member other than the owner added
  - path: Resources/notices
    kinds: [other]                           # only indexed for search
    recursive: false                         # its own files, none of its subdirectories
llm: {mode: gateway, model: hopsable-anthropic/claude-sonnet-5-5, vision_model: null}   # null scans with the LLM itself
```
