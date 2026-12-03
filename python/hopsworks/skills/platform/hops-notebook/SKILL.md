---
name: hops-notebook
description: Use when writing or running a Jupyter notebook for the user, from outside JupyterLab. Input a notebook path and cells; output an .ipynb with its outputs, run on the user's own Jupyter kernel, that opens in their JupyterLab.
---

# Notebooks on the user's Jupyter kernel

`hops notebook` writes cells into an `.ipynb` in the project and runs them on the user's own
Jupyter server, the one JupyterLab in Hopsworks uses. The outputs are saved in the file, so the
notebook opens in JupyterLab as the run left it.

## Contract
- **Input:** the notebook's path in the project, in the user's Jupyter folder
  (`Users/<username>/<name>.ipynb`; `hops notebook start` prints the folder), and one cell at a time.
- **Output:** the `.ipynb` with every cell and its outputs; each `run` prints the cell's outputs.
- **Pre-condition:** none; `run` starts the Jupyter server when it is not running.

## Commands

```bash
hops notebook start                     # prints its Python environment and the folder, Users/<username>
hops notebook run Users/alice/churn.ipynb --code - <<'EOF'
import hopsworks
fs = hopsworks.login().get_feature_store()
EOF
hops notebook run Users/alice/churn.ipynb --markdown --code "## Churn by plan"
hops notebook run Users/alice/churn.ipynb --code "df = fs.get_feature_group('customers', version=1).read()"
hops notebook run Users/alice/churn.ipynb --cell 3 --code "..."   # replace cell 3 and run it again
hops notebook info Users/alice/churn.ipynb          # environment, kernel state, cells, run numbers, outputs
hops notebook info Users/alice/churn.ipynb --source # every cell's number, type, id and whole text
hops notebook update Users/alice/churn.ipynb <<'EOF'
[{"cell": 2, "markdown": "## Churn by plan"}, {"cell": 4, "code": "df.describe()"}]
EOF
hops notebook stop                      # stops the server and its kernels
hops notebook start --env <name>        # a not running server, in that environment (`hops env list`)
hops notebook start --shutdown-hours 8  # Hopsworks stops it 8 h after its start, not 1 h
```

- Several cells to change (wording, titles, emojis, a renamed column): read them with
  `info --source`, then one `update` with every edit, a JSON list on stdin through a quoted
  heredoc (`<<'EOF'`, so quotes, backticks and `$` stay as written; a newline in a text is `\n`).
  One read and one save of the notebook, no kernel; never one `run --cell` per cell, and never a
  download of the `.ipynb` parsed with Python. `update` runs nothing: a code cell it changed has
  no outputs until `run --cell N` runs it. A cell the user edited in Hopsable refuses the whole
  update.
- One kernel per notebook: variables carry over from cell to cell, and JupyterLab joins the same
  kernel when the user opens the notebook.
- A cell that raises exits 1 with the error after saving it; fix it with `--cell N`.
- A cell still running after `--timeout` (600 s) is interrupted. Long work belongs in a job
  (`hops-job`), with the notebook reading what the job wrote.
- Inside the kernel, `hopsworks.login()` takes no arguments: the server runs in the project.
- The kernel's packages are those of the server's Python environment, which `start` and `info`
  print. A missing package goes into that environment, a clone of a base one (`hops-environments`
  skill: `hops env clone`, `hops env install`), then `hops notebook start --env <clone>` after a
  `stop`. Never `pip install` in a cell: it is gone when the server restarts. `--env` refuses to
  replace a server running in another environment: stopping it ends the user's kernels, so ask first.
- Charts: `matplotlib` or `plotly`, one chart per cell; the figure is saved as the cell's output.
- Training, a sweep or a model in cells: **hops-train** is the contract ("In a notebook"). Every
  candidate is a run in the model registry and the chosen model is registered there; a notebook
  is never the only place a model or an experiment exists. A model trained elsewhere is loaded
  from the registry, never trained again.

## Rules
- Run each cell before writing the next, so a failure is fixed where it happens.
- A cell's output is what the user reads: fix the code behind a warning (a groupby over `pd.cut`
  or `pd.qcut` bins takes `observed=True`), never hide it with a filter.
- Never change a cell you did not write unless the user asks: the user may be editing the notebook
  in JupyterLab, and a save replaces the file.
- A markdown cell names what the next cells do, in a heading or one line: no intro paragraph, no
  recap of what the output already shows.
- Done when every `hops notebook run` exited 0: each prints `ran as In [n]` or the cell's error.
  A notebook from an earlier session: `hops notebook info` shows a `RUN` number on every code cell.
- Data from a data source is read through Hopsworks, never with a database driver (psycopg2,
  SQLAlchemy, pymysql) and a credential from a secret. Mount a query as an external feature group
  first (`hops fg create-external <fg> --connector <ds> --query "select ... limit 1000" --features "<name:type,...>" --no-statistics`, the
  query in the source's `schema.table`, not the `--database` name), then read it in a cell with
  `fs.get_feature_group("<fg>", 1).read()`. A SQL data source's own `read()` raises
  NotImplementedError outside Spark. When the mount fails, report its error; never fall back to a driver.
