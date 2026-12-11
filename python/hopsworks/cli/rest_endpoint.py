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
"""The endpoint a REST data source reads, for ``hops datasource preview`` and ``hops fg ingest``."""

from __future__ import annotations

import json
import re
from typing import Any

import click


_PAGINATIONS = (
    "auto",
    "single_page",
    "json_link",
    "header_link",
    "header_cursor",
    "offset",
    "page_number",
    "cursor",
)


def options(func):
    """The options that name a REST source's endpoint, for preview and fg ingest."""
    options = [
        click.option(
            "--endpoint",
            help=(
                "REST source only: the endpoint to read, relative to the source's base URL "
                "(v1/issues). --table then names the table, by default the endpoint's last part."
            ),
        ),
        click.option(
            "--param",
            "params",
            multiple=True,
            metavar="KEY=VALUE",
            help="Query parameter of the endpoint (repeat it).",
        ),
        click.option(
            "--pagination",
            type=click.Choice(_PAGINATIONS),
            help="How the endpoint pages its results. Default: auto, which detects it.",
        ),
        click.option(
            "--pagination-option",
            "pagination_options",
            multiple=True,
            metavar="KEY=VALUE",
            help=(
                "A setting of the pagination type (repeat it), as the SDK names it: "
                "json_link needs next_url_path=<path>; offset takes limit=100, page_number "
                "page_param=page, cursor cursor_path=meta.next."
            ),
        ),
    ]
    for option in reversed(options):
        func = option(func)
    return func


def _pairs(values: tuple[str, ...], flag: str, typed: bool = False) -> dict[str, Any]:
    """KEY=VALUE options as a dict; typed values read numbers and booleans as JSON."""
    pairs: dict[str, Any] = {}
    for item in values:
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise click.UsageError(f"{flag} takes KEY=VALUE, got '{item}'.")
        if typed:
            try:
                parsed = json.loads(value)
                value = parsed if isinstance(parsed, (bool, int, float)) else value
            except ValueError:
                pass
        pairs[key] = value
    return pairs


def endpoint_table(endpoint: str) -> str:
    """A table name from an endpoint's last path part (v1/website-stats to website_stats)."""
    last = endpoint.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
    name = re.sub(r"[^a-z0-9_]+", "_", last.lower()).strip("_")
    return name or "rest"


def with_endpoint(
    ds: Any,
    endpoint: str | None,
    params: tuple[str, ...],
    pagination: str | None,
    pagination_options: tuple[str, ...],
) -> Any:
    """``ds`` reading ``endpoint`` of its REST source; unchanged without --endpoint."""
    if endpoint is None:
        if params or pagination or pagination_options:
            raise click.UsageError(
                "--param, --pagination and --pagination-option go with --endpoint."
            )
        return ds
    from hopsworks_common.core.rest_endpoint import (  # noqa: PLC0415 - SDK loaded on use
        PaginationConfig,
        RestEndpointConfig,
    )
    from hsfs.storage_connector import StorageConnector  # noqa: PLC0415

    kind = getattr(getattr(ds, "storage_connector", None), "type", None)
    if kind != StorageConnector.REST:
        raise click.UsageError(
            f"--endpoint is for a REST data source; this one is {kind or 'not REST'}."
        )
    try:
        paging = PaginationConfig.from_type(
            pagination or "auto",
            **_pairs(pagination_options, "--pagination-option", typed=True),
        )
    except TypeError as exc:
        raise click.UsageError(
            f"--pagination {pagination}: {exc}. Pass its settings with --pagination-option KEY=VALUE."
        ) from exc
    ds.rest_endpoint = RestEndpointConfig(
        relative_url=endpoint.lstrip("/"),
        query_params=_pairs(params, "--param"),
        pagination_config=paging,
    )
    return ds
