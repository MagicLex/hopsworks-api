"""The TRIALS column of `hops model runs`: a run's grid, finished over total."""

from hopsworks.cli.commands.model import _trials


def test_trials_counts_the_finished_ones_of_the_grid():
    run = {
        "trials": [
            {"params": {"C": 0.1}, "status": "finished"},
            {"params": {"C": 1.0}, "status": "finished"},
            {"params": {"C": 10.0}, "status": "failed: ValueError"},
            {"params": {"C": 100.0}, "status": "stopped"},
        ]
    }
    assert _trials(run) == "2/4"


def test_a_run_without_a_grid_shows_a_dash():
    assert _trials({}) == "-"
    assert _trials({"trials": []}) == "-"
    assert _trials({"trials": "not a list"}) == "-"


def test_an_entry_that_is_not_an_object_counts_as_not_finished():
    assert _trials({"trials": ["x", {"status": "finished"}]}) == "1/2"
