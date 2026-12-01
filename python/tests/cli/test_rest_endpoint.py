#
#   Copyright 2026 Hopsworks AB
#
#   Licensed under the Apache License, Version 2.0 (the "License");
#   you may not use this file except in compliance with the License.
#   You may obtain a copy of the License at
#
#       http://www.apache.org/licenses/LICENSE-2.0
#
#   Unless required by applicable law or agreed to in writing, software
#   distributed under the License is distributed on an "AS IS" BASIS,
#   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#   See the License for the specific language governing permissions and
#   limitations under the License.
#
"""A REST data source's endpoint, named on `hops datasource preview` and `hops fg ingest`."""

from __future__ import annotations

from types import SimpleNamespace
from unittest import mock

import pytest
from click.testing import CliRunner
from hopsworks.cli import rest_endpoint
from hopsworks.cli.commands import datasource as ds
from hopsworks.cli.commands import fg as fg_cmd
from hopsworks.cli.main import cli
from hopsworks_common.core.rest_endpoint import (
    AutoPaginationConfig,
    JsonLinkPaginationConfig,
    OffsetPaginationConfig,
)
from hsfs.core.data_source import DataSource
from hsfs.storage_connector import StorageConnector


def _source(kind: str = StorageConnector.REST) -> DataSource:
    source = DataSource()
    source.storage_connector = SimpleNamespace(type=kind, get_tables=lambda **_: [])
    return source


def _preview(argv: list[str], source: DataSource | None = None):
    fs = mock.MagicMock()
    fs.get_data_source.return_value = source or _source()
    data = SimpleNamespace(
        features=[SimpleNamespace(name="day", type="string")], preview=[]
    )
    with (
        mock.patch.object(ds.session, "get_feature_store", return_value=fs),
        mock.patch.object(ds, "_read_previews", return_value=[data]) as read,
    ):
        result = CliRunner().invoke(cli, ["datasource", "preview", "umami", *argv])
    return result, read


def test_preview_reads_the_named_endpoint_with_its_params_and_pagination():
    result, read = _preview(
        [
            "--endpoint",
            "/api/websites/abc/stats",
            "--param",
            "startAt=1700000000000",
            "--param",
            "unit=day",
            "--pagination",
            "offset",
            "--pagination-option",
            "limit=100",
        ]
    )

    assert result.exit_code == 0, result.output
    (reads,) = read.call_args.args[1:]
    (one,) = reads
    assert one.table == "stats"
    endpoint = one.rest_endpoint
    assert endpoint.relative_url == "api/websites/abc/stats"
    assert {(p.name, p.value) for p in endpoint.query_params} == {
        ("startAt", "1700000000000"),
        ("unit", "day"),
    }
    assert isinstance(endpoint.pagination_config, OffsetPaginationConfig)
    assert endpoint.pagination_config.to_dict()["limit"] == 100


def test_preview_pages_automatically_and_takes_the_table_name_given():
    result, read = _preview(["--endpoint", "v1/issues", "--table", "open_issues"])

    assert result.exit_code == 0, result.output
    (one,) = read.call_args.args[1]
    assert one.table == "open_issues"
    assert isinstance(one.rest_endpoint.pagination_config, AutoPaginationConfig)


def test_a_pagination_type_with_a_required_setting_names_the_option():
    result, read = _preview(["--endpoint", "v1/issues", "--pagination", "json_link"])

    assert result.exit_code == 2
    assert "--pagination-option" in result.output
    read.assert_not_called()
    result, read = _preview(
        [
            "--endpoint",
            "v1/issues",
            "--pagination",
            "json_link",
            "--pagination-option",
            "next_url_path=links.next",
        ]
    )
    assert result.exit_code == 0, result.output
    assert isinstance(
        read.call_args.args[1][0].rest_endpoint.pagination_config,
        JsonLinkPaginationConfig,
    )


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--table", "t", "--param", "a=1"], "go with --endpoint"),
        (["--endpoint", "v1/x", "--param", "novalue"], "--param takes KEY=VALUE"),
        (["--endpoint", "v1/x", "--table", "a", "--table", "b"], "one endpoint"),
    ],
)
def test_preview_refuses_endpoint_options_that_cannot_apply(argv, message):
    result, read = _preview(argv)

    assert result.exit_code == 2 and message in result.output
    read.assert_not_called()


def test_an_endpoint_on_a_source_that_is_not_rest_is_refused():
    result, read = _preview(["--endpoint", "v1/x"], _source(StorageConnector.SNOWFLAKE))

    assert (
        result.exit_code == 2
        and "--endpoint is for a REST data source" in result.output
    )
    read.assert_not_called()


def test_ingest_copies_the_named_endpoint_into_a_feature_group():
    fs = mock.MagicMock()
    fs.get_data_source.return_value = _source()
    with (
        mock.patch.object(fg_cmd.session, "get_feature_store", return_value=fs),
        mock.patch.object(fg_cmd, "_ingest") as ingest,
        mock.patch.object(fg_cmd, "_run_ingest"),
    ):
        result = CliRunner().invoke(
            cli,
            [
                "fg",
                "ingest",
                "website_stats",
                "--connector",
                "umami",
                "--endpoint",
                "api/websites/abc/website-stats",
                "--param",
                "unit=day",
                "--primary-key",
                "day",
            ],
        )

    assert result.exit_code == 0, result.output
    source = ingest.call_args.args[7]
    assert source.table == "website_stats"
    assert source.rest_endpoint.relative_url == "api/websites/abc/website-stats"
    assert [(p.name, p.value) for p in source.rest_endpoint.query_params] == [
        ("unit", "day")
    ]


def test_ingest_without_a_table_or_an_endpoint_is_refused():
    result = CliRunner().invoke(
        cli, ["fg", "ingest", "x", "--connector", "umami", "--primary-key", "id"]
    )

    assert result.exit_code == 2 and "--endpoint for a REST source" in result.output


@pytest.mark.parametrize(
    ("endpoint", "table"),
    [
        ("v1/issues", "issues"),
        ("/api/websites/abc/website-stats/", "website_stats"),
        ("v2/Events?limit=5", "events"),
        ("/", "rest"),
    ],
)
def test_the_table_name_comes_from_the_endpoint_last_part(endpoint, table):
    assert rest_endpoint.endpoint_table(endpoint) == table


def _create_rest(argv: list[str]):
    with mock.patch.object(ds, "_create_connector") as create:
        result = CliRunner().invoke(
            cli, ["datasource", "create", "rest", "umami", *argv]
        )
    return result, create


def test_an_api_key_goes_in_the_header_or_query_parameter_the_source_names():
    result, create = _create_rest(
        [
            "--base-url",
            "https://api.umami.is/v1",
            "--auth-type",
            "API_KEY",
            "--api-key",
            "k3y",
            "--api-key-name",
            "x-umami-api-key",
            "--api-key-location",
            "header",
        ]
    )

    assert result.exit_code == 0, result.output
    auth = create.call_args.args[1]["authConfig"]
    assert auth["name"] == "x-umami-api-key"
    assert auth["location"] == "header"


def test_an_api_key_name_is_refused_with_another_auth_type():
    result, create = _create_rest(
        [
            "--base-url",
            "https://api.example.com",
            "--auth-type",
            "BEARER_TOKEN",
            "--bearer-token",
            "t",
            "--api-key-name",
            "x-key",
        ]
    )

    assert result.exit_code == 2 and "--api-key-name" in result.output
    create.assert_not_called()


def test_the_sdk_reads_and_writes_an_api_key_name_and_location():
    from hsfs.storage_connector import RestConnectorAuthConfig

    config = RestConnectorAuthConfig(
        auth_type="API_KEY", api_key="k3y", name="x-umami-api-key", location="header"
    )

    assert config.to_dict()["name"] == "x-umami-api-key"
    assert config.to_dict()["location"] == "header"
    # A key a newer backend adds does not break an older client's read.
    assert (
        RestConnectorAuthConfig(
            auth_type="API_KEY", api_key="k", future_field=1
        ).to_dict()["apiKey"]
        == "k"
    )
