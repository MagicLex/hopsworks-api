# Confluence sync: the SDK call and what a run copies

The data source, its commands and the access it gives are in SKILL.md, "Mirror Confluence spaces into a feature group".

```python
confluence = fs.get_data_source("eng_wiki").storage_connector
job = confluence.sync(spaces=["ENG"], include_attachments=False, schedule="daily")
pages = fs.get_feature_group("eng_wiki_pages", version=1)
```

The copy is a mirror of what the token can read: each run lists every page of the spaces, copies new and changed pages, and removes pages deleted, archived, restricted away from the token or moved out of the spaces.
A run that cannot list a space fails and removes nothing, so a space the token lost keeps its last copy until it is taken out of the job.
A label-only or attachment-only change does not change a page's version, so it arrives with the next full fetch, which an incremental run does on its own every 7 days (`--full-refresh-days`, SDK `full_refresh_days`); `--full-load` fetches every page on every run.
The feature group and attachments path of a sync job cannot change; sync into a new feature group instead.
