"""CliRunner tests for external feature groups and other non-cached types."""

from __future__ import annotations

import inspect
import json
import threading
import time
import types
from decimal import Decimal
from unittest import mock

import pandas as pd
import pytest
from click.testing import CliRunner
from hopsworks.cli import causes
from hopsworks.cli.commands.datasource import _preview_rows, _read_target
from hopsworks.cli.main import cli
from hopsworks_common.client.exceptions import FeatureStoreException
from hsfs.core.data_source import DataSource
from hsfs.feature import Feature
from hsfs.feature_group import ExternalFeatureGroup, FeatureGroup, SpineGroup
from hsfs.feature_store import FeatureStore
from hsfs.storage_connector import CRMSource


def _external_fg(**source):
    fg = mock.MagicMock(spec=ExternalFeatureGroup)
    fg.id = 7
    fg.name = "sales"
    fg.version = 1
    fg.online_enabled = False
    fg.primary_key = ["id"]
    fg.event_time = None
    fg.description = ""
    fg.features = []
    fg.data_format = source.pop("data_format", None)
    fg.data_source_access = {"status": "OK"}
    connector = mock.MagicMock()
    connector.name = "snowflake_prod"
    fg.data_source = DataSource(storage_connector=connector, **source)
    return fg


def _create(mock_project, args):
    fs = mock_project.get_feature_store.return_value
    fs.get_data_source.return_value = DataSource(storage_connector=mock.MagicMock())
    fs.create_external_feature_group.return_value = _external_fg()
    result = CliRunner().invoke(
        cli, ["fg", "create-external", "sales", "--connector", "src", *args]
    )
    return result, fs.create_external_feature_group


def test_create_external_query_lands_on_the_data_source(mock_project):
    result, create = _create(mock_project, ["--query", "SELECT * FROM sales"])
    assert result.exit_code == 0, result.output
    kwargs = create.call_args.kwargs
    assert kwargs["data_source"].query == "SELECT * FROM sales"
    # The SDK ignores query/path/storage_connector next to a data source.
    assert not {"query", "path", "storage_connector"} & set(kwargs)
    declared = inspect.signature(FeatureStore.create_external_feature_group).parameters
    assert set(kwargs) <= set(declared)


def test_create_external_path_and_format(mock_project):
    result, create = _create(
        mock_project,
        ["--path", "sales/", "--data-format", "ICEBERG", "--online"]
        + ["--features", "id:bigint,city:string"],
    )
    assert result.exit_code == 0, result.output
    kwargs = create.call_args.kwargs
    assert [(f.name, f.type) for f in kwargs["features"]] == [
        ("id", "bigint"),
        ("city", "string"),
    ]
    assert kwargs["data_source"].path == "sales/"
    assert kwargs["data_format"] == "iceberg"
    assert kwargs["online_enabled"] is True


def test_create_external_refuses_query_and_path(mock_project):
    result, create = _create(
        mock_project, ["--query", "SELECT 1", "--path", "x/", "--data-format", "csv"]
    )
    assert result.exit_code == 2
    assert "not both" in result.output
    create.assert_not_called()


def test_create_external_json_prints_the_feature_group(mock_project):
    fs = mock_project.get_feature_store.return_value
    fs.get_data_source.return_value = DataSource(storage_connector=mock.MagicMock())
    fs.create_external_feature_group.return_value = _external_fg(query="SELECT 1")
    result = CliRunner().invoke(
        cli,
        ["--json", "fg", "create-external", "sales", "--connector", "src"]
        + ["--query", "SELECT 1"],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["type"] == "external"
    assert payload["source"]["query"] == "SELECT 1"


def test_info_shows_where_an_external_fg_reads_from(mock_project):
    fs = mock_project.get_feature_store.return_value
    fs.get_feature_group.return_value = _external_fg(
        query="SELECT * FROM sales", data_format="parquet"
    )
    result = CliRunner().invoke(cli, ["fg", "info", "sales", "--version", "1"])
    assert result.exit_code == 0, result.output
    for expected in ("snowflake_prod", "SELECT * FROM sales", "parquet", "ok"):
        assert expected in result.output


def test_insert_refuses_a_spine_group(mock_project):
    fs = mock_project.get_feature_store.return_value
    spine = mock.MagicMock(spec=SpineGroup)
    spine.name = "spine"
    fs.get_feature_group.return_value = spine
    result = CliRunner().invoke(
        cli, ["fg", "insert", "spine", "--version", "1"], input="[{}]"
    )
    assert result.exit_code == 1
    assert "spine group" in result.output


def test_delete_prompt_says_the_external_table_stays(mock_project, tty):
    fs = mock_project.get_feature_store.return_value
    fs.get_feature_group.return_value = _external_fg()
    result = CliRunner().invoke(
        cli, ["fg", "delete", "sales", "--version", "1"], input="n\n"
    )
    assert "external table is left untouched" in result.output


def test_list_shows_every_type_and_filters_by_type(mock_project):
    fs = mock_project.get_feature_store.return_value
    cached = mock.MagicMock()
    cached.name = "orders"
    cached.stream = False
    fs.get_feature_groups.return_value = [cached, _external_fg()]
    result = CliRunner().invoke(cli, ["fg", "list"])
    assert result.exit_code == 0, result.output
    assert "orders" in result.output and "sales" in result.output
    assert "managed" in result.output and "external" in result.output
    result = CliRunner().invoke(cli, ["fg", "list", "--type", "external"])
    assert result.exit_code == 0, result.output
    assert "sales" in result.output and "orders" not in result.output


def test_create_external_warns_when_only_statistics_fail(mock_project):
    fs = mock_project.get_feature_store.return_value
    fs.get_data_source.return_value = DataSource(storage_connector=mock.MagicMock())
    fg = _external_fg()
    fg.save.side_effect = RuntimeError("statistics job refused")
    fs.create_external_feature_group.return_value = fg
    result = CliRunner().invoke(
        cli, ["fg", "create-external", "sales", "--connector", "src", "--query", "q"]
    )
    assert result.exit_code == 0, result.output
    assert "Created external feature group sales" in result.output
    assert "Statistics were not computed: statistics job refused" in result.output


def test_create_external_fails_when_nothing_was_saved(mock_project):
    fs = mock_project.get_feature_store.return_value
    fs.get_data_source.return_value = DataSource(storage_connector=mock.MagicMock())
    fg = _external_fg()
    fg.id = None
    fg.save.side_effect = RuntimeError("bad schema")
    fs.create_external_feature_group.return_value = fg
    result = CliRunner().invoke(
        cli, ["fg", "create-external", "sales", "--connector", "src", "--query", "q"]
    )
    assert result.exit_code == 1
    assert "Could not create external FG: bad schema" in result.output


def test_create_external_features_help_does_not_claim_it_is_required():
    result = CliRunner().invoke(cli, ["fg", "create-external", "--help"])
    flat = " ".join(result.output.split())
    assert "Optional" in flat and "required outside Spark" not in flat


def test_datasource_preview_help_names_schema_table():
    result = CliRunner().invoke(cli, ["datasource", "preview", "--help"])
    assert "schema.table" in " ".join(result.output.split())


def test_datasource_preview_help_names_the_json_shape():
    result = CliRunner().invoke(cli, ["datasource", "preview", "--help"])

    assert result.exit_code == 0, result.output
    text = " ".join(result.output.split())
    assert '"preview": [{column: value}]' in text
    assert '{"<table>": {"features": [...], "preview": [...]}}' in text


@pytest.mark.parametrize("json_mode", [False, True])
def test_datasource_preview_relays_the_rows_it_printed(
    mock_project, tmp_path, monkeypatch, json_mode
):
    events_file = tmp_path / "events.jsonl"
    monkeypatch.setenv("HOPS_EVENTS_FILE", str(events_file))
    ds = mock.MagicMock()
    ds.storage_connector.type = "REST"
    ds.get_tables.return_value = []
    ds.get_data.return_value = types.SimpleNamespace(
        features=[types.SimpleNamespace(name=n, type="string") for n in ("id", "note")],
        preview={
            "preview": [
                {"values": [{"value0": "id", "value1": "1"}, {"value0": "note"}]},
                {
                    "values": [
                        {"value0": "id", "value1": "2"},
                        {"value0": "note", "value1": "line one\nline two " + "x" * 80},
                    ]
                },
            ]
        },
    )
    mock_project.get_feature_store.return_value.get_data_source.return_value = ds

    result = CliRunner().invoke(
        cli,
        [
            *(["--json"] if json_mode else []),
            "datasource",
            "preview",
            "neon",
            "--table",
            "orders",
        ],
    )

    assert result.exit_code == 0, result.output
    (line,) = [json.loads(x) for x in events_file.read_text().splitlines()]
    assert (line["kind"], line["op"], line["phase"]) == ("datasource", "read", "done")
    assert line["key"] == {"name": "neon"}
    assert line["detail"]["table"] == "orders"
    preview = events_file.parent / "previews" / f"{line['detail']['preview']}.json"
    note = "line one line two " + "x" * 41 + "…"
    assert json.loads(preview.read_text()) == {
        "head": ["id", "note"],
        "rows": [["1", None], ["2", note]],
    }
    if not json_mode:
        assert note in result.output


def test_a_preview_line_names_the_source_when_nothing_else_names_the_read():
    ds = types.SimpleNamespace(table=None, path=None, query=None)
    assert _read_target(None, ds, "neon") == "neon"
    ds.path = "a.csv"
    assert _read_target(None, ds, "neon") == "a.csv"
    assert _read_target("orders", ds, "neon") == "orders"


def test_ingest_makes_a_sink_group_on_the_table_and_runs_its_job(mock_project):
    fs = mock_project.get_feature_store.return_value
    fs.get_data_source.return_value = DataSource(storage_connector=mock.MagicMock())
    fg = fs.create_feature_group.return_value
    fg.name, fg.version = "sf_accounts", 1
    fg.sink_job.name = "my_salesforce_to_sf_accounts_1"
    result = CliRunner().invoke(
        cli,
        [
            "fg",
            "ingest",
            "sf_accounts",
            "--connector",
            "my_salesforce",
            "--table",
            "account",
            "--primary-key",
            "id",
            "--no-wait",
        ],
    )
    assert result.exit_code == 0, result.output
    kwargs = fs.create_feature_group.call_args.kwargs
    assert kwargs["sink_enabled"] is True
    assert kwargs["data_source"].table == "account"
    assert kwargs["primary_key"] == ["id"]
    assert "features" not in kwargs
    fg.save.assert_called_once_with()
    fg.sink_job.run.assert_called_once()
    assert "my_salesforce_to_sf_accounts_1" in result.output


def test_preview_rows_flattens_the_rows_the_backend_nests():
    nested = {
        "preview": [
            {
                "values": [
                    {"value0": "id", "value1": "387"},
                    {"value0": "city", "value1": "Paris"},
                ]
            },
            "not a row",
        ]
    }
    assert _preview_rows(nested) == [{"id": "387", "city": "Paris"}]
    assert _preview_rows(None) == []


def test_preview_rows_key_columns_by_their_feature_names():
    # Salesforce answers its own column case; the features beside it are lower case.
    nested = {
        "preview": [
            {
                "values": [
                    {"value0": "Id", "value1": "001"},
                    {"value0": "BillingPostalCode"},
                    {"value0": "Account Name", "value1": "Edge"},
                ]
            }
        ]
    }
    assert _preview_rows(nested) == [
        {"id": "001", "billingpostalcode": None, "account_name": "Edge"}
    ]


def test_create_external_refuses_empty_path(mock_project):
    result, create = _create(mock_project, ["--path", "", "--data-format", "csv"])
    assert result.exit_code == 2
    assert "--path is empty" in result.output
    assert "hops datasource tables src" in result.output
    create.assert_not_called()


def _ingest_args(*extra):
    return [
        "fg",
        "ingest",
        "events",
        "--connector",
        "pg",
        "--table",
        "events",
        "--primary-key",
        "id",
        "--no-wait",
        *extra,
    ]


def _ingest_project(mock_project):
    fs = mock_project.get_feature_store.return_value
    fs.get_data_source.return_value = DataSource(storage_connector=mock.MagicMock())
    fg = fs.create_feature_group.return_value
    fg.name, fg.version = "events", 1
    fg.sink_job.name = "pg_to_events_1"
    return fs


def test_ingest_incremental_sends_strategy_cursor_and_start(mock_project):
    fs = _ingest_project(mock_project)
    result = CliRunner().invoke(
        cli,
        _ingest_args(
            "--strategy",
            "incremental-timestamp",
            "--cursor",
            "updated_at",
            "--start",
            "2026-11-01T00:00:00Z",
        ),
    )
    assert result.exit_code == 0, result.output
    conf = fs.create_feature_group.call_args.kwargs["sink_job_conf"]
    assert conf.loading_config.to_dict()["loadingStrategy"] == "INCREMENTAL_TIMESTAMP"
    assert conf.loading_config.to_dict()["incrementalLoadingConfig"] == {
        "sourceCursorField": "updated_at",
        "initialValue": 1793491200000,
    }


def test_ingest_full_keeps_the_backend_defaults(mock_project):
    fs = _ingest_project(mock_project)
    result = CliRunner().invoke(cli, _ingest_args())
    assert result.exit_code == 0, result.output
    assert fs.create_feature_group.call_args.kwargs["sink_job_conf"] is None


def _saved_job_config(mock_project, loading_config):
    mock_project.get_job_api.return_value.get_job.return_value.config = {
        "loadingConfig": loading_config
    }


def test_ingest_append_sends_a_full_load_that_appends_and_runs(mock_project):
    fs = _ingest_project(mock_project)
    _saved_job_config(
        mock_project,
        {"loadingStrategy": "FULL_LOAD", "fullLoadConfig": {"append": True}},
    )
    result = CliRunner().invoke(cli, _ingest_args("--strategy", "append"))
    assert result.exit_code == 0, result.output
    conf = fs.create_feature_group.call_args.kwargs["sink_job_conf"]
    assert conf.loading_config.to_dict() == {
        "loadingStrategy": "FULL_LOAD",
        "incrementalLoadingConfig": None,
        "fullLoadConfig": {
            "sourceCursorField": None,
            "initialValue": None,
            "append": True,
        },
    }
    mock_project.get_job_api.return_value.get_job.assert_called_with("pg_to_events_1")
    fs.create_feature_group.return_value.sink_job.run.assert_called_once()


def test_ingest_append_stops_before_the_run_when_hopsworks_dropped_append(
    mock_project,
):
    fs = _ingest_project(mock_project)
    _saved_job_config(mock_project, {"loadingStrategy": "FULL_LOAD"})
    result = CliRunner().invoke(cli, _ingest_args("--strategy", "append"))
    assert result.exit_code != 0
    assert "saved job pg_to_events_1 without append" in result.output
    fs.create_feature_group.return_value.sink_job.run.assert_not_called()


def test_ingest_append_refuses_a_cursor(mock_project):
    fs = _ingest_project(mock_project)
    result = CliRunner().invoke(
        cli, _ingest_args("--strategy", "append", "--cursor", "id")
    )
    assert result.exit_code == 2
    assert "--cursor and --start go with an incremental --strategy" in result.output
    fs.create_feature_group.assert_not_called()


def test_loading_config_append_only_with_a_full_load():
    from hopsworks_common.core.sink_job_configuration import LoadingConfig

    with pytest.raises(ValueError, match="FULL_LOAD loading strategy only"):
        LoadingConfig(loading_strategy="INCREMENTAL_ID", append=True)
    read = LoadingConfig.from_response_json(
        {"loadingStrategy": "FULL_LOAD", "fullLoadConfig": {"append": True}}
    )
    assert read.append is True
    assert LoadingConfig().to_dict()["fullLoadConfig"] is None


@pytest.mark.parametrize("extra, expected", [((), None), (("--no-statistics",), False)])
def test_ingest_statistics_off_only_when_asked(mock_project, extra, expected):
    fs = _ingest_project(mock_project)
    result = CliRunner().invoke(cli, [*_ingest_args(), *extra])
    assert result.exit_code == 0, result.output
    assert fs.create_feature_group.call_args.kwargs["statistics_config"] is expected


@pytest.mark.parametrize(
    "extra, message",
    [
        (("--strategy", "incremental-id"), "--strategy incremental-id needs --cursor"),
        (("--cursor", "id"), "--cursor and --start go with an incremental --strategy"),
        (("--start", "5"), "--cursor and --start go with an incremental --strategy"),
    ],
)
def test_ingest_refuses_a_cursor_mismatch_before_any_call(mock_project, extra, message):
    fs = _ingest_project(mock_project)
    result = CliRunner().invoke(cli, _ingest_args(*extra))
    assert result.exit_code == 2, result.output
    assert message in result.output
    fs.create_feature_group.assert_not_called()


def test_a_cell_keeps_its_row_on_one_line():
    from hopsworks.cli.commands.fg import _truncate_cell

    assert _truncate_cell("312 Constitution Place\nAustin, TX 78767\nUSA") == (
        "312 Constitution Place Austin, TX 78767 USA"
    )


def _listing(*schemas):
    source = DataSource(storage_connector=mock.MagicMock())
    source.get_tables = lambda database=None: [
        DataSource(storage_connector=mock.MagicMock(), group=g, table="orders")
        for g in schemas
    ]
    return source


def test_ingest_keeps_the_schema_of_a_listed_table(mock_project):
    fs = mock_project.get_feature_store.return_value
    fs.get_data_source.return_value = _listing("sales", "archive")
    result = CliRunner().invoke(
        cli,
        [
            "fg",
            "ingest",
            "orders",
            "--connector",
            "pg",
            "--table",
            "sales.orders",
            "--primary-key",
            "id",
            "--no-wait",
        ],
    )
    assert result.exit_code == 0, result.output
    picked = fs.create_feature_group.call_args.kwargs["data_source"]
    assert (picked.group, picked.table) == ("sales", "orders")


def _sql_listing(read, *schemas, database=None):
    """A SQL source that lists `orders` in each schema and counts its listings and schema reads."""
    connector = mock.MagicMock()
    connector.type, connector.database_type, connector.database = (
        "SQL",
        "POSTGRESQL",
        "shop",
    )
    calls = {"tables": 0, "data": []}

    def get_tables(database=None):
        calls["tables"] += 1
        return [
            DataSource(
                storage_connector=connector, database="shop", group=g, table="orders"
            )
            for g in schemas
        ]

    def get_data(data_source, **kwargs):
        calls["data"].append((data_source.group, data_source.table))
        if isinstance(read, Exception):
            raise read
        return read

    connector.get_tables.side_effect = get_tables
    connector.get_data.side_effect = get_data
    return DataSource(storage_connector=connector, database=database), calls


def _sql_ingest(mock_project, source, table, *extra):
    fs = mock_project.get_feature_store.return_value
    fs.get_data_source.return_value = source
    fg = fs.create_feature_group.return_value
    fg.name, fg.version = "orders", 1
    fg.sink_job.name = "pg_to_orders_1"
    args = ["fg", "ingest", "orders", "--connector", "pg", "--table", table]
    args += ["--primary-key", "id", "--no-wait", *extra]
    return fs, CliRunner().invoke(cli, args)


def _read(*names, sampled_rows=3):
    return types.SimpleNamespace(
        features=[Feature(n, "bigint") for n in names],
        sampled_rows=sampled_rows,
    )


def test_ingest_reads_the_schema_of_a_sql_table_beside_its_listing(mock_project):
    source, calls = _sql_listing(_read("id", "total"), "sales", "archive")
    fs, result = _sql_ingest(mock_project, source, "sales.orders")
    assert result.exit_code == 0, result.output
    assert calls == {"tables": 1, "data": [("sales", "orders")]}
    kwargs = fs.create_feature_group.call_args.kwargs
    assert [f.name for f in kwargs["features"]] == ["id", "total"]
    picked = kwargs["data_source"]
    assert (picked.database, picked.group, picked.table) == ("shop", "sales", "orders")


def test_ingest_drops_a_schema_read_of_a_table_the_listing_does_not_name(
    mock_project,
):
    """A dotted name the source does not list is read as given, by the save."""
    source, calls = _sql_listing(_read("id"), "sales")
    fs, result = _sql_ingest(mock_project, source, "my.orders")
    assert result.exit_code == 0, result.output
    kwargs = fs.create_feature_group.call_args.kwargs
    assert "features" not in kwargs
    assert (kwargs["data_source"].group, kwargs["data_source"].table) == (
        None,
        "my.orders",
    )


def test_ingest_drops_a_schema_read_of_another_database(mock_project):
    source, _ = _sql_listing(_read("id"), "sales", database="other")
    fs, result = _sql_ingest(
        mock_project, source, "sales.orders", "--database", "other"
    )
    assert result.exit_code == 0, result.output
    assert "features" not in fs.create_feature_group.call_args.kwargs


@pytest.mark.parametrize(
    "read",
    [RuntimeError("refused"), None, _read(), _read("id", sampled_rows=0)],
)
def test_ingest_leaves_a_failed_or_empty_schema_read_to_the_save(mock_project, read):
    source, calls = _sql_listing(read, "sales")
    fs, result = _sql_ingest(mock_project, source, "sales.orders")
    assert result.exit_code == 0, result.output
    assert "features" not in fs.create_feature_group.call_args.kwargs
    assert fs.create_feature_group.call_args.kwargs["data_source"].group == "sales"


def test_ingest_reads_a_sql_schema_once_for_an_incremental_cursor(mock_project):
    source, calls = _sql_listing(_read("id", "updated_at"), "sales")
    fs, result = _sql_ingest(
        mock_project,
        source,
        "sales.orders",
        "--strategy",
        "incremental-timestamp",
        "--cursor",
        "updated_at",
    )
    assert result.exit_code == 0, result.output
    assert calls["data"] == [("sales", "orders")]
    # The save reads the source only when it gets no features (FeatureGroup.save).
    kwargs = fs.create_feature_group.call_args.kwargs
    assert [f.name for f in kwargs["features"]] == ["id", "updated_at"]
    source, calls = _sql_listing(_read("id"), "sales")
    fs, result = _sql_ingest(
        mock_project,
        source,
        "sales.orders",
        "--strategy",
        "incremental-timestamp",
        "--cursor",
        "updated_at",
    )
    assert result.exit_code != 0
    assert "--cursor updated_at is not a field the source returns" in result.output
    assert calls["data"] == [("sales", "orders")]


def test_ingest_reads_the_schema_while_the_listing_runs(mock_project):
    source, calls = _sql_listing(_read("id"), "sales")
    connector = source.storage_connector
    reading = threading.Event()
    list_tables, read_data = (
        connector.get_tables.side_effect,
        connector.get_data.side_effect,
    )

    def get_tables(database=None):
        # The listing returns only once the schema read has started.
        calls["beside"] = reading.wait(10)
        return list_tables(database)

    def get_data(data_source, **kwargs):
        reading.set()
        return read_data(data_source, **kwargs)

    connector.get_tables.side_effect = get_tables
    connector.get_data.side_effect = get_data
    fs, result = _sql_ingest(mock_project, source, "sales.orders")
    assert result.exit_code == 0, result.output
    assert calls["beside"] is True


def test_ingest_does_not_wait_for_the_schema_read_when_the_listing_refuses(
    mock_project,
):
    """A source that does not answer the schema read: a refused name ends the command at once."""
    source, calls = _sql_listing(_read("id"), "sales", "sales")
    connector = source.storage_connector
    release = threading.Event()
    started = threading.Event()

    def get_data(data_source, **kwargs):
        started.set()
        release.wait(60)

    connector.get_data.side_effect = get_data
    try:
        began = time.monotonic()
        fs, result = _sql_ingest(mock_project, source, "sales.orders")
        took = time.monotonic() - began
        assert result.exit_code != 0
        assert "several schemas" in result.output
        assert started.wait(5)
        assert took < 5
        fs.create_feature_group.assert_not_called()
    finally:
        release.set()


def test_ingest_does_not_wait_for_a_schema_read_it_drops(mock_project):
    source, calls = _sql_listing(_read("id"), "sales")
    connector = source.storage_connector
    release = threading.Event()
    connector.get_data.side_effect = lambda data_source, **kwargs: release.wait(60)
    try:
        began = time.monotonic()
        fs, result = _sql_ingest(mock_project, source, "my.orders")
        assert result.exit_code == 0, result.output
        assert time.monotonic() - began < 5
        assert "features" not in fs.create_feature_group.call_args.kwargs
    finally:
        release.set()


def test_ingest_lists_an_oracle_table_before_any_read(mock_project):
    """Oracle lists by owner, not by the connector's database: the listing says which database the read takes."""
    source, calls = _sql_listing(_read("id"), "sales")
    source.storage_connector.database_type = "ORACLE"
    fs, result = _sql_ingest(mock_project, source, "sales.orders")
    assert result.exit_code == 0, result.output
    assert calls == {"tables": 1, "data": []}
    assert "features" not in fs.create_feature_group.call_args.kwargs


def test_ingest_lists_before_any_read_of_a_bare_sql_name(mock_project):
    source, calls = _sql_listing(_read("id"), "sales")
    fs, result = _sql_ingest(mock_project, source, "orders")
    assert result.exit_code == 0, result.output
    assert calls == {"tables": 1, "data": []}
    assert "features" not in fs.create_feature_group.call_args.kwargs
    assert fs.create_feature_group.call_args.kwargs["data_source"].group == "sales"


def test_ingest_refuses_a_bare_name_listed_in_several_schemas(mock_project):
    fs = mock_project.get_feature_store.return_value
    fs.get_data_source.return_value = _listing("sales", "archive")
    result = CliRunner().invoke(
        cli,
        ["fg", "ingest", "orders", "--connector", "pg", "--table", "orders"]
        + ["--primary-key", "id"],
    )
    assert result.exit_code != 0
    assert "several schemas" in result.output
    fs.create_feature_group.assert_not_called()


@pytest.mark.parametrize("wait", ["--no-wait"])
def test_ingest_json_stdout_is_the_payload_only(mock_project, wait):
    # save() and run() print banners; --json stdout must stay one JSON object.
    execution = types.SimpleNamespace(
        id=5, state="RUNNING", final_status=None, submission_time=None
    )

    def run(await_termination=False, **_):
        print("Launching job: sf_accounts_1")
        return execution

    fg = types.SimpleNamespace(
        id=3,
        name="sf_accounts",
        version=1,
        sink_job=types.SimpleNamespace(name="my_salesforce_to_sf_accounts_1", run=run),
        save=lambda: print(
            "Feature Group created successfully, explore it at https://x"
        ),
    )
    fs = mock_project.get_feature_store.return_value
    fs.get_data_source.return_value = DataSource(storage_connector=mock.MagicMock())
    fs.create_feature_group.return_value = fg
    result = CliRunner().invoke(
        cli,
        [
            "--json",
            "fg",
            "ingest",
            "sf_accounts",
            "--connector",
            "sf",
            "--table",
            "account",
            "--primary-key",
            "id",
            wait,
        ],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["job"] == "my_salesforce_to_sf_accounts_1"
    assert payload["execution"]["id"] == 5


def _waited_ingest(mock_project, execution, executions=(), json_mode=False):
    fs = _ingest_project(mock_project)
    fg = fs.create_feature_group.return_value
    fg.sink_job.get_executions.return_value = list(executions)
    args = [a for a in _ingest_args() if a != "--no-wait"]
    with mock.patch("hopsworks.cli.commands.job._run", return_value=execution):
        return CliRunner().invoke(cli, ["--json", *args] if json_mode else args)


def _ingested(rows, success=True, id=5):
    return types.SimpleNamespace(
        id=id,
        state="FINISHED",
        final_status="SUCCEEDED",
        submission_time=None,
        success=success,
        total_ingested_records=rows,
    )


def test_ingest_says_the_rows_it_loaded(mock_project):
    result = _waited_ingest(mock_project, _ingested(128))
    assert result.exit_code == 0, result.output
    assert "Loaded 128 rows into events v1" in result.output


def test_ingest_warns_when_it_loaded_no_row(mock_project):
    result = _waited_ingest(mock_project, _ingested(0))
    assert result.exit_code == 0, result.output
    assert "Loaded 0 rows into events v1" in result.output


def test_ingest_says_nothing_extra_without_a_count(mock_project):
    result = _waited_ingest(mock_project, _ingested(None), [_ingested(None)])
    assert result.exit_code == 0, result.output
    assert "Loaded" not in result.output


def test_ingest_rereads_the_execution_when_the_wait_lacks_the_count(mock_project):
    result = _waited_ingest(mock_project, _ingested(None), [_ingested(7)])
    assert result.exit_code == 0, result.output
    assert "Loaded 7 rows into events v1" in result.output


def test_ingest_json_carries_the_rows(mock_project):
    result = _waited_ingest(mock_project, _ingested(128), json_mode=True)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["rows"] == 128


def test_ingest_json_rows_is_null_without_a_count(mock_project):
    result = _waited_ingest(mock_project, _ingested(None), json_mode=True)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["rows"] is None


def test_ingest_relays_the_refusal_of_an_empty_sample(mock_project):
    fs = _ingest_project(mock_project)
    fs.create_feature_group.return_value.save.side_effect = FeatureStoreException(
        "shop returned no row for orders, so its columns are not known."
        " Ingest it once it has rows."
    )
    result = CliRunner().invoke(cli, _ingest_args())
    assert result.exit_code == 1
    assert (
        "Could not create feature group: shop returned no row for orders, so its "
        "columns are not known. Ingest it once it has rows." in result.output
    )


def test_ingest_without_a_primary_key_is_refused_before_any_call(mock_project):
    result = CliRunner().invoke(
        cli, ["fg", "ingest", "sf_accounts", "--connector", "sf", "--table", "account"]
    )
    assert result.exit_code == 2
    assert "--primary-key" in result.output
    mock_project.get_feature_store.assert_not_called()


def test_create_external_refuses_a_crm_source_and_names_ingest(mock_project):
    fs = mock_project.get_feature_store.return_value
    connector = mock.MagicMock()
    connector.type = "CRM"
    connector.crm_type = CRMSource.HUBSPOT
    fs.get_data_source.return_value = DataSource(storage_connector=connector)
    result = CliRunner().invoke(
        cli,
        [
            "fg",
            "create-external",
            "deals",
            "--connector",
            "my_hubspot",
            "--table",
            "deals",
        ],
    )
    assert result.exit_code == 2, result.output
    assert "hops fg ingest deals --connector my_hubspot" in result.output
    fs.create_external_feature_group.assert_not_called()


def test_create_external_sends_google_analytics_to_its_report_sync(mock_project):
    fs = mock_project.get_feature_store.return_value
    connector = mock.MagicMock()
    connector.type = "CRM"
    connector.crm_type = CRMSource.GOOGLE_ANALYTICS
    fs.get_data_source.return_value = DataSource(storage_connector=connector)
    result = CliRunner().invoke(
        cli,
        ["fg", "create-external", "ga", "--connector", "my_ga", "--table", "traffic"],
    )
    assert result.exit_code == 2, result.output
    assert "report sync" in result.output
    assert "fg ingest" not in result.output
    fs.create_external_feature_group.assert_not_called()


def test_info_shows_the_schema_of_an_external_fg(mock_project):
    fs = mock_project.get_feature_store.return_value
    fs.get_feature_group.return_value = _external_fg(
        database="neondb", group="public", table="customers"
    )
    result = CliRunner().invoke(cli, ["fg", "info", "sales", "--version", "1"])
    assert result.exit_code == 0, result.output
    assert any(
        line.split()[:2] == ["Schema", "public"] for line in result.output.splitlines()
    ), result.output


def _crm_preview(table):
    return types.SimpleNamespace(
        features=[types.SimpleNamespace(name="id", type="string")],
        preview={"preview": [{"values": [{"value0": "id", "value1": f"{table}-1"}]}]},
    )


def _crm_source(mock_project, crm_type):
    connector = mock.MagicMock()
    connector.type = "CRM"
    connector.crm_type = crm_type
    connector.get_data.side_effect = lambda d, *a, **k: _crm_preview(d.table)
    connector.get_data_batch.side_effect = lambda reads, *a, **k: {
        d.table: _crm_preview(d.table) for d in reads
    }
    source = DataSource(storage_connector=connector)
    source.get_tables = mock.MagicMock(return_value=[])
    mock_project.get_feature_store.return_value.get_data_source.return_value = source
    return connector


def test_datasource_preview_reads_several_crm_tables_with_one_batch_call(
    mock_project, tmp_path, monkeypatch
):
    events_file = tmp_path / "events.jsonl"
    monkeypatch.setenv("HOPS_EVENTS_FILE", str(events_file))
    connector = _crm_source(mock_project, CRMSource.SALESFORCE)

    result = CliRunner().invoke(
        cli,
        [
            "--json",
            "datasource",
            "preview",
            "sf",
            "--table",
            "account",
            "--table",
            "lead",
        ],
    )

    assert result.exit_code == 0, result.output
    connector.get_data_batch.assert_called_once()
    assert [d.table for d in connector.get_data_batch.call_args.args[0]] == [
        "account",
        "lead",
    ]
    connector.get_data.assert_not_called()
    shown = json.loads(result.output)
    assert shown["account"]["preview"] == [{"id": "account-1"}]
    assert shown["lead"]["preview"] == [{"id": "lead-1"}]
    lines = [json.loads(x) for x in events_file.read_text().splitlines()]
    assert [line["detail"]["table"] for line in lines] == ["account", "lead"]


def test_datasource_preview_reads_google_analytics_tables_one_by_one(mock_project):
    connector = _crm_source(mock_project, CRMSource.GOOGLE_ANALYTICS)

    result = CliRunner().invoke(
        cli, ["datasource", "preview", "ga", "--table", "sessions", "--table", "pages"]
    )

    assert result.exit_code == 0, result.output
    connector.get_data_batch.assert_not_called()
    assert [c.args[0].table for c in connector.get_data.call_args_list] == [
        "sessions",
        "pages",
    ]
    assert "sessions-1" in result.output and "pages-1" in result.output


RLS_TEXT = (
    "Schema fetch failed for table 'users' on data source 'ga':\ninfinite "
    'recursion detected in policy for relation "users". Detail: Failed'
)


def _failing_tables(mock_project, failures):
    """A source read one by one whose tables in ``failures`` raise their text."""
    connector = _crm_source(mock_project, CRMSource.GOOGLE_ANALYTICS)

    def read(d, *a, **k):
        if d.table in failures:
            raise RuntimeError(failures[d.table])
        return _crm_preview(d.table)

    connector.get_data.side_effect = read
    return connector


def test_a_failing_table_keeps_the_others_in_the_json_and_exits_1(
    mock_project, tmp_path, monkeypatch
):
    events_file = tmp_path / "events.jsonl"
    monkeypatch.setenv("HOPS_EVENTS_FILE", str(events_file))
    _failing_tables(mock_project, {"users": RLS_TEXT})

    result = CliRunner().invoke(
        cli,
        ["--json", "datasource", "preview", "ga"]
        + ["--table", "accounts", "--table", "users", "--table", "credits"],
    )

    assert result.exit_code == 1
    shown = json.loads(result.stdout)
    assert shown["accounts"]["preview"] == [{"id": "accounts-1"}]
    assert shown["credits"]["preview"] == [{"id": "credits-1"}]
    assert shown["users"] == {
        "error": RLS_TEXT,
        "cause": causes.cause(RLS_TEXT),
    }
    assert shown["users"]["cause"] is not None
    assert "1 of 3 tables of 'ga' failed: users" in result.stderr
    # The host gets the tables that were read, and nothing for the failed one.
    lines = [json.loads(x) for x in events_file.read_text().splitlines()]
    assert [line["detail"]["table"] for line in lines] == ["accounts", "credits"]


def test_a_failing_table_prints_its_error_and_cause_between_the_others(
    mock_project,
):
    _failing_tables(mock_project, {"users": RLS_TEXT})

    result = CliRunner().invoke(
        cli,
        ["datasource", "preview", "ga"]
        + ["--table", "accounts", "--table", "users", "--table", "credits"],
    )

    assert result.exit_code == 1
    out = result.stdout
    assert "accounts-1" in out and "credits-1" in out
    assert "\nusers\nError: " + RLS_TEXT in out
    assert "Cause: " + causes.cause(RLS_TEXT) in out


def test_the_same_error_on_two_tables_stops_the_reads(mock_project):
    refused = "HTTP 401: login refused"
    connector = _failing_tables(
        mock_project, {"a": refused, "b": refused, "c": refused}
    )

    result = CliRunner().invoke(
        cli,
        ["--json", "datasource", "preview", "ga"]
        + ["--table", "a", "--table", "b", "--table", "c", "--table", "d"],
    )

    assert result.exit_code == 1
    assert [c.args[0].table for c in connector.get_data.call_args_list] == ["a", "b"]
    shown = json.loads(result.stdout)
    assert shown["a"]["error"] == refused and shown["b"]["error"] == refused
    for table in ("c", "d"):
        assert shown[table]["error"] == (
            "Not read: two tables before it failed with: " + refused
        )
    assert "4 of 4 tables of 'ga' failed" in result.stderr


def test_one_failing_table_with_json_prints_an_error_object(mock_project):
    _failing_tables(mock_project, {"users": RLS_TEXT})

    result = CliRunner().invoke(
        cli, ["--json", "datasource", "preview", "ga", "--table", "users"]
    )

    assert result.exit_code == 1
    shown = json.loads(result.stdout)
    assert shown["error"].startswith("Could not preview data source 'ga': ")
    assert RLS_TEXT in shown["error"]
    assert shown["cause"] == causes.cause(RLS_TEXT)
    assert "Cause: " + causes.cause(RLS_TEXT) in result.stderr


def test_a_failing_batch_with_json_prints_one_error_object(mock_project):
    connector = _crm_source(mock_project, CRMSource.SALESFORCE)
    connector.get_data_batch.side_effect = RuntimeError("schema fetch job FAILED")

    result = CliRunner().invoke(
        cli,
        ["--json", "datasource", "preview", "sf", "--table", "a", "--table", "b"],
    )

    assert result.exit_code == 1
    assert json.loads(result.stdout) == {
        "error": "Could not preview data source 'sf': schema fetch job FAILED",
        "cause": None,
    }


def _postgres_source(mock_project, **columns):
    """A Postgres source that lists one table per keyword, each with one row of the named columns."""
    connector = mock.MagicMock()
    connector.type = "SQL"
    source = DataSource(storage_connector=connector)
    listed = [
        DataSource(storage_connector=connector, table=table, group="public")
        for table in columns
    ]
    source.get_tables = mock.MagicMock(return_value=listed)
    connector.get_data.side_effect = lambda d, *a, **k: types.SimpleNamespace(
        features=[
            types.SimpleNamespace(name=c, type="string") for c in columns[d.table]
        ],
        preview={
            "preview": [
                {
                    "values": [
                        {"value0": c, "value1": f"{d.table}-{i}"}
                        for i, c in enumerate(columns[d.table], 1)
                    ]
                }
            ]
        },
    )
    mock_project.get_feature_store.return_value.get_data_source.return_value = source
    return source


def _preview_tables(*flags, tables):
    argv = [*flags, "datasource", "preview", "pg"]
    for table in tables:
        argv += ["--table", table]
    return CliRunner().invoke(cli, argv)


def test_an_unlisted_table_is_its_own_error_and_the_others_are_read(mock_project):
    _postgres_source(mock_project, orders=["id"])
    error = (
        "Table 'typo' not found in connector 'pg'. "
        "It lists no table 'typo'; its tables: public.orders."
    )

    result = _preview_tables("--json", tables=["typo", "orders"])
    assert result.exit_code == 1
    shown = json.loads(result.stdout)
    assert shown["typo"] == {"error": error, "cause": None}
    assert shown["orders"]["preview"] == [{"id": "orders-1"}]
    assert "1 of 2 tables of 'pg' failed: typo" in result.stderr

    result = _preview_tables(tables=["typo", "orders"])
    assert result.exit_code == 1
    assert f"\ntypo\nError: {error}\n" in result.stdout
    assert "orders-1" in result.stdout
    assert "1 of 2 tables of 'pg' failed: typo" in result.stderr


def test_a_table_json_cannot_hold_is_its_own_error_and_the_others_are_read(
    mock_project,
):
    _postgres_source(mock_project, people=["id", "ID"], orders=["id"])

    result = _preview_tables("--json", tables=["people", "orders"])
    assert result.exit_code == 1
    shown = json.loads(result.stdout)
    assert shown["people"] == {
        "error": "Columns 'id' and 'ID' have the same name in JSON rows; "
        "preview without --json to see each.",
        "cause": None,
    }
    assert shown["orders"]["preview"] == [{"id": "orders-1"}]
    assert "1 of 2 tables of 'pg' failed: people" in result.stderr

    # Text shows both columns, so no table fails.
    result = _preview_tables(tables=["people", "orders"])
    assert result.exit_code == 0, result.output
    assert "people-1" in result.stdout and "people-2" in result.stdout
    assert "orders-1" in result.stdout


def test_one_refused_table_prints_its_error_object_in_json(mock_project):
    _postgres_source(mock_project, people=["id", "ID"], orders=["id"])

    result = _preview_tables("--json", tables=["typo"])
    assert result.exit_code == 1
    assert json.loads(result.stdout) == {
        "error": "Table 'typo' not found in connector 'pg'. "
        "It lists no table 'typo'; its tables: public.orders, public.people.",
        "cause": None,
    }

    result = _preview_tables("--json", tables=["people"])
    assert result.exit_code == 1
    assert json.loads(result.stdout) == {
        "error": "Columns 'id' and 'ID' have the same name in JSON rows; "
        "preview without --json to see each.",
        "cause": None,
    }


def test_a_listing_that_fails_twice_stops_the_reads(mock_project):
    source = _postgres_source(mock_project, a=["id"], b=["id"], c=["id"])
    source.get_tables.side_effect = RuntimeError("login refused")

    result = _preview_tables("--json", tables=["a", "b", "c"])
    assert result.exit_code == 1
    assert source.get_tables.call_count == 2
    refused = "Could not list tables: login refused"
    assert {t: e["error"] for t, e in json.loads(result.stdout).items()} == {
        "a": refused,
        "b": refused,
        "c": f"Not read: two tables before it failed with: {refused}",
    }
    assert "3 of 3 tables of 'pg' failed" in result.stderr


def test_datasource_preview_of_one_crm_table_keeps_the_single_read(mock_project):
    connector = _crm_source(mock_project, CRMSource.SALESFORCE)

    result = CliRunner().invoke(
        cli, ["--json", "datasource", "preview", "sf", "--table", "account"]
    )

    assert result.exit_code == 0, result.output
    connector.get_data_batch.assert_not_called()
    assert json.loads(result.output)["preview"] == [{"id": "account-1"}]


def _files(*names):
    """A file source's listing: one schema-less table per file, as S3 lists them."""
    source = DataSource(storage_connector=mock.MagicMock())
    listed = [DataSource(storage_connector=mock.MagicMock(), table=n) for n in names]
    source.get_tables = lambda database=None: listed
    return source, listed


@pytest.mark.parametrize(
    "given", ["customers", "customers.csv", "retail/customers.csv", "customers.parquet"]
)
def test_a_file_name_resolves_to_the_table_a_file_source_lists(given):
    from hopsworks.cli.commands.datasource import _resolve_table

    source, listed = _files("customers", "orders")
    assert _resolve_table(source, given, None) is listed[0]


def test_a_dotted_name_on_a_source_with_schemas_is_not_read_as_a_file():
    from hopsworks.cli.commands.datasource import _resolve_table

    source = _listing("sales")
    picked = _resolve_table(source, "orders.csv", None)
    assert picked is source
    assert picked.table == "orders.csv"


def test_datasource_preview_reads_a_file_source_by_its_file_name(mock_project):
    source, listed = _files("customers", "orders")
    listed[0].get_data = mock.MagicMock(
        return_value=types.SimpleNamespace(
            features=[types.SimpleNamespace(name="id", type="string")],
            preview={"preview": [{"values": [{"value0": "id", "value1": "C0001"}]}]},
        )
    )
    mock_project.get_feature_store.return_value.get_data_source.return_value = source

    result = CliRunner().invoke(
        cli, ["datasource", "preview", "sales_s3", "--table", "customers.csv"]
    )

    assert result.exit_code == 0, result.output
    assert "C0001" in result.output
    listed[0].get_data.assert_called_once()


def test_datasource_preview_refuses_a_file_of_that_name_at_another_path(mock_project):
    source, listed = _files("customers")
    listed[0].path = "retail/customers.csv"
    listed[0].get_data = mock.MagicMock(return_value=None)
    mock_project.get_feature_store.return_value.get_data_source.return_value = source

    def preview(table):
        return CliRunner().invoke(
            cli, ["datasource", "preview", "sales_s3", "--table", table]
        )

    for other in ("wholesale/customers.csv", "customers.parquet"):
        result = preview(other)
        assert result.exit_code == 1
        assert f"Table '{other}' not found in connector 'sales_s3'." in result.output
    listed[0].get_data.assert_not_called()

    assert preview("customers.csv").exit_code == 0
    listed[0].get_data.assert_called_once()


@pytest.mark.parametrize(
    ("kind", "reason"),
    [
        ("S3", "Table 'clients.csv' not found in connector 'sales_s3'."),
        ("REST", "error 270136."),
    ],
)
def test_datasource_preview_names_the_listed_tables_when_the_name_is_not_one(
    mock_project, kind, reason
):
    source, _ = _files("customers", "orders")
    source.storage_connector.type = kind
    source.get_data = mock.MagicMock(side_effect=RuntimeError("HTTP 400, error 270136"))
    mock_project.get_feature_store.return_value.get_data_source.return_value = source

    with mock.patch("copy.copy", lambda ds: ds):
        result = CliRunner().invoke(
            cli, ["datasource", "preview", "sales_s3", "--table", "clients.csv"]
        )

    assert result.exit_code != 0
    assert (
        f"{reason} It lists no table 'clients.csv'; its tables: customers, orders."
        in result.output
    )


def test_the_hint_names_a_table_with_its_schema():
    from hopsworks.cli.commands.datasource import _unlisted_hint

    source = _listing("sales", "archive")
    listed = source.get_tables()
    assert _unlisted_hint([("order", source)], listed) == (
        " It lists no table 'order'; its tables: archive.orders, sales.orders."
    )


def test_ingest_on_a_source_that_cannot_be_ingested_says_so_and_names_the_mount(
    mock_project,
):
    fs = mock_project.get_feature_store.return_value
    fs.get_data_source.return_value = DataSource(storage_connector=mock.MagicMock())
    fs.create_feature_group.side_effect = RuntimeError(
        "Sink cannot be enabled for storage connector type 'S3'. Supported connector types: CRM."
    )
    result = CliRunner().invoke(
        cli,
        ["fg", "ingest", "customers", "--connector", "sales_s3", "--table", "customers"]
        + ["--primary-key", "id", "--no-wait"],
    )
    assert result.exit_code != 0
    assert "Hopsworks does not ingest from this data source" in result.output
    assert "storage connector type 'S3'" in result.output
    assert "hops fg create-external" in result.output


def _update_online(mock_project, cls):
    # Autospec keeps the SDK's insert signature, so a keyword the class does not take fails.
    fg = mock.create_autospec(cls, instance=True)
    fg.name = "customers"
    fg.version = 1
    fg.online_enabled = False
    fg._feature_group_engine = mock.MagicMock()
    fg.read.return_value = pd.DataFrame({"id": [1, 2, 3]})
    mock_project.get_feature_store.return_value.get_feature_group.return_value = fg
    from hsfs import engine
    from hsfs.engine import python

    with mock.patch.object(engine, "_get_instance", return_value=python.Engine()):
        result = CliRunner().invoke(
            cli, ["fg", "update", "customers", "--version", "1", "--online"]
        )
    return result, fg


def test_update_online_copies_an_external_groups_rows_through_its_own_insert(
    mock_project,
):
    result, fg = _update_online(mock_project, ExternalFeatureGroup)
    assert result.exit_code == 0, result.output
    assert "Copied 3 offline rows online" in result.output
    rows = fg.insert.call_args.args[0]
    assert list(rows["id"]) == [1, 2, 3]
    assert fg.insert.call_args.kwargs == {
        "write_options": {"wait_for_online_ingestion": True}
    }


def test_update_online_copies_a_managed_groups_rows_to_online_storage_only(
    mock_project,
):
    result, fg = _update_online(mock_project, FeatureGroup)
    assert result.exit_code == 0, result.output
    assert "Copied 3 offline rows online" in result.output
    assert fg.insert.call_args.kwargs == {
        "storage": "online",
        "write_options": {"wait_for_online_ingestion": True},
    }


def _mounted_customers(mock_project, monthly_spend, mocker):
    """A real external group whose monthly_spend is declared decimal(10,2), as the Neon mount declares it.

    Only the REST call that switches online and the Kafka write are replaced: the read
    rows go through the SDK's own insert and its schema check.
    """
    from hsfs import engine
    from hsfs.engine import python
    from hsfs.feature import Feature

    mocker.patch.object(engine, "_get_instance", return_value=python.Engine())
    fg = ExternalFeatureGroup(
        name="customers",
        version=1,
        featurestore_id=67,
        primary_key=["customer_id"],
        id=3642,
        features=[
            Feature("customer_id", "bigint", primary=True),
            Feature("monthly_spend", "decimal(10,2)"),
        ],
        online_enabled=False,
    )
    fg._feature_group_engine._feature_group_api = mock.MagicMock()
    # No expectation suite on the group.
    mocker.patch.object(
        fg._expectation_suite_engine._expectation_suite_api, "_get", return_value=None
    )

    def switch_online(instance, copy, parameter, value):
        instance._online_enabled = value

    fg._feature_group_engine._feature_group_api._update_metadata.side_effect = (
        switch_online
    )
    # fg.read() hands decimals over as Decimal objects, whose type pyarrow infers from the values.
    mocker.patch.object(
        fg,
        "read",
        return_value=pd.DataFrame(
            {"customer_id": [1, 2], "monthly_spend": monthly_spend}
        ),
    )
    save = mocker.patch.object(python.Engine, "_save_dataframe", return_value=None)
    mock_project.get_feature_store.return_value.get_feature_group.return_value = fg
    result = CliRunner().invoke(
        cli, ["fg", "update", "customers", "--version", "1", "--online"]
    )
    return result, fg, save


def test_update_online_casts_an_external_groups_decimals_to_its_declared_precision(
    mock_project, mocker
):
    import pyarrow as pa

    spend = [Decimal("91.63"), Decimal("1204.50")]
    result, fg, save = _mounted_customers(mock_project, spend, mocker)
    assert result.exit_code == 0, result.output
    assert "Copied 2 offline rows online" in result.output
    assert fg.online_enabled
    frame = save.call_args.kwargs["dataframe"]
    assert pa.Schema.from_pandas(frame, preserve_index=False).field(
        "monthly_spend"
    ).type == pa.decimal128(10, 2)
    assert list(frame["monthly_spend"]) == spend


@pytest.mark.parametrize(
    ("monthly_spend", "error"),
    [
        # 11 digits do not fit decimal(10,2): the cast refuses them.
        (
            [Decimal("91.63"), Decimal("123456789.99")],
            "monthly_spend: Decimal value does not fit",
        ),
        # Text is no type the cast takes: the SDK's schema check refuses it.
        (["91.63", "1204.50"], "monthly_spend (expected type: 'decimal(10,2)'"),
    ],
    ids=["decimal-overflow", "string-for-decimal"],
)
def test_update_online_leaves_the_group_offline_when_its_rows_cannot_be_copied(
    mock_project, mocker, monthly_spend, error
):
    result, fg, save = _mounted_customers(mock_project, monthly_spend, mocker)
    assert result.exit_code != 0
    assert "Could not copy the offline rows of feature group 'customers' v1" in (
        result.output
    )
    assert error in result.output
    assert not fg.online_enabled
    fg._feature_group_engine._feature_group_api._update_metadata.assert_not_called()
    save.assert_not_called()


def test_the_cast_of_the_online_copy_keeps_its_hsfs_name_and_arguments():
    """`fg update --online` casts through hsfs's private `DeltaEngine._cast_to_declared_types`.

    A rename or a new argument in hsfs must fail here, not silently drop the cast.
    """
    import inspect

    from hsfs.core.delta_engine import DeltaEngine

    assert isinstance(
        inspect.getattr_static(DeltaEngine, "_cast_to_declared_types"), staticmethod
    )
    assert list(inspect.signature(DeltaEngine._cast_to_declared_types).parameters) == [
        "dataset",
        "feature_group",
    ]


def _previewing(fs, *names, raises=None):
    from hsfs.core.data_source_data import DataSourceData

    connector = fs.get_data_source.return_value.storage_connector
    if raises is not None:
        connector.get_data.side_effect = raises
    else:
        connector.get_data.return_value = DataSourceData(
            features=[{"name": n, "type": "string"} for n in names]
        )
    return connector


def _incremental(cursor):
    return _ingest_args("--strategy", "incremental-timestamp", "--cursor", cursor)


def test_ingest_refuses_a_cursor_the_source_does_not_return(mock_project):
    fs = _ingest_project(mock_project)
    _previewing(fs, "journey_id", "stop_area_id", "expected")
    result = CliRunner().invoke(cli, _incremental("polled_at"))
    assert result.exit_code == 2
    output = " ".join(result.output.split())
    assert "--cursor polled_at is not a field the source returns" in output
    assert "(fields: journey_id, stop_area_id, expected)" in output
    assert "use --strategy append" in output
    fs.create_feature_group.assert_not_called()


@pytest.mark.parametrize(
    "fields, cursor",
    [
        (["id", "updated_at"], "updated_at"),
        (["id", "updatedAt"], "updatedAt"),
        (["id", "updated_at"], "updatedAt"),
        (["id", "meta__updated_at", "meta"], "meta.updated_at"),
    ],
)
def test_ingest_saves_a_cursor_the_source_returns_after_one_preview(
    mock_project, fields, cursor
):
    fs = _ingest_project(mock_project)
    connector = _previewing(fs, *fields)
    order = mock.Mock()
    order.attach_mock(connector.get_data, "preview")
    order.attach_mock(fs.create_feature_group, "create")
    result = CliRunner().invoke(cli, _incremental(cursor))
    assert result.exit_code == 0, result.output
    # One read before the save; the save's own read is served from the backend's cache.
    assert [c[0] for c in order.mock_calls if c[0] in ("preview", "create")] == [
        "preview",
        "create",
    ]


@pytest.mark.parametrize("raises", [None, RuntimeError("schema fetch failed")])
def test_ingest_leaves_an_empty_or_failed_preview_to_the_save(mock_project, raises):
    fs = _ingest_project(mock_project)
    _previewing(fs, raises=raises)
    result = CliRunner().invoke(cli, _incremental("polled_at"))
    assert result.exit_code == 0, result.output
    fs.create_feature_group.assert_called_once()


@pytest.mark.parametrize("strategy", [[], ["--strategy", "append"]])
def test_ingest_without_a_cursor_reads_no_preview(mock_project, strategy):
    fs = _ingest_project(mock_project)
    _saved_job_config(
        mock_project,
        {"loadingStrategy": "FULL_LOAD", "fullLoadConfig": {"append": True}},
    )
    connector = _previewing(fs, "id")
    result = CliRunner().invoke(cli, _ingest_args(*strategy))
    assert result.exit_code == 0, result.output
    connector.get_data.assert_not_called()
