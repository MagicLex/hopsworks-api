"""``hops agent init`` on an external feature group: the tool that reads through the Query Service."""

# ruff: noqa: F811 - a test names a fixture imported below
from __future__ import annotations

import json
import py_compile
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pandas as pd
import pytest

from tests.cli.test_agent_init import (  # noqa: F401 - fixtures
    _init,
    contacts,
    in_tmp,
    rest,
)


_COLUMNS = [
    ("id", "bigint"),
    ("source", "string"),
    ("visits", "double"),
    ("day", "timestamp"),
]


def _frame(rows):
    return pd.DataFrame(
        {
            "id": range(rows),
            "source": ["ads", "mail"] * (rows // 2),
            "visits": [1.0] * rows,
            "day": pd.Timestamp("2026-01-01"),
        }
    )


def _small():
    return pd.DataFrame(
        {
            "id": [1, 2, 3, 4, 5, 6],
            "source": ["ads", "ads", "mail", "mail", "mail", "seo"],
            "visits": [10.0, 20.0, 5.0, float("nan"), 15.0, 40.0],
            "day": pd.date_range("2026-01-01", periods=6),
        }
    )


def _external_fg(rows, name="traffic"):
    from hsfs.feature_group import ExternalFeatureGroup

    fg = mock.MagicMock(spec=ExternalFeatureGroup)
    fg.name, fg.version = name, 1
    fg.feature_store_id, fg.feature_store_name = 67, "demo_featurestore"
    fg.description = ""
    fg.features = [SimpleNamespace(name=n, type=t) for n, t in _COLUMNS]
    fg.primary_key = ["id"]
    fg.online_enabled = False
    fg.embedding_index = None
    fg.data_source = mock.MagicMock(table="ga_traffic")
    fg.data_source.storage_connector.name = "ga_sync"
    fg.read.return_value = _frame(rows)
    return fg


@pytest.fixture
def traffic(mock_project):
    fg = _external_fg(120)
    mock_project.get_feature_store.return_value.get_feature_group.return_value = fg
    return fg


_INGEST = (
    "hops fg ingest <new name> --connector ga_sync --table ga_traffic "
    "--primary-key <key>"
)
_READ = mock.call(dataframe_type="pandas", limit=100_001)


def test_init_gives_an_external_group_a_structured_tool(traffic, tmp_path):
    result, code = _init(tmp_path, "bot1", "--reads", "traffic")
    assert result.exit_code == 0, result.output
    py_compile.compile(
        str(tmp_path / "agents" / "bot1" / "agent.py"),
        cfile=str(tmp_path / "agent.pyc"),
        doraise=True,
    )
    assert "Tools: aggregate_traffic\n" in result.output
    assert traffic.read.call_args_list == [_READ]
    assert "duckdb" not in code.lower() and "ROWS_BOUND = 100000" in code
    assert f'load_rows(FG_traffic, "traffic_1", "{_INGEST}")' in code
    assert "Trino SELECT" not in code and "lookup_traffic" not in code
    assert (
        "aggregate_traffic takes columns, filters, group_by, metrics, order_by and "
        "limit, not SQL" in code
    )
    assert "aggregate in SQL" not in code


def test_init_keeps_the_trino_tool_for_a_managed_group_beside_an_external_one(
    contacts, tmp_path, mock_project
):
    groups = {"contacts": contacts, "traffic": _external_fg(120)}
    fs = mock_project.get_feature_store.return_value
    fs.get_feature_group.side_effect = lambda name, *a, **k: groups[name]
    result, code = _init(tmp_path, "bot1", "--reads", "contacts,traffic")
    assert result.exit_code == 0, result.output
    assert "Tools: aggregate_contacts, lookup_contacts, aggregate_traffic\n" in (
        result.output
    )
    assert 'return run_sql(sql, "contacts_1")' in code
    assert "Run one Trino SELECT on contacts_1 for counts" in code
    assert "A SELECT reading contacts_1, Trino dialect." in code
    contacts.read.assert_not_called()


def test_init_writes_no_row_cache_for_managed_groups(contacts, tmp_path):
    result, code = _init(tmp_path, "bot1", "--reads", "contacts")
    assert result.exit_code == 0, result.output
    assert "duckdb" not in code.lower() and "pandas" not in code
    assert "ROWS_BOUND" not in code and "import time" not in code
    assert "aggregate in SQL instead of listing" in code
    contacts.read.assert_not_called()


def test_init_refuses_an_external_group_over_the_bound(traffic, tmp_path):
    traffic.read.return_value = _frame(100_002)
    result, code = _init(tmp_path, "bot1", "--reads", "traffic")
    assert result.exit_code == 1
    assert result.output.strip() == (
        "Error: traffic v1 has more than 100,000 rows and is an external feature "
        "group: an agent cannot load it per question. Copy it into a table first: "
        f"`{_INGEST}`, then pass the ingested group to --reads."
    )
    assert code is None


def test_init_refuses_an_external_group_it_cannot_read(traffic, tmp_path):
    traffic.read.side_effect = RuntimeError("source refused the login")
    result, code = _init(tmp_path, "bot1", "--reads", "traffic")
    assert result.exit_code == 1
    assert (
        "Could not read the external feature group 'traffic': source refused the login"
        in result.output
    )
    assert code is None


@pytest.fixture
def agent(traffic, tmp_path, mock_project, monkeypatch):
    """The script init wrote for the external group, loaded with the fake project behind its login."""
    result, _ = _init(tmp_path, "bot1", "--reads", "traffic")
    assert result.exit_code == 0, result.output
    monkeypatch.setenv("SERVING_API_KEY", "k")
    monkeypatch.setenv("HOPSWORKS_LLM_ANTHROPIC_BASE_URL", "http://gw.example/anthropic")
    # None in sys.modules makes `import duckdb` raise: the script loads without it.
    monkeypatch.setitem(sys.modules, "duckdb", None)
    with mock.patch("hopsworks.login", return_value=mock_project):
        loaded = runpy.run_path(str(tmp_path / "agents" / "bot1" / "agent.py"))
    traffic.read.reset_mock()
    traffic.read.return_value = _small()
    return loaded


@pytest.fixture
def clock(agent):
    clock = SimpleNamespace(now=1000.0)
    agent["load_rows"].__globals__["time"] = SimpleNamespace(
        monotonic=lambda: clock.now
    )
    return clock


def test_the_external_tool_schema_lists_the_group_columns(agent):
    (spec,) = agent["TOOLS"]
    names = [c for c, _ in _COLUMNS]
    assert spec["name"] == "aggregate_traffic"
    assert (
        "id (bigint), source (string), visits (double), day (timestamp)"
        in (spec["description"])
    )
    assert (
        "exact: a group past 100,000 rows is refused, never truncated"
        in spec["description"]
    )
    assert "applied to the rows read" in spec["description"]
    assert "pushed down" not in spec["description"]
    props = spec["input_schema"]["properties"]
    assert set(props) == {
        "columns",
        "filters",
        "group_by",
        "metrics",
        "order_by",
        "limit",
    }
    assert props["columns"]["items"]["enum"] == names
    assert props["group_by"]["items"]["enum"] == names
    condition = props["filters"]["items"]["properties"]
    assert condition["column"]["enum"] == names
    assert condition["op"]["enum"] == ["==", "!=", ">", ">=", "<", "<=", "in"]
    metric = props["metrics"]["items"]["properties"]
    assert metric["column"]["enum"] == names
    assert metric["fn"]["enum"] == [
        "count",
        "sum",
        "avg",
        "min",
        "max",
        "count_distinct",
    ]
    assert "sql" not in props


def test_the_external_tool_counts_and_sums_by_group(agent, traffic):
    aggregate = agent["HANDLERS"]["aggregate_traffic"]
    assert aggregate(metrics=[{"fn": "count"}]) == [{"count": 6}]
    assert aggregate(metrics=[{"fn": "count", "column": "visits"}]) == [
        {"count_visits": 5}
    ]
    by_source = aggregate(
        group_by=["source"],
        metrics=[{"fn": "sum", "column": "visits"}, {"fn": "count"}],
    )
    assert by_source == [
        {"source": "ads", "sum_visits": 30.0, "count": 2},
        {"source": "mail", "sum_visits": 20.0, "count": 3},
        {"source": "seo", "sum_visits": 40.0, "count": 1},
    ]
    assert aggregate(group_by=["source"]) == [
        {"source": "ads"},
        {"source": "mail"},
        {"source": "seo"},
    ]
    assert traffic.read.call_args_list == [_READ]
    traffic.select.assert_not_called()


def test_the_external_tool_computes_each_metric(agent):
    aggregate = agent["HANDLERS"]["aggregate_traffic"]
    out = aggregate(
        metrics=[
            {"fn": "avg", "column": "visits"},
            {"fn": "min", "column": "visits"},
            {"fn": "max", "column": "visits"},
            {"fn": "sum", "column": "id"},
            {"fn": "count_distinct", "column": "source"},
        ]
    )
    assert out == [
        {
            "avg_visits": 18.0,
            "min_visits": 5.0,
            "max_visits": 40.0,
            "sum_id": 21,
            "count_distinct_source": 3,
        }
    ]
    by_source = aggregate(
        group_by=["source"],
        metrics=[
            {"fn": "avg", "column": "visits"},
            {"fn": "max", "column": "id"},
            {"fn": "count_distinct", "column": "visits"},
        ],
        filters=[{"column": "source", "op": "!=", "value": "seo"}],
    )
    assert by_source == [
        {
            "source": "ads",
            "avg_visits": 15.0,
            "max_id": 2,
            "count_distinct_visits": 2,
        },
        {
            "source": "mail",
            "avg_visits": 10.0,
            "max_id": 5,
            "count_distinct_visits": 2,
        },
    ]


@pytest.mark.parametrize(
    ("op", "value", "ids"),
    [
        ("==", 3, [3]),
        ("!=", 3, [1, 2, 4, 5, 6]),
        (">", 4, [5, 6]),
        (">=", 4, [4, 5, 6]),
        ("<", 2, [1]),
        ("<=", 2, [1, 2]),
        ("in", [1, 6, 9], [1, 6]),
    ],
)
def test_the_external_tool_filters_with_each_op(agent, op, value, ids):
    rows = agent["HANDLERS"]["aggregate_traffic"](
        columns=["id"], filters=[{"column": "id", "op": op, "value": value}]
    )
    assert rows == [{"id": i} for i in ids]


def test_the_external_tool_combines_filters_with_and(agent):
    aggregate = agent["HANDLERS"]["aggregate_traffic"]
    both = [
        {"column": "source", "op": "==", "value": "mail"},
        {"column": "visits", "op": ">", "value": 5},
    ]
    assert aggregate(columns=["id"], filters=both) == [{"id": 5}]
    assert aggregate(filters=both, metrics=[{"fn": "count"}]) == [{"count": 1}]
    none = [{"column": "id", "op": ">", "value": 99}]
    assert aggregate(filters=none) == []
    assert aggregate(filters=none, metrics=[{"fn": "avg", "column": "visits"}]) == [
        {"avg_visits": None}
    ]


def test_the_external_tool_returns_json_safe_values(agent):
    rows = agent["HANDLERS"]["aggregate_traffic"](
        filters=[{"column": "day", "op": ">=", "value": "2026-01-04"}],
        order_by=[{"column": "id"}],
        limit=1,
    )
    assert rows == [
        {"id": 4, "source": "mail", "visits": None, "day": "2026-01-04T00:00:00.000"}
    ]
    assert type(rows[0]["id"]) is int
    assert json.loads(json.dumps(rows)) == rows


def test_the_external_tool_orders_and_cuts_to_fifty_rows(agent, traffic):
    aggregate = agent["HANDLERS"]["aggregate_traffic"]
    top = aggregate(
        columns=["id", "visits"],
        order_by=[{"column": "visits", "descending": True}],
        limit=2,
    )
    assert top == [{"id": 6, "visits": 40.0}, {"id": 2, "visits": 20.0}]
    by_count = aggregate(
        group_by=["source"],
        metrics=[{"fn": "count"}],
        order_by=[{"column": "count", "descending": True}, {"column": "source"}],
        limit=1,
    )
    assert by_count == [{"source": "mail", "count": 3}]
    agent["_rows"].clear()
    traffic.read.return_value = _frame(120)
    assert len(aggregate()) == 50
    listed = aggregate(columns=["id"], limit=500)
    assert len(listed) == 50 and listed[-1] == {"id": 49}


@pytest.mark.parametrize(
    ("query", "message"),
    [
        (
            {"columns": ["nope"]},
            "Unknown column 'nope'. Use one of: id, source, visits, day.",
        ),
        (
            {"filters": [{"column": "nope", "op": "==", "value": 1}]},
            "Unknown column 'nope'. Use one of: id, source, visits, day.",
        ),
        (
            {"group_by": ["nope"]},
            "Unknown column 'nope'. Use one of: id, source, visits, day.",
        ),
        (
            {"metrics": [{"fn": "sum", "column": "nope"}]},
            "Unknown column 'nope'. Use one of: id, source, visits, day.",
        ),
        (
            {"filters": [{"column": "source", "op": "like", "value": "a%"}]},
            "Unknown op 'like'. Use one of: ==, !=, >, >=, <, <=, in.",
        ),
        (
            {"metrics": [{"fn": "median", "column": "visits"}]},
            "Unknown fn 'median'. Use one of: count, sum, avg, min, max, count_distinct.",
        ),
        ({"metrics": [{"fn": "sum"}]}, "sum needs a column."),
        (
            {"group_by": ["source"], "order_by": [{"column": "id"}]},
            "Unknown order_by column 'id'. Use one of: source.",
        ),
    ],
)
def test_the_external_tool_refuses_what_is_outside_its_schema(agent, query, message):
    with pytest.raises(ValueError) as refused:
        agent["HANDLERS"]["aggregate_traffic"](**query)
    assert str(refused.value) == message


def test_the_external_tool_reads_the_group_once_per_ten_minutes(agent, traffic, clock):
    aggregate = agent["HANDLERS"]["aggregate_traffic"]
    count = {"metrics": [{"fn": "count"}]}
    mail = [{"column": "source", "op": "==", "value": "mail"}]
    assert aggregate(**count) == [{"count": 6}]
    traffic.read.return_value = _frame(40)
    clock.now += 599
    assert aggregate(**count) == [{"count": 6}]
    assert aggregate(filters=mail, **count) == [{"count": 3}]
    assert traffic.read.call_args_list == [_READ]
    clock.now += 2
    assert aggregate(filters=mail, **count) == [{"count": 20}]
    assert traffic.read.call_args_list == [_READ, _READ]


def test_a_filtered_call_on_a_group_grown_past_the_bound_is_refused_without_a_read(
    agent, traffic, clock
):
    aggregate = agent["HANDLERS"]["aggregate_traffic"]
    filtered = {
        "columns": ["id"],
        "filters": [{"column": "id", "op": "==", "value": 3}],
    }
    assert aggregate(**filtered) == [{"id": 3}]
    traffic.read.return_value = _frame(100_002)
    clock.now += 601
    traffic.read.reset_mock()
    for query in (filtered, {"metrics": [{"fn": "count"}]}, filtered):
        with pytest.raises(ValueError, match="more than 100,000 rows") as refused:
            aggregate(**query)
        assert f"`{_INGEST}`" in str(refused.value)
        clock.now += 100
    assert traffic.read.call_args_list == [_READ]
    kept = agent["_rows"]["traffic_1"][1]
    assert isinstance(kept, str) and "more than 100,000 rows" in kept
    traffic.read.return_value = _small()
    clock.now += 301
    assert aggregate(**filtered) == [{"id": 3}]
    assert traffic.read.call_args_list == [_READ, _READ]
    traffic.select.assert_not_called()
    traffic.filter.assert_not_called()


def test_the_agent_skills_name_the_external_group_case():
    package = Path(__file__).parents[2] / "hopsworks"
    for path in (
        package / "cli" / "templates" / "hops-agent-builder.md",
        package / "skills" / "agents" / "hops-agent-deployment" / "SKILL.md",
    ):
        text = " ".join(path.read_text().split())
        assert "external feature group" in text and "Query Service" in text, path
        assert "100,000 rows in pandas" in text and "hops fg ingest" in text, path
        assert "duckdb" not in text.lower(), path
