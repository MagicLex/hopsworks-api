"""The parameter grid hops-train gives agents to copy (references/grid.md), run as written."""

import json
import re
import sys
import textwrap
import types
from pathlib import Path

import hopsworks
import pandas as pd
import pytest


sklearn = pytest.importorskip("sklearn")

from sklearn.datasets import make_classification  # noqa: E402
from sklearn.ensemble import (  # noqa: E402
    HistGradientBoostingClassifier,
    RandomForestClassifier,
)
from sklearn.linear_model import LogisticRegression  # noqa: E402
from sklearn.metrics import f1_score  # noqa: E402
from sklearn.model_selection import train_test_split  # noqa: E402
from sklearn.pipeline import Pipeline  # noqa: E402
from sklearn.preprocessing import StandardScaler  # noqa: E402


SKILL = Path(hopsworks.__file__).parent / "skills/ml/hops-train/references/grid.md"


def grid_code():
    blocks = re.findall(r"```python\n(.*?)```", SKILL.read_text(), flags=re.S)
    return textwrap.dedent(next(b for b in blocks if "def run_pool" in b))


def build(family, params):
    make = {
        "logistic_regression": lambda: LogisticRegression(max_iter=500, **params),
        "random_forest": lambda: RandomForestClassifier(
            n_jobs=1, random_state=0, **params
        ),
        "gradient_boosting": lambda: HistGradientBoostingClassifier(
            random_state=0, **params
        ),
    }[family]
    return Pipeline([("scale", StandardScaler()), ("model", make())])


def run_grid(rows, budget=None):
    X, y = make_classification(n_samples=rows, n_features=8, random_state=0)
    X = pd.DataFrame(X, columns=[f"f{i}" for i in range(8)])
    y = pd.Series(y)
    X_train, X_val, y_train, y_val = train_test_split(
        X, y, test_size=0.3, random_state=0
    )
    names = {
        "X_train": X_train,
        "y_train": y_train,
        "X_val": X_val,
        "y_val": y_val,
        "metric": "macro_f1",
        "goal": "max",
        "build": build,
        "score_val": lambda m, X_, y_: f1_score(y_, m.predict(X_), average="macro"),
    }
    code = grid_code()
    if budget is not None:
        code = code.replace(
            "time.monotonic(), 480, 600", f"time.monotonic(), {budget[0]}, {budget[1]}"
        )
        assert f"{budget[0]}, {budget[1]}" in code
    # The pool pickles trial() by its module: a program or a notebook defines it in __main__,
    # here it lives in a module of its own.
    module = types.ModuleType("skill_grid_under_test")
    module.__dict__.update(names)
    sys.modules[module.__name__] = module
    exec(compile(code, str(SKILL), "exec"), module.__dict__)
    return module.__dict__


def test_every_setting_is_a_trial_and_the_best_per_family_is_refit():
    names = run_grid(600)
    trials = names["trials"]
    assert {f: len(t) for f, t in trials.items()} == {
        "logistic_regression": 4,
        "random_forest": 6,
        "gradient_boosting": 6,
    }
    assert sum(len(t) for t in trials.values()) <= 24
    for family, ts in trials.items():
        assert all(t["status"] == "finished" for t in ts), family
        chosen = [t for t in ts if t.get("chosen")]
        assert len(chosen) == 1, family
        assert chosen[0]["metrics"]["val_macro_f1"] == max(
            t["metrics"]["val_macro_f1"] for t in ts
        )
    assert sorted(names["models"]) == sorted(trials)
    assert all(hasattr(m, "predict_proba") for m in names["models"].values())
    # run.json holds the trials as written: JSON scalars only.
    assert json.loads(json.dumps(trials)) == trials


def test_the_pool_leaves_a_core_and_fits_the_memory_limit():
    workers = run_grid(200)["workers"]
    assert workers(1) >= 1
    # A frame larger than any memory limit never gets more workers than a small one.
    assert 1 <= workers(10**15) <= workers(1)


def test_trials_past_the_budget_are_stopped_and_named():
    names = run_grid(60000, budget=(0, 0))
    statuses = [t["status"] for ts in names["trials"].values() for t in ts]
    assert len(statuses) == 16
    assert "stopped" in statuses
    assert set(statuses) <= {"finished", "stopped"}
    assert set(names["models"]) <= set(names["chosen"])
