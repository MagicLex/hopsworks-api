# The parameter grid of a sweep

The code of "A grid per candidate" (hops-train, "Runs and sweeps"). Copy it whole into the program
that splits. Write two functions beside it: `build(family, params)` returns one scikit-learn
`Pipeline` (the preprocessing, then that family's estimator made with `params`; it creates only
that family's estimator), and `score_val(model, X, y)` returns the sweep's metric. A
program or a notebook defines these functions at the top level: the pool runs them by name.

```python
import multiprocessing, os, time
from pathlib import Path
from sklearn.model_selection import ParameterGrid

GRIDS = {  # family: settings of its main parameters, at most 8 each (a classification)
    "logistic_regression": {"C": [0.01, 0.1, 1.0, 10.0]},
    "random_forest": {"n_estimators": [100, 300], "max_depth": [None, 8, 16]},
    "gradient_boosting": {"learning_rate": [0.03, 0.1], "max_depth": [2, 3, 5]},
}
# A regression: ridge {"alpha": [0.1, 1.0, 10.0, 100.0]}, then the same random_forest and
# gradient_boosting settings on their regressors.
SWEEP_START, TRIALS_S, REFITS_S = time.monotonic(), 480, 600

def limits():
    cores, memory = float(os.cpu_count() or 1), None
    try:
        rel = Path("/proc/self/cgroup").read_text().split("::", 1)[1].strip().lstrip("/")
    except (OSError, IndexError):
        rel = ""
    d = Path("/sys/fs/cgroup") / rel
    for c in (d, *d.parents):
        if not str(c).startswith("/sys/fs/cgroup"):
            break
        try:
            quota, period = (c / "cpu.max").read_text().split()
            if quota != "max":
                cores = min(cores, int(quota) / int(period))
        except (OSError, ValueError):
            pass
        try:
            m = (c / "memory.max").read_text().strip()
            if m != "max":
                memory = min(memory or int(m), int(m))
        except (OSError, ValueError):
            pass
    try:  # a cgroup v1 node
        quota = int(Path("/sys/fs/cgroup/cpu/cpu.cfs_quota_us").read_text())
        if quota > 0:
            period = int(Path("/sys/fs/cgroup/cpu/cpu.cfs_period_us").read_text())
            cores = min(cores, quota / period)
        m = int(Path("/sys/fs/cgroup/memory/memory.limit_in_bytes").read_text())
        if m < 1 << 60:
            memory = min(memory or m, m)
    except (OSError, ValueError):
        pass
    return cores, memory

def workers(frame_bytes):
    cores, memory = limits()
    n = max(1, int(cores) - 1)
    if memory:
        n = min(n, max(1, memory // (3 * max(frame_bytes, 1))))
    return n

# build(family, params) and score_val(model, X, y): written beside this block (above).
def trial(job):
    family, params = job
    started = time.monotonic()
    try:
        model = build(family, params).fit(X_train, y_train)
        score = {f"val_{metric}": score_val(model, X_val, y_val)}
        return family, params, score, "finished", round(time.monotonic() - started, 2)
    except Exception as e:
        return family, params, {}, f"failed: {e}"[:200], round(time.monotonic() - started, 2)

def refit(job):
    family, params = job
    return family, build(family, params).fit(X_train, y_train)

def run_pool(fn, jobs, n, until):
    """Results of fn over jobs, None for each one not done by `until`; stops the rest."""
    out = [None] * len(jobs)
    pool = multiprocessing.get_context("fork").Pool(n)
    try:
        pending = [pool.apply_async(fn, (job,)) for job in jobs]
        for i, r in enumerate(pending):
            try:
                out[i] = r.get(timeout=max(0.0, until - time.monotonic()))
            except multiprocessing.TimeoutError:
                break
        for i, r in enumerate(pending):  # ended while an earlier one ran on
            if out[i] is None and r.ready():
                out[i] = r.get()
    finally:
        pool.terminate()
        pool.join()
    return out

n = workers(int(X_train.memory_usage(deep=True).sum()))
print(f"[sweep] workers {n}")
jobs = [(f, p) for f in GRIDS for p in ParameterGrid(GRIDS[f])]
trials = {f: [] for f in GRIDS}
for (f, p), r in zip(jobs, run_pool(trial, jobs, n, SWEEP_START + TRIALS_S)):
    _, _, m, status, seconds = r or (f, p, {}, "stopped", 0)
    trials[f].append({"params": p, "metrics": m, "status": status, "seconds": seconds})
key = f"val_{metric}"
chosen = {}
for f, ts in trials.items():
    ok = [t for t in ts if t["status"] == "finished"]
    if ok:
        best = (max if goal == "max" else min)(ok, key=lambda t: t["metrics"][key])
        best["chosen"] = True
        chosen[f] = best["params"]
models = {r[0]: r[1] for r in run_pool(refit, list(chosen.items()), n, SWEEP_START + REFITS_S) if r}
```

Then per family in `models`: score the model on test, and register it as hops-train "Runs and
sweeps" says, with the chosen trial's params as the run's `params` and `"trials": trials[family]`
in `run.json`. Params values are JSON scalars (`None` stays `null`). A family with no finished
trial, or whose refit was stopped, registers nothing, and the report names why.
