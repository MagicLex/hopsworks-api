"""``hops fg`` — feature group commands (read + write).

Covers the full feature-group surface: ``list``, ``info``, ``preview``,
``features`` (reads) plus ``create``, ``create-external``, ``insert``,
``derive``, ``append-features``, ``delete``, ``stats``, ``search``,
``keywords``/``add-keyword``/``remove-keyword`` (plain labels) and
``tags``/``add-tag``/``remove-tag`` (name/value pairs). All operations go
through the SDK in-process so Hopsworks domain logic is invoked directly, with
no subprocess hop.
"""

from __future__ import annotations

import copy
import json
import math
import random
import re
import sys
import threading
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from functools import cache
from itertools import islice
from pathlib import Path
from typing import TYPE_CHECKING, Any

import click
from hopsworks.cli import joinspec, lineage, output, rest_endpoint, session, versions
from hopsworks.cli.commands.alert import fg_alert_group
from hopsworks.cli.commands.embed import fg_embed_group
from hopsworks.cli.commands.job import _ts_label, _ts_or_none
from hopsworks.cli.commands.parse import fg_parse_group


if TYPE_CHECKING:
    from collections.abc import Callable


# The units `pandas.read_json` tries for epoch numbers, in its order, in nanoseconds.
_EPOCH_UNITS = {"s": 10**9, "ms": 10**6, "us": 10**3, "ns": 1}


@click.group("fg")
@click.option("--featurestore", help="Look up existing feature groups in this store.")
@click.pass_context
def fg_group(ctx: click.Context, featurestore: str | None) -> None:
    """Feature groups: tables of features.

    \f
    Args:
        ctx: The active CLI context.
        featurestore: Store used to resolve existing feature groups.
    """
    ctx.meta["fg_featurestore"] = featurestore


@fg_group.group("feature")
def fg_feature_group() -> None:
    """Columns of a feature group."""


@fg_group.group("stats")
def fg_stats_group() -> None:
    """Descriptive statistics of a feature group."""


@fg_group.group("tag")
def fg_tag_group() -> None:
    """Tags (name/value pairs) on a feature group."""


@fg_group.group("keyword")
def fg_keyword_group() -> None:
    """Keywords (plain labels) on a feature group."""


fg_group.add_command(fg_alert_group)
fg_group.add_command(fg_embed_group)
fg_group.add_command(fg_parse_group)


@fg_group.command("list")
@click.option(
    "--type",
    "fg_types",
    multiple=True,
    type=click.Choice(["managed", "stream", "external", "spine"]),
    help="Only list feature groups of this type; repeat for several.",
)
@click.pass_context
def fg_list(ctx: click.Context, fg_types: tuple[str, ...]) -> None:
    """List feature groups in every accessible store.

    `hops fg --featurestore` narrows the list to one store.

    Includes feature groups in shared feature stores (as the UI does). The
    STORE column shows which feature store each one lives in. ACCESS is your
    own access state on an external feature group whose data source takes
    provided credentials, and `-` for every other feature group. CREATED is
    when the group was created, in UTC.
    Every type is listed unless `--type` narrows it.

    \f
    Args:
        ctx: Click context.
        fg_types: Types to keep; all when empty.
    """
    stores = session.get_accessible_feature_stores(ctx)
    chosen = ctx.meta.get("fg_featurestore")
    if chosen:
        stores = [fs for fs in stores if getattr(fs, "name", None) == chosen]
        if not stores:
            raise click.ClickException(
                f"No feature store {chosen!r} is accessible from this project."
            )
    rows = []
    for fs in stores:
        for fg in fs.get_feature_groups():
            if fg_types and _fg_type_label(fg) not in fg_types:
                continue
            rows.append(
                [
                    getattr(fg, "id", "?"),
                    getattr(fg, "name", "?"),
                    getattr(fg, "version", "?"),
                    _fg_type_label(fg),
                    "yes" if getattr(fg, "online_enabled", False) else "no",
                    _access_label(fg),
                    getattr(fs, "name", "?"),
                    _ts_label(getattr(fg, "created", None)),
                ]
            )
    output.print_table(
        ["ID", "NAME", "VERSION", "TYPE", "ONLINE", "ACCESS", "STORE", "CREATED"],
        rows,
    )


@fg_group.command("info")
@click.argument("name")
@click.option("--version", type=int, help="Feature group version; defaults to latest.")
@click.option(
    "--featurestore",
    help="Pin lookup to this feature store by name (for shared/ambiguous names).",
)
@click.pass_context
def fg_info(
    ctx: click.Context, name: str, version: int | None, featurestore: str | None
) -> None:
    """Print metadata for a single feature group.

    \f
    Args:
        ctx: Click context.
        name: Feature group name.
        version: Specific version to inspect; latest if omitted.
        featurestore: Pin lookup to this feature store by name.
    """
    fg = _get_fg(ctx, name, version, featurestore)
    own_store = session.get_feature_store(ctx).name
    store = getattr(fg, "feature_store_name", None)
    shared = store is not None and store != own_store
    size_error = None
    connector_store = _connector_store(fg)
    try:
        size = (
            None
            if connector_store
            else _offline_size(session.get_project(ctx).get_dataset_api(), fg)
        )
        size_label = f"{_human_bytes(size[0])} ({size[1]} files)" if size else "-"
        if connector_store:
            size_label = f"not read (files on the data source {connector_store})"
    except click.ClickException as exc:
        size, size_label = None, exc.message
        if shared and versions.error_code(exc.__cause__) == str(
            versions.DATASET_NOT_FOUND
        ):
            size_label = "unavailable (shared feature store)"
        else:
            size_error = exc.message
    sql_table = _sql_table(fg, own_store)
    if output.JSON_MODE:
        error = {"offline_size_error": size_error} if size_error else {}
        output.print_json(
            {
                **_fg_to_dict(fg),
                "sql_table": sql_table,
                "offline_size_bytes": size[0] if size else None,
                **error,
            }
        )
        if size_error:
            # The rest was printed; the exit code says a read failed.
            ctx.exit(1)
        return
    rows = [
        ["ID", getattr(fg, "id", "?")],
        ["Name", getattr(fg, "name", "?")],
        ["Version", getattr(fg, "version", "?")],
        ["Type", _fg_type_label(fg)],
        ["Online", "yes" if getattr(fg, "online_enabled", False) else "no"],
        ["Created", _ts_label(getattr(fg, "created", None))],
        ["Table format", getattr(fg, "time_travel_format", None) or "-"],
        ["SQL table", sql_table or "-"],
        [
            "Offline size",
            size_label,
        ],
        ["Primary key", ", ".join(getattr(fg, "primary_key", []) or []) or "-"],
        ["Event time", getattr(fg, "event_time", None) or "-"],
        ["Description", output.first_line(getattr(fg, "description", ""))],
        ["Tags", output.format_mapping(output.read_tags(fg))],
    ]
    embeddings = _embeddings(fg)
    if embeddings:
        described = [
            f"{e['name']} ({e['dimension']}, {e['similarity_function_type']})"
            for e in embeddings
        ]
        rows.append(["Embeddings", ", ".join(described)])
    source = _source_to_dict(fg)
    if source is not None:
        rows += [[_SOURCE_LABELS[k], v or "-"] for k, v in source.items()]
        rows.append(["Access", _access_label(fg)])
    rows += _location_rows(fg)
    output.print_table(["FIELD", "VALUE"], rows)
    if size_error:
        raise click.ClickException(size_error)


def _location_rows(fg: Any) -> list[list[Any]]:
    """The data source and location of a managed group whose files are on a data source."""
    connector_store = _connector_store(fg)
    if not connector_store:
        return []
    return [["Data source", connector_store], ["Location", fg.location]]


@fg_group.command("test-access")
@click.argument("name")
@click.option("--version", type=int, help="Feature group version; defaults to latest.")
@click.option(
    "--featurestore",
    help="Pin lookup to this feature store by name (for shared/ambiguous names).",
)
@click.pass_context
def fg_test_access(
    ctx: click.Context, name: str, version: int | None, featurestore: str | None
) -> None:
    """Test your access to an external feature group's source.

    Runs the check now, as you, and shows the stored state (OK, NO_CREDENTIALS,
    INVALID_CREDENTIALS, NO_ACCESS or ERROR). Add your credentials with
    `hops datasource credentials set <data source>` first when the state is
    NO_CREDENTIALS.

    \f
    Args:
        ctx: Click context.
        name: Feature group name.
        version: Specific version to test; latest if omitted.
        featurestore: Pin lookup to this feature store by name.
    """
    fg = _get_fg(ctx, name, version, featurestore)
    if not hasattr(fg, "test_data_source_access"):
        raise click.ClickException(
            f"Feature group '{name}' is not an external feature group; only those read "
            "through a data source."
        )
    try:
        access = fg.test_data_source_access()
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not test access to feature group '{name}': {exc}"
        ) from exc
    if output.JSON_MODE:
        output.print_json(access)
        return
    rows = [
        ["Status", access.get("status", "?")],
        ["Error code", access.get("error_code") or "-"],
        ["Message", access.get("message") or "-"],
        ["Checked at", output.format_ts(access.get("checked_at"))],
    ]
    output.print_table(["FIELD", "VALUE"], rows)


@fg_group.command("preview")
@click.argument("name")
@click.option("--version", type=int, help="Feature group version; defaults to latest.")
@click.option(
    "--limit",
    "n",
    type=click.IntRange(min=0),
    default=10,
    show_default=True,
    help="Number of rows.",
)
@click.option(
    "--online", is_flag=True, help="Read from the online store (default: offline)."
)
@click.option(
    "--featurestore",
    help="Pin lookup to this feature store by name (for shared/ambiguous names).",
)
@click.option(
    "--columns",
    help="Comma-separated columns to show (projection); useful to skip wide "
    "embedding/array columns.",
)
@click.pass_context
def fg_preview(
    ctx: click.Context,
    name: str,
    version: int | None,
    n: int,
    online: bool,
    featurestore: str | None,
    columns: str | None,
) -> None:
    """Show the first rows of a feature group.

    Wide array/struct columns (embeddings, nested arrays) are collapsed to a
    `[len=N] head…` preview in the table view so one row stays one line; use
    `--columns` to project, or `--json` for the untruncated values.

    \f
    Args:
        ctx: Click context.
        name: Feature group name.
        version: Specific version to read.
        n: Number of rows to fetch.
        online: When True, read from the online store.
        featurestore: Pin lookup to this feature store by name.
        columns: Optional comma-separated column projection.
    """
    import pandas as pd  # noqa: PLC0415 - pandas import cost is high

    fg = _get_fg(ctx, name, version, featurestore)
    query = fg.select_all()
    wanted = None
    if columns:
        wanted = [c.strip() for c in columns.split(",") if c.strip()]
        if len(set(wanted)) != len(wanted):
            raise click.BadParameter(
                "Preview column names must be unique.",
                param_hint="--columns",
            )
        known = {f.name for f in fg.features}
        missing = [c for c in wanted if c not in known]
        if missing:
            raise click.BadParameter(
                f"Unknown column(s): {', '.join(missing)}", param_hint="--columns"
            )
        query = fg.select(wanted)
    if n == 0:
        output.print_table(wanted or [f.name for f in fg.features], [])
        return
    try:
        # show() pushes the limit into the query, so a ten-row preview of a
        # large table reads ten rows rather than the whole group.
        shown = query.show(n, online=online)
        if isinstance(shown, pd.DataFrame):
            df = shown
        else:
            # The online vector-index path returns plain rows, named as the selected features.
            names = [f.name for f in query._left_features] or None
            df = pd.DataFrame(shown, columns=names)
    except Exception as exc:  # noqa: BLE001 - SDK raises a bag of types
        raise click.ClickException(f"Could not read feature group: {exc}") from exc
    # The online vector-index read ignores the query's selection.
    if wanted:
        df = df[wanted]

    output.print_frame(df, format_cell=_truncate_cell)


@fg_feature_group.command("list")
@click.argument("name")
@click.option("--version", type=int, help="Feature group version; defaults to latest.")
@click.option(
    "--featurestore",
    help="Pin lookup to this feature store by name (for shared/ambiguous names).",
)
@click.pass_context
def fg_features(
    ctx: click.Context, name: str, version: int | None, featurestore: str | None
) -> None:
    """List the schema of a feature group.

    List the schema of a feature group (name, type, primary key).

    \f
    Args:
        ctx: Click context.
        name: Feature group name.
        version: Specific version to inspect.
        featurestore: Pin lookup to this feature store by name.
    """
    fg = _get_fg(ctx, name, version, featurestore)
    rows = []
    for f in getattr(fg, "features", []) or []:
        rows.append(
            [
                getattr(f, "name", "?"),
                getattr(f, "type", "?"),
                "yes" if getattr(f, "primary", False) else "",
                "yes" if getattr(f, "partition", False) else "",
                getattr(f, "description", "") or "",
            ]
        )
    output.print_table(["NAME", "TYPE", "PK", "PARTITION", "DESCRIPTION"], rows)


@fg_group.command("lineage")
@click.argument("name")
@click.option("--version", type=int, help="Feature group version; defaults to latest.")
@click.option(
    "--featurestore",
    help="Pin lookup to this feature store by name (for shared/ambiguous names).",
)
@click.pass_context
def fg_lineage(
    ctx: click.Context, name: str, version: int | None, featurestore: str | None
) -> None:
    """Show upstream and downstream lineage for a feature group.

    Upstream covers parent feature groups, the storage connector, and the
    data source.
    Downstream covers generated feature views and feature groups.

    \f
    Args:
        ctx: Click context.
        name: Feature group name.
        version: Specific version; latest if omitted.
        featurestore: Pin lookup to this feature store by name.
    """
    fg = _get_fg(ctx, name, version, featurestore)
    label = f"feature group {getattr(fg, 'name', name)} v{getattr(fg, 'version', '?')}"
    sections = [
        (
            "upstream",
            "parent_feature_group",
            lineage.fetch(fg.get_parent_feature_groups),
        ),
        (
            "upstream",
            "storage_connector",
            lineage.fetch(fg.get_storage_connector_provenance),
        ),
        ("upstream", "data_source", lineage.fetch(fg.get_data_source_provenance)),
        (
            "downstream",
            "feature_view",
            lineage.fetch(fg.get_generated_feature_views),
        ),
        (
            "downstream",
            "feature_group",
            lineage.fetch(fg.get_generated_feature_groups),
        ),
    ]
    lineage.render(label, sections)


def _fg_in_store(fs: Any, name: str, version: int | None, exact: bool) -> Any:
    """Resolve a feature group within one store, keeping permission and lookup errors visible."""
    if version is not None and version < 1:
        # Versions start at 1, and the SDK takes a version of 0 as no version.
        return None
    try:
        if version is not None:
            return fs._get_feature_group_in_store(name, version)
        return versions.feature_group(fs, name, None, exact=exact)
    except versions.AmbiguousVersionError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not look up feature group '{name}' in store '{fs.name}': {exc}"
        ) from exc


def _get_fg(
    ctx: click.Context,
    name: str,
    version: int | None,
    featurestore: str | None = None,
    exact: bool = False,
) -> Any:
    """Resolve a feature group across the project's accessible feature stores.

    Searches the project's own store first, then shared stores, so a shared
    feature group resolves just like a local one. ``featurestore`` pins the
    lookup to a single store by name when the same name exists in several.
    ``exact`` refuses a missing version when several exist.
    """
    if featurestore is None:
        featurestore = ctx.meta.get("fg_featurestore")
    own = session.get_feature_store(ctx)
    if featurestore is None or featurestore == own.name:
        fg = _fg_in_store(own, name, version, exact)
        if fg is not None:
            return fg

    shared_matches = {}
    if featurestore != own.name:
        shared = [
            fs for fs in session.get_accessible_feature_stores(ctx) if fs.id != own.id
        ]
        if featurestore is not None:
            shared = [fs for fs in shared if fs.name == featurestore]
            if not shared:
                raise click.ClickException(
                    f"Feature store '{featurestore}' is not accessible from this project."
                )
        for fs in shared:
            fg = _fg_in_store(fs, name, version, exact)
            if fg is not None:
                shared_matches[fs.name] = fg
    if len(shared_matches) == 1:
        return next(iter(shared_matches.values()))
    if shared_matches:
        names = ", ".join(sorted(shared_matches))
        raise click.ClickException(
            f"Feature group '{name}' exists in multiple shared stores: {names}. "
            "Choose one with `hops fg --featurestore STORE`."
        )
    label = f"'{name}'" if version is None else f"'{name}' version {version}"
    raise click.ClickException(
        f"Feature group {label} not found in any accessible feature store."
    )


def _source_store(ctx: click.Context) -> Any:
    """The feature store `hops fg --featurestore` names, or the project's own."""
    name = ctx.meta.get("fg_featurestore")
    if name is None:
        return session.get_feature_store(ctx)
    for fs in session.get_accessible_feature_stores(ctx):
        if getattr(fs, "name", None) == name:
            return fs
    raise click.ClickException(
        f"Feature store '{name}' is not accessible from this project."
    )


def _sql_table(fg: Any, own_store: str) -> str | None:
    """The table `hops sql` reads for this group, or None for an external or spine one.

    A group in another project's store needs that store as its schema, quoted since a
    generated store name can start with a digit.
    """
    if _fg_type_label(fg) in ("external", "spine") or _connector_store(fg):
        return None
    table = f"{fg.name}_{fg.version}"
    store = getattr(fg, "feature_store_name", None)
    return table if not store or store == own_store else f'"{store}".{table}'


def _connector_store(fg: Any) -> str | None:
    """The data source a managed group's files are on when that is not HopsFS, else None.

    Such a group has no directory in HopsFS and no table in the project's Trino catalog.
    """
    from urllib.parse import urlparse

    location = getattr(fg, "location", None)
    if not isinstance(location, str) or _fg_type_label(fg) in ("external", "spine"):
        return None
    scheme = urlparse(location).scheme.lower()
    if scheme in ("", "hdfs", "hopsfs"):
        return None
    connector = getattr(getattr(fg, "data_source", None), "storage_connector", None)
    name = getattr(connector, "name", None)
    return name if isinstance(name, str) and name else scheme


def _offline_size(dataset_api: Any, fg: Any) -> tuple[int, int] | None:
    """Bytes and file count under the offline table's directory, or None without one.

    Delta and Hudi keep the files of older versions until they are vacuumed, so
    this is an upper bound of what a read loads.
    """
    from urllib.parse import urlparse

    from hopsworks_common.core import inode

    location = getattr(fg, "location", None)
    if not isinstance(location, str) or _fg_type_label(fg) == "external":
        return None
    total, files, dirs = 0, 0, [urlparse(location).path]
    try:
        while dirs:
            path, offset = dirs.pop(), 0
            while True:
                count, entries = dataset_api._list_dataset_path(
                    path, inode.Inode, offset=offset
                )
                for e in entries:
                    if e.dir:
                        dirs.append(e.path)
                    else:
                        total += e.size or 0
                        files += 1
                offset += len(entries)
                if not entries or offset >= count:
                    break
    except Exception as exc:  # noqa: BLE001
        if versions.not_found(exc):
            return None  # no offline table yet (online only, or nothing inserted)
        raise click.ClickException(f"Offline size could not be read: {exc}") from exc
    return total, files


def _human_bytes(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} B"


def _fg_type_label(fg: Any) -> str:
    """Best-effort one-word type label: ``managed``, ``stream``, ``external``, ``spine``.

    Args:
        fg: A FeatureGroup, ExternalFeatureGroup, or SpineGroup instance.

    Returns:
        A short label suitable for table output.
    """
    cls = fg.__class__.__name__.lower()
    if "external" in cls:
        return "external"
    if "spine" in cls:
        return "spine"
    if getattr(fg, "stream", False):
        return "stream"
    return "managed"


def _access_label(fg: Any) -> str:
    access = getattr(fg, "data_source_access", None)
    if not isinstance(access, dict):
        return "-"
    return str(access.get("status", "-")).lower()


_SOURCE_LABELS = {
    "connector": "Connector",
    "query": "Query",
    "path": "Path",
    "database": "Database",
    "group": "Schema",
    "table": "Table",
    "data_format": "Data format",
}


def _source_to_dict(fg: Any) -> dict[str, Any] | None:
    """Where an external feature group reads from; None for other types."""
    if _fg_type_label(fg) != "external":
        return None
    ds = getattr(fg, "data_source", None)
    return {
        "connector": getattr(getattr(ds, "storage_connector", None), "name", None),
        "query": getattr(ds, "query", None),
        "path": getattr(ds, "path", None),
        "database": getattr(ds, "database", None),
        "group": getattr(ds, "group", None),
        "table": getattr(ds, "table", None),
        "data_format": getattr(fg, "data_format", None),
    }


def _ingest_command(fg: Any) -> str:
    """The `hops fg ingest` call that copies an external feature group's source into a table."""
    source = _source_to_dict(fg) or {}
    connector, table = source.get("connector"), source.get("table")
    return (
        "hops fg ingest <new name> "
        f"--connector {connector if isinstance(connector, str) and connector else '<its data source>'} "
        f"--table {table if isinstance(table, str) and table else '<its table>'} "
        "--primary-key <key>"
    )


def _fg_to_dict(fg: Any) -> dict[str, Any]:
    access = getattr(fg, "data_source_access", None)
    return {
        "id": getattr(fg, "id", None),
        "name": getattr(fg, "name", None),
        "version": getattr(fg, "version", None),
        "type": _fg_type_label(fg),
        "online_enabled": getattr(fg, "online_enabled", False),
        "created": _ts_or_none(getattr(fg, "created", None)),
        "table_format": getattr(fg, "time_travel_format", None),
        "data_source_access": access if isinstance(access, dict) else None,
        "source": _source_to_dict(fg),
        "primary_key": list(getattr(fg, "primary_key", []) or []),
        "event_time": getattr(fg, "event_time", None),
        "description": getattr(fg, "description", None),
        "tags": output.read_tags(fg),
        "embeddings": _embeddings(fg),
        "features": [
            {
                "name": getattr(f, "name", None),
                "type": getattr(f, "type", None),
                "primary": getattr(f, "primary", False),
                "partition": getattr(f, "partition", False),
                "description": getattr(f, "description", None),
            }
            for f in getattr(fg, "features", []) or []
        ],
        "location": fg.location if _connector_store(fg) else None,
    }


def _embeddings(fg: Any) -> list[dict[str, Any]]:
    """The embedding features of the vector index of `fg`, with their dimension and similarity function."""
    index = getattr(fg, "embedding_index", None)
    if index is None:
        return []
    return [
        {
            "name": embedding.name,
            "dimension": embedding.dimension,
            "similarity_function_type": embedding.similarity_function_type,
        }
        for embedding in index.get_embeddings()
    ]


# region Write commands


@fg_group.command("create")
@click.argument("name")
@click.option(
    "--version",
    type=int,
    help="Feature group version; backend auto-assigns if omitted.",
)
@click.option(
    "--primary-key",
    "primary_key",
    help="Comma-separated primary-key column names.",
)
@click.option(
    "--features",
    "features_spec",
    help='Comma-separated schema "name:type[:description]", e.g. "id:bigint:User id,amount:double". '
    "Types are Hive names: int is 32-bit, bigint 64-bit (Polars and pandas int64); a description holds no comma.",
)
@click.option("--event-time", "event_time", help="Name of the event-time column.")
@click.option(
    "--partition-key",
    "partition_key",
    help="Comma-separated partition column names.",
)
@click.option("--online", is_flag=True, help="Enable the online feature store.")
@click.option(
    "--embedding",
    "embedding_spec",
    help='Embedding feature spec, "col:dim[:metric]". Auto-enables online.',
)
@click.option(
    "--no-statistics",
    "no_statistics",
    is_flag=True,
    help="Compute no statistics on insert (statistics_config=False).",
)
@click.option("--description", default="", help="Free-form description.")
@click.option(
    "--data-source",
    "data_source_name",
    help="Store the offline data on this S3, GCS or ADLS data source, in a new folder "
    "hopsable/<name>_<8 hex>/ under its path. Deleting the feature group deletes that folder.",
)
@click.pass_context
def fg_create(
    ctx: click.Context,
    name: str,
    version: int | None,
    primary_key: str | None,
    features_spec: str | None,
    event_time: str | None,
    partition_key: str | None,
    online: bool,
    embedding_spec: str | None,
    no_statistics: bool,
    description: str,
    data_source_name: str | None,
) -> None:
    """Register a new feature group in the feature store.

    \f
    Args:
        ctx: Click context.
        name: Feature group name.
        version: Version; auto-assigned when omitted.
        primary_key: Comma-separated primary keys.
        features_spec: Comma-separated `name:type[:description]` items.
        event_time: Event-time column name.
        partition_key: Comma-separated partition keys.
        online: Whether to enable the online store.
        embedding_spec: `col:dim[:metric]` for a vector feature.
        no_statistics: Whether to turn statistics off.
        description: Free-form description.
        data_source_name: S3, GCS or ADLS data source to store the offline data on.
    """
    fs = session.get_feature_store(ctx)
    pk_list = _split_csv(primary_key)
    partition_list = _split_csv(partition_key)
    features = _build_features(features_spec)
    embedding_index = None
    if embedding_spec:
        embedding_index, emb_feature = _build_embedding(embedding_spec)
        features.append(emb_feature)
        online = True
    stored_on = (
        {"data_source": _fresh_location(fs, name, data_source_name)}
        if data_source_name
        else {}
    )

    try:
        with output.sdk_quiet():
            fg = fs.create_feature_group(
                name=name,
                version=version,
                description=description,
                online_enabled=online,
                primary_key=pk_list or None,
                partition_key=partition_list or None,
                event_time=event_time,
                features=features or None,
                embedding_index=embedding_index,
                **({"statistics_config": False} if no_statistics else {}),
                **stored_on,
            )
            fg.save()
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not create feature group: {exc}") from exc

    output.success(
        "✓ Created feature group %s v%s",
        getattr(fg, "name", name),
        getattr(fg, "version", "?"),
    )
    if output.JSON_MODE:
        output.print_json(_fg_to_dict(fg))


_STORING_SOURCES = ("S3", "GCS", "ADLS")


def _fresh_location(fs: Any, name: str, source_name: str) -> Any:
    """A data source at a new folder of `source_name`, so no file of the user is under it.

    Deleting the feature group deletes every object under its folder, so the folder is
    always drawn here and never chosen.
    """
    import secrets

    from hsfs.core.data_source import DataSource

    try:
        source = fs.get_data_source(source_name)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not find data source '{source_name}': {exc}"
        ) from exc
    connector = source.storage_connector
    kind = getattr(connector, "type", None)
    if kind not in _STORING_SOURCES:
        raise click.ClickException(
            f"{source_name} is a {kind} data source: a feature group stores its data "
            "on S3, GCS or ADLS only. Use `hops fg create-external` to read it in place."
        )
    return DataSource(
        storage_connector=connector, path=f"hopsable/{name}_{secrets.token_hex(4)}/"
    )


@fg_group.command("create-external")
@click.argument("name")
@click.option(
    "--connector", "connector_name", required=True, help="Storage connector name."
)
@click.option(
    "--query",
    "query",
    help="SQL query backing this feature group (data-warehouse sources).",
)
@click.option(
    "--path",
    "path",
    help=(
        "Object-storage path for data-lake sources, e.g. an S3 key for a single "
        "parquet file (`sales/2024.parquet`) or a prefix for a parquet directory "
        "(`sales/`). For a HopsFS source, the folder relative to its dataset "
        "(`hubspot_deals_1`)."
    ),
)
@click.option(
    "--data-format",
    "data_format",
    type=click.Choice(
        ["parquet", "delta", "hudi", "iceberg", "orc", "avro", "csv"],
        case_sensitive=False,
    ),
    help="Required for object-storage sources (e.g. `parquet` for an S3 source).",
)
@click.option(
    "--database",
    "database",
    help=(
        "Database to read from (overrides the connector default). For MongoDB this "
        "is the Mongo database name; for SQL/Snowflake/BigQuery the catalog."
    ),
)
@click.option(
    "--table",
    "table",
    help=(
        "Table or collection to read from (overrides the connector default). For "
        "MongoDB this is the collection name; for SQL the table name, as "
        "schema.table when the name is in several schemas."
    ),
)
@click.option(
    "--features",
    "features_spec",
    help='Schema "name:type[:description]", comma-separated, e.g. '
    '"id:bigint,city:string,amount:double". Optional: when omitted, the schema '
    "is read from the source (--query, --table). Types are Hive names: int is 32-bit, "
    "bigint 64-bit (Polars and pandas int64); a description holds no comma.",
)
@click.option(
    "--statistics/--no-statistics",
    "statistics",
    default=None,
    help=(
        "Compute statistics on save (starts a statistics job that reads the "
        "source). Default: the SDK default, which is on. Use --no-statistics "
        "for a quick look at a large source."
    ),
)
@click.option("--version", type=int, help="Feature group version.")
@click.option("--primary-key", "primary_key", help="Comma-separated primary keys.")
@click.option("--event-time", "event_time", help="Event-time column.")
@click.option(
    "--online",
    is_flag=True,
    help="Enable the online feature store; rows are then written with `fg insert`.",
)
@click.option("--description", default="", help="Free-form description.")
@click.pass_context
def fg_create_external(
    ctx: click.Context,
    name: str,
    connector_name: str,
    query: str | None,
    path: str | None,
    data_format: str | None,
    database: str | None,
    table: str | None,
    features_spec: str | None,
    statistics: bool | None,
    version: int | None,
    primary_key: str | None,
    event_time: str | None,
    online: bool,
    description: str,
) -> None:
    """Register a feature group that reads a data source.

    Mount with --no-statistics: statistics start a job that reads the whole source, and this
    command waits for it. Compute them later with `hops fg stats compute <name> --version <v>`.

    Exactly one source spec is required:

    \b
    - `--query` for SQL / data-warehouse sources (Snowflake, BigQuery,
      Redshift, SQL, SAP HANA, Unity Catalog).
    - `--path` + `--data-format` for object-storage sources (S3 parquet
      file or directory, ADLS, GCS) and HopsFS folders (parquet, csv, orc,
      Delta, Iceberg).
    - `--database` + `--table` for MongoDB collections.

    \f
    Args:
        ctx: Click context.
        name: Feature group name.
        connector_name: Storage connector to query.
        query: SQL backing the feature group (warehouse sources).
        path: Object-storage path (file or prefix) for data-lake sources.
        data_format: Required with `--path`; one of parquet/delta/hudi/orc/avro/csv.
        database: Database/collection-container override for the source.
        table: Table/collection override for the source.
        features_spec: Comma-separated ``name:type[:description]`` items.
        statistics: False turns statistics computation off; None keeps the SDK default.
        version: Version; auto-assigned when omitted.
        primary_key: Comma-separated primary keys.
        event_time: Event-time column.
        online: Whether to enable the online store.
        description: Free-form description.
    """
    if query and path:
        raise click.UsageError("Pass either --query or --path, not both.")
    if path == "":
        raise click.UsageError(
            "--path is empty: name a file or folder under the connector's path. "
            f"List them with `hops datasource tables {connector_name}`."
        )
    if not query and not path and not table:
        raise click.UsageError(
            "Provide one of --query (SQL sources), --path + --data-format "
            "(S3/ADLS/GCS), or --table (SQL, MongoDB)."
        )
    if path and not data_format:
        raise click.UsageError("--data-format is required when --path is set.")

    fs = session.get_feature_store(ctx)
    try:
        data_source = fs.get_data_source(connector_name)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not find data source '{connector_name}': {exc}"
        ) from exc
    connector = data_source.storage_connector
    if connector is not None and connector.type == "CRM":
        # A CRM group reads through the vendor's API on Spark only: no Python
        # read, preview or SQL works on it. Google Analytics lands in a report
        # sync dataset instead, and Hopsworks refuses an ingestion job on it.
        crm = getattr(connector.crm_type, "value", connector.crm_type)
        if str(crm).lower() == "google_analytics":
            raise click.UsageError(
                f"{connector_name} is a Google Analytics source: read its report sync. "
                f"`hops datasource info {connector_name}` names the dataset; mount its "
                f"`traffic` folder through a HopsFS data source (skill hops-data-sources, "
                f"google-sources.md)."
            )
        raise click.UsageError(
            f"{connector_name} is a CRM source: its rows cannot be read in place. "
            f"Copy them into a feature group: `hops fg ingest {name} --connector "
            f"{connector_name} --table <resource> --primary-key <cols> --no-statistics`; "
            f"`hops datasource tables {connector_name}` lists the resources."
        )

    if database is not None:
        data_source.database = database
    if table is not None:
        from hopsworks.cli.commands import (
            datasource as ds_cmd,  # noqa: PLC0415 - it imports fg
        )

        # The listed table carries its schema (public.orders); a bare name in several schemas is refused.
        data_source = ds_cmd._resolve_table(data_source, table, database)
    # The SDK ignores query and path passed next to a data source, so the
    # whole source spec goes on the data source itself.
    if query:
        data_source.query = query
    if path:
        data_source.path = path
        if connector is not None and connector.type == "HOPSFS":
            _check_hopsfs_path(session.get_project(ctx), connector, path)

    fg = None
    try:
        with output.sdk_quiet():
            fg = fs.create_external_feature_group(
                name=name,
                data_source=data_source,
                data_format=data_format.lower() if data_format else None,
                version=version,
                description=description,
                primary_key=_split_csv(primary_key) or None,
                event_time=event_time,
                online_enabled=online,
                features=_build_features(features_spec) or None,
                statistics_config=False if statistics is False else None,
            )
            fg.save()
    except Exception as exc:  # noqa: BLE001
        # save() registers the metadata first and computes statistics after, so
        # a failure in the second step leaves a usable feature group behind.
        if getattr(fg, "id", None) is None:
            raise click.ClickException(f"Could not create external FG: {exc}") from exc
        stats_error = exc
    else:
        stats_error = None

    output.success(
        "✓ Created external feature group %s v%s",
        getattr(fg, "name", name),
        getattr(fg, "version", "?"),
    )
    if stats_error is not None:
        output.warn("Statistics were not computed: %s", _reason(stats_error))
    if output.JSON_MODE:
        output.print_json(_fg_to_dict(fg))


_INGEST_STRATEGIES = {
    "full": "FULL_LOAD",
    "append": "FULL_LOAD",
    "incremental-id": "INCREMENTAL_ID",
    "incremental-timestamp": "INCREMENTAL_TIMESTAMP",
    "incremental-date": "INCREMENTAL_DATE",
}


@fg_group.command("ingest")
@click.argument("name")
@click.option(
    "--connector", "connector_name", required=True, help="Data source to copy from."
)
@click.option(
    "--table",
    "table",
    help=(
        "Table or resource to copy, as `hops datasource tables <connector>` lists it. "
        "Required unless --endpoint names a REST source's endpoint."
    ),
)
@click.option(
    "--database",
    "database",
    help="Database of the table, where the source has several.",
)
@click.option("--version", type=int, help="Feature group version.")
@click.option(
    "--primary-key",
    "primary_key",
    required=True,
    help="Comma-separated primary keys, as the group names them (lower case: `Id` is `id`). "
    "Required: Hopsworks stores the group as a Delta table, which needs one.",
)
@click.option("--event-time", "event_time", help="Event-time column.")
@click.option(
    "--strategy",
    type=click.Choice(list(_INGEST_STRATEGIES)),
    default="full",
    show_default=True,
    help=(
        "full replaces the group with the whole table each run; append adds every row the source returns "
        "each run, so the group keeps history (its primary key needs a column that differs per run, or rows "
        "of the same key are replaced); incremental-* copies only rows past the last run's cursor."
    ),
)
@click.option(
    "--cursor",
    help=(
        "Column the incremental strategies track (an id, timestamp or date column). It must be a field "
        "the source returns: the cursor is read before any transform runs."
    ),
)
@click.option(
    "--start",
    help="First run's start: an id for incremental-id; epoch ms, an ISO time or a dashed date for incremental-timestamp; a date or ISO time for incremental-date.",
)
@click.option("--online", is_flag=True, help="Also load the online feature store.")
@click.option(
    "--statistics/--no-statistics",
    "statistics",
    default=None,
    help=(
        "Compute statistics after each copy (a statistics job per run). "
        "Default: the SDK default, which is on."
    ),
)
@click.option("--description", default="", help="Free-form description.")
@click.option(
    "--wait/--no-wait",
    default=True,
    help="Wait for the first copy to end (default) or return once it started.",
)
@rest_endpoint.options
@click.pass_context
def fg_ingest(
    ctx: click.Context,
    name: str,
    connector_name: str,
    table: str,
    database: str | None,
    version: int | None,
    primary_key: str | None,
    event_time: str | None,
    strategy: str,
    cursor: str | None,
    start: str | None,
    online: bool,
    statistics: bool | None,
    description: str,
    wait: bool,
    endpoint: str | None,
    params: tuple[str, ...],
    pagination: str | None,
    pagination_options: tuple[str, ...],
) -> None:
    """Copy a data source table into a new feature group.

    Hopsworks makes the group, its schema read from the source, and an ingestion
    job; this runs the job once. Run it again with `hops job run <job>`.

    \f
    Args:
        ctx: Click context.
        name: Feature group name.
        connector_name: Data source to copy from.
        table: Table or resource of the source.
        database: Database of the table.
        version: Version; auto-assigned when omitted.
        primary_key: Comma-separated primary keys.
        event_time: Event-time column.
        strategy: Loading strategy, full, append or incremental-*.
        cursor: Column an incremental strategy tracks.
        start: First run's start value.
        online: Whether to enable the online store.
        statistics: False turns statistics computation off; None keeps the SDK default.
        description: Free-form description.
        wait: Whether to wait for the copy to end.
        endpoint: A REST source's endpoint, relative to its base URL.
        params: The endpoint's query parameters, KEY=VALUE.
        pagination: The endpoint's pagination type.
        pagination_options: Settings of the pagination type, KEY=VALUE.
    """
    if table is None:
        if endpoint is None:
            raise click.UsageError("Pass --table, or --endpoint for a REST source.")
        table = rest_endpoint.endpoint_table(endpoint)

    sink_job_conf = _sink_job_conf(strategy, cursor, start)
    fs = session.get_feature_store(ctx)
    try:
        data_source = fs.get_data_source(connector_name)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not find data source '{connector_name}': {exc}"
        ) from exc
    if database is not None:
        data_source.database = database
    # The listed table carries its schema (sales.orders); a bare name in several schemas is refused.
    data_source = rest_endpoint.with_endpoint(
        data_source, endpoint, params, pagination, pagination_options
    )
    data_source, source_data = _resolve_and_read(data_source, table, database)
    if strategy.startswith("incremental-"):
        _require_source_cursor(data_source, cursor, source_data)
    # The SDK prints banners on save and run; --json keeps stdout for the payload.
    with output.sdk_quiet():
        fg = _ingest(
            fs,
            name,
            version,
            description,
            online,
            primary_key,
            event_time,
            data_source,
            sink_job_conf,
            statistics,
            source_data,
        )
        if strategy == "append":
            _require_saved_append(ctx, fg.sink_job.name)
        execution = _run_ingest(fg, wait)
        rows = _report_rows(fg, execution, wait)
    if output.JSON_MODE:
        output.print_json(
            {
                **_fg_to_dict(fg),
                "job": fg.sink_job.name,
                "execution": _execution_dict(execution),
                "rows": rows,
            }
        )


def _require_saved_append(ctx: click.Context, job_name: str) -> None:
    """Stop before the first run when the saved job does not append: a Hopsworks without fullLoadConfig.append drops it, and every run would replace the group."""
    from hopsworks.cli.commands import job as job_cmd  # noqa: PLC0415 - job imports fg

    config = job_cmd._get_job(ctx, job_name).config or {}
    loading = [config.get("loadingConfig")] + [
        t.get("loadingConfig") for t in config.get("targets") or []
    ]
    appends = [
        ((lc or {}).get("fullLoadConfig") or {}).get("append") is True
        for lc in loading
        if lc is not None
    ]
    if not appends or not all(appends):
        raise click.ClickException(
            f"Hopsworks saved job {job_name} without append, so each run would replace "
            "the group: this cluster does not support --strategy append yet. The job was "
            "not run; the group and its job stay as created."
        )


def _resolve_and_read(data_source, table: str, database: str | None):
    """The data source of ``table`` as the source lists it, and its schema read when that ran beside the listing.

    A SQL source's table named as schema.table needs the listing only to confirm the name, so
    its schema is read while the listing runs, in the database the listing reads. The read is
    kept when the listing names that same table and is not waited for otherwise. Any other
    name needs the listing first: it is resolved as before, and the save reads its schema.
    """
    from hopsworks.cli.commands import (
        datasource as ds_cmd,  # noqa: PLC0415 - it imports fg
    )

    schema, _, bare = table.rpartition(".")
    connector = getattr(data_source, "storage_connector", None)
    named = copy.copy(data_source)
    named.group, named.table = schema, bare
    if getattr(connector, "type", None) == "SQL" and not named.database:
        # The database a listing without one reads; Oracle lists by owner, so it lists first.
        oracle = getattr(connector, "database_type", None) == "ORACLE"
        named.database = None if oracle else getattr(connector, "database", None)
    if not schema or getattr(connector, "type", None) != "SQL" or not named.database:
        return ds_cmd._resolve_table(data_source, table, database), None
    read: dict = {}

    def run():
        try:
            with output.sdk_quiet():
                read["data"] = named.get_data()
        except Exception:  # noqa: BLE001 - the save reads it again and names the failure
            read["data"] = None

    # A daemon thread: a refused name or Ctrl-C during the listing ends the command without waiting for the source.
    reading = threading.Thread(target=run, daemon=True, name="fg-ingest-schema-read")
    reading.start()
    resolved = ds_cmd._resolve_table(data_source, table, database)
    same = resolved is not data_source and (
        resolved.database,
        resolved.group,
        resolved.table,
        resolved.path,
    ) == (named.database, schema, bare, None)
    if not same:
        return resolved, None
    reading.join()
    return resolved, read.get("data")


def _source_features(source_data) -> list | None:
    """The features of a schema read that the save would accept; None leaves the read, and its refusal, to the save."""
    features = getattr(source_data, "features", None)
    if not features or getattr(source_data, "sampled_rows", None) == 0:
        return None
    from hsfs import feature  # noqa: PLC0415 - SDK loaded on use

    return [
        feature.Feature.from_response_json(f) if isinstance(f, dict) else f
        for f in features
    ]


def _require_source_cursor(data_source, cursor: str, source_data=None) -> None:
    """Refuse an incremental cursor the source does not return: the worker reads it before any transform runs.

    ``source_data`` is the schema read made beside the listing; without it the source is read
    here. A failed or empty read is left to the save, which refuses it with its own message.
    Names compare as dlt normalizes them (updatedAt is updated_at), and a nested REST path
    matches on its first segment.
    """
    data = source_data
    if data is None:
        try:
            with output.sdk_quiet():
                data = data_source.get_data()
        except Exception:  # noqa: BLE001 - the save reads it again and names the failure
            return
    names = [f.name for f in (getattr(data, "features", None) or [])]
    if not names:
        return

    def key(name: str) -> str:
        return re.sub(r"[^0-9a-z]", "", name.lower())

    known = {key(n) for n in names}
    if key(cursor) in known or key(cursor.split(".")[0]) in known:
        return
    shown = ", ".join(names[:20]) + (", ..." if len(names) > 20 else "")
    raise click.UsageError(
        f"--cursor {cursor} is not a field the source returns (fields: {shown}): the "
        "cursor is read before any transform runs. To keep each run of a snapshot API, "
        "use --strategy append."
    )


def _sink_job_conf(strategy: str, cursor: str | None, start: str | None):
    """The sink job's loading config, or None for a full load with the backend defaults."""
    from hopsworks_common.core.sink_job_configuration import (  # noqa: PLC0415 - SDK loaded on use
        LoadingConfig,
        SinkJobConfiguration,
    )

    if strategy in ("full", "append"):
        if cursor or start:
            raise click.UsageError(
                "--cursor and --start go with an incremental --strategy."
            )
        if strategy == "full":
            return None
        return SinkJobConfiguration(
            loading_config=LoadingConfig(loading_strategy="FULL_LOAD", append=True)
        )
    if not cursor:
        raise click.UsageError(f"--strategy {strategy} needs --cursor.")
    return SinkJobConfiguration(
        loading_config=LoadingConfig(
            loading_strategy=_INGEST_STRATEGIES[strategy],
            source_cursor_field=cursor,
            initial_value=start,
        )
    )


def _ingest(
    fs,
    name,
    version,
    description,
    online,
    primary_key,
    event_time,
    data_source,
    sink_job_conf=None,
    statistics=None,
    source_data=None,
):
    """The sink feature group on ``data_source``, saved: its schema is ``source_data``'s, else read from the source by the save."""
    features = _source_features(source_data)
    try:
        with output.sdk_quiet():
            fg = fs.create_feature_group(
                name=name,
                version=version,
                description=description,
                online_enabled=online,
                primary_key=_split_csv(primary_key) or None,
                event_time=event_time,
                data_source=data_source,
                sink_enabled=True,
                sink_job_conf=sink_job_conf,
                statistics_config=False if statistics is False else None,
                **({"features": features} if features else {}),
            )
            fg.save()
    except Exception as exc:  # noqa: BLE001
        if "Sink cannot be enabled for storage connector type" in str(exc):
            raise click.ClickException(
                f"Hopsworks does not ingest from this data source: {exc} "
                "Mount it instead: `hops fg create-external <name> --connector "
                "<data source>` with --path and --data-format (a file source) or "
                "--query (a database)."
            ) from exc
        raise click.ClickException(f"Could not create feature group: {exc}") from exc
    output.success(
        "✓ Created feature group %s v%s, ingestion job %s",
        fg.name,
        fg.version,
        fg.sink_job.name,
    )
    return fg


def _run_ingest(fg, wait: bool):
    from hopsworks.cli.commands import job as job_cmd  # noqa: PLC0415 - job imports fg

    return job_cmd._run(fg.sink_job, fg.sink_job.name, wait, "run")


def _report_rows(fg, execution, wait: bool) -> int | None:
    """The rows a waited, successful ingestion loaded, said once; None when the backend gives no count."""
    if not wait or execution is None or getattr(execution, "success", None) is not True:
        return None
    rows = getattr(execution, "total_ingested_records", None)
    if rows is None:
        # The wait may return an execution read before the job wrote its count.
        try:
            for fresh in fg.sink_job.get_executions() or []:
                if fresh.id == execution.id:
                    rows = fresh.total_ingested_records
                    break
        except Exception:  # noqa: BLE001
            rows = None
    if rows is None:
        return None
    if rows > 0:
        output.success("✓ Loaded %d rows into %s v%s", rows, fg.name, fg.version)
    else:
        output.warn("Loaded 0 rows into %s v%s", fg.name, fg.version)
    return rows


def _execution_dict(execution):
    from hopsworks.cli.commands import job as job_cmd  # noqa: PLC0415 - job imports fg

    return job_cmd._execution_to_dict(execution)


@fg_group.command("insert")
@click.argument("name")
@click.option("--version", type=int, help="Feature group version; defaults to latest.")
@click.option(
    "--file",
    "file_path",
    type=click.Path(exists=True),
    help="CSV or JSON file to load.",
)
@click.option(
    "--generate", type=int, help="Generate N rows of synthetic data and insert."
)
@click.option(
    "--online-only",
    "online",
    is_flag=True,
    help="Write to the online store only; skip the offline backfill.",
)
@click.option(
    "--epoch-unit",
    type=click.Choice(list(_EPOCH_UNITS)),
    help="The unit of epoch numbers in timestamp and date columns, such as ms for a file "
    "the CLI exported; by default each column's is the first unit that holds every one, "
    "and a date column of milliseconds after 2262 or before 1677 needs it, "
    "while a timestamp holds only the years 1677 to 2262. "
    "With it, a number in such a column is an epoch number also when written as text, "
    "as in a CSV file, where 2000 is otherwise the year 2000.",
)
@click.pass_context
def fg_insert(
    ctx: click.Context,
    name: str,
    version: int | None,
    file_path: str | None,
    generate: int | None,
    online: bool,
    epoch_unit: str | None,
) -> None:
    """Insert rows from a file, stdin or synthetic data.

    In nested CSV cells, each binary value is a JSON array of octets (0 through 255).

    \f
    Args:
        ctx: Click context.
        name: Feature group name.
        version: Feature group version.
        file_path: CSV or JSON file path. When omitted, read JSON from stdin.
        generate: Generate N synthetic rows instead.
        online: Write to the online store only.
        epoch_unit: The unit of epoch numbers in time columns; inferred per column when None.
    """
    fg = _get_fg(ctx, name, version)
    if _fg_type_label(fg) == "spine":
        raise click.ClickException(
            f"Feature group '{name}' is a spine group; spine groups hold no data. "
            "Pass the spine DataFrame when reading the feature view instead."
        )

    try:
        import pandas as pd  # noqa: PLC0415 - pandas import cost is high
    except ImportError as exc:  # pragma: no cover - pandas is a base dep
        raise click.ClickException("Pandas is required for `hops fg insert`.") from exc

    if generate is not None and generate > 0:
        df = _generate_dataframe(fg, generate)
    else:
        # Preserve numeric tokens until schema conversion unless the CSV parser retains exact integers.
        types = _feature_types(fg)
        if file_path and Path(file_path).suffix.lower() == ".csv":
            df = _read_csv(file_path, types)
        else:
            data = _json_input(file_path)
            if not data or data.isspace():
                raise click.UsageError(
                    "No data provided. Pass --file, --generate N, or pipe JSON on stdin."
                )
            records = _json_records(data, types)
            del data
            df = pd.DataFrame(records, dtype=object)
            del records
        df = _conform_to_schema(df, fg, types, epoch_unit).infer_objects()

    options: dict[str, Any] = {"write_options": None}
    if online:
        options["write_options"] = {"start_offline_materialization": False}
        if _fg_type_label(fg) != "external":
            if not fg.online_enabled:
                raise click.ClickException(
                    f"Could not insert into feature group '{name}': it is not online-enabled."
                )
            options["storage"] = "online"
    try:
        with output.sdk_quiet():
            job = _insert_rows(fg, df, **options)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not insert into feature group '{name}': {exc}"
        ) from exc

    output.success("✓ Inserted %d rows into %s", len(df), getattr(fg, "name", name))
    if job is not None and not output.JSON_MODE:
        output.info("Materialization job: %s", getattr(job, "name", "?"))
    if output.JSON_MODE:
        output.print_json({"rows": len(df), "feature_group": getattr(fg, "name", name)})


def _insert_rows(fg: Any, df: Any, **options: Any) -> Any:
    """Insert `df` into `fg` in the form each of the SDK's writers takes, and return the materialization job.

    The SDK's Kafka writers take a naive time inside an array or struct value in the local time zone (fastavro) or refuse it (Apache Avro), while PyIceberg takes only the naive times its table declares.
    A feature group written both ways gets each store written from its own rows.
    """
    kafka, iceberg = _insert_paths(fg, options.get("storage"))
    kafka_rows = _kafka_rows(df) if kafka else None
    if kafka_rows is None:
        return fg.insert(df, **options)[0]
    if not iceberg:
        return fg.insert(kafka_rows, **options)[0]
    job, _ = fg.insert(df, **{**options, "storage": "offline"})
    try:
        # The offline write has validated these rows already.
        online = {"storage": "online", "validation_options": {"run_validation": False}}
        fg.insert(kafka_rows, **{**options, **online})
    except Exception as exc:
        raise RuntimeError(
            f"the offline table was written, but the online write failed: {exc}"
        ) from exc
    return job


def _insert_paths(fg: Any, storage: str | None) -> tuple[bool, bool]:
    """Whether the SDK's Python engine writes an insert into `fg` through Kafka, and whether it writes the offline table directly with PyIceberg."""
    online = bool(getattr(fg, "online_enabled", False)) and storage != "offline"
    if _fg_type_label(fg) == "external":
        return online, False
    if getattr(fg, "stream", False):
        # Both stores of a stream feature group are fed from its topic.
        return True, False
    iceberg = (
        storage != "online"
        and str(getattr(fg, "time_travel_format", "")).upper() == "ICEBERG"
    )
    return online, iceberg


def _kafka_rows(df: Any) -> Any | None:
    """`df` as the SDK's Kafka writers take it, or None when they take it as it is.

    A naive time inside an array or struct value becomes an aware time in UTC, as the SDK takes a top-level one.
    Without fastavro, a nullable integer or float column becomes an Arrow column, which yields Python numbers: Apache Avro refuses NumPy scalars.
    """
    import pandas as pd  # noqa: PLC0415 - pandas import cost is high
    from hopsworks_common.core.constants import HAS_FAST_AVRO  # noqa: PLC0415

    converted = {}
    for name, series in df.items():
        arrow_type = getattr(series.dtype, "pyarrow_dtype", None)
        if series.dtype == object:
            values = series.tolist()
            if any(_holds_naive_time(value) for value in values):
                converted[name] = pd.Series(
                    [_utc_times(value) for value in values],
                    index=series.index,
                    dtype=object,
                )
        elif arrow_type is not None:
            # E.g. a struct with a binary field, which reads into an Arrow column.
            aware = _utc_arrow_type(arrow_type)
            if aware != arrow_type:
                converted[name] = series.astype(pd.ArrowDtype(aware))
        elif not HAS_FAST_AVRO and isinstance(
            series.array, (pd.arrays.IntegerArray, pd.arrays.FloatingArray)
        ):
            import pyarrow as pa  # noqa: PLC0415 - pyarrow import cost is high

            arrow_type = pa.from_numpy_dtype(series.dtype.numpy_dtype)
            converted[name] = series.astype(pd.ArrowDtype(arrow_type))
    if not converted:
        return None
    rows = df.copy(deep=False)
    for name, series in converted.items():
        rows[name] = series
    return rows


def _holds_naive_time(value: Any, nested: bool = False) -> bool:
    """Whether an array or struct value holds a naive time."""
    import numpy as np  # noqa: PLC0415 - numpy import cost is high

    if isinstance(value, datetime):
        return nested and value.tzinfo is None
    if isinstance(value, dict):
        return any(_holds_naive_time(item, True) for item in value.values())
    if isinstance(value, np.ndarray):
        # The SDK writes an array as its list: a NumPy time array, as an array<timestamp> reads, yields naive datetimes.
        kind = value.dtype.kind
        if kind == "M":
            return _is_numpy_times(value)
        return kind == "O" and any(
            _holds_naive_time(item, True) for item in value.tolist()
        )
    if isinstance(value, (list, tuple)):
        return any(_holds_naive_time(item, True) for item in value)
    return False


# The NumPy time units of a day or longer, whose arrays list dates rather than datetimes.
_NUMPY_DAY_UNITS = ("Y", "M", "W", "D")


def _is_numpy_times(value: Any) -> bool:
    """Whether `value` is a NumPy array of times, which its list holds as naive datetimes."""
    import numpy as np  # noqa: PLC0415 - numpy import cost is high

    unit = np.datetime_data(value.dtype)[0] if value.dtype.kind == "M" else None
    return unit is not None and unit not in _NUMPY_DAY_UNITS


def _utc_times(value: Any) -> Any:
    """`value` with each naive time in it, at any depth, taken as UTC."""
    import numpy as np  # noqa: PLC0415 - numpy import cost is high

    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, dict):
        return {key: _utc_times(item) for key, item in value.items()}
    if isinstance(value, np.ndarray) and _is_numpy_times(value):
        # A timestamp feature holds microseconds; a nanosecond array's list would hold integers.
        return [
            None if time is None else time.replace(tzinfo=timezone.utc)
            for time in value.astype("datetime64[us]").tolist()
        ]
    if isinstance(value, np.ndarray) and value.dtype == object:
        return [_utc_times(item) for item in value.tolist()]
    if isinstance(value, (list, tuple)):
        return [_utc_times(item) for item in value]
    return value


def _utc_arrow_type(arrow_type: Any, nested: bool = False) -> Any:
    """`arrow_type` with each naive timestamp inside an array, struct or map taken as UTC."""
    import pyarrow as pa  # noqa: PLC0415 - pyarrow import cost is high

    def utc(field: Any) -> Any:
        return field.with_type(_utc_arrow_type(field.type, nested=True))

    if pa.types.is_timestamp(arrow_type):
        aware = nested and arrow_type.tz is None
        return pa.timestamp(arrow_type.unit, tz="UTC") if aware else arrow_type
    if pa.types.is_struct(arrow_type):
        return pa.struct([utc(field) for field in arrow_type])
    if pa.types.is_map(arrow_type):
        return pa.map_(
            utc(arrow_type.key_field),
            utc(arrow_type.item_field),
            keys_sorted=arrow_type.keys_sorted,
        )
    if pa.types.is_list(arrow_type):
        return pa.list_(utc(arrow_type.value_field))
    if pa.types.is_large_list(arrow_type):
        return pa.large_list(utc(arrow_type.value_field))
    if pa.types.is_fixed_size_list(arrow_type):
        return pa.list_(utc(arrow_type.value_field), arrow_type.list_size)
    return arrow_type


def _read_csv(path: str, types: dict[str, str]) -> Any:
    """Let pandas parse integer-only tables natively when it infers exact signed integers."""
    import pandas as pd
    from hopsworks_common import util

    with open(path, "rb") as source:
        if (
            types
            and all(kind in _INTEGER_DTYPES for kind in types.values())
            and source.seekable()
        ):
            # A decimal or missing cell can promote even a BIGINT beyond 2**53
            # to float. Recover its original spelling (and any implicit index)
            # from the same file before schema conversion.
            inferred = pd.read_csv(source, low_memory=False)
            if (
                isinstance(inferred.index, pd.RangeIndex)
                and all(dtype.kind == "i" for dtype in inferred.dtypes)
                and all(
                    util._autofix_feature_name(name) in types
                    for name in inferred.columns
                )
            ):
                return inferred
            del inferred
            source.seek(0)
        return pd.read_csv(source, dtype=str)


class _NeedsNumberText(Exception):
    """Retry a vector import with the original spelling of its numbers."""


def _json_records(data: str, types: dict[str, str]) -> Any:
    """Decode finite float vectors directly when their other fields retain exact values."""
    vector_types = ("array<float>", "array<double>")
    if not any(t in vector_types for t in types.values()) or not re.match(
        r"\s*\[", data
    ):
        return json.loads(data, parse_float=_json_float)
    import numpy as np
    from hopsworks_common import util

    # Keep the original token for overflows of either declared floating point type.
    limit = float(np.finfo("float32").max)

    def number(token: str) -> float:
        value = float(token)
        if not -limit <= value <= limit:
            raise _NeedsNumberText
        return value

    def check_fields(row: dict) -> dict:
        for name, value in row.items():
            if value is None or type(value) in (str, int, bool):
                continue
            dtype = types.get(util._autofix_feature_name(name))
            if isinstance(value, float) and dtype in ("float", "double"):
                continue
            if isinstance(value, list) and dtype in vector_types:
                continue
            raise _NeedsNumberText
        return row

    try:
        records = json.loads(data, parse_float=number, object_hook=check_fields)
    except _NeedsNumberText:
        pass
    else:
        if isinstance(records, list) and all(isinstance(row, dict) for row in records):
            return records
        del records
    return json.loads(data, parse_float=_json_float)


def _json_input(file_path: str | None) -> str:
    """The JSON text of `file_path`, or of standard input when there is no file.

    JSON is UTF-8 on every platform, so Windows does not read it in its ANSI code page.
    A file may start with a byte order mark. Its suffix selects the compression format.
    An archive must contain one file.

    Args:
        file_path: The JSON file, or None for standard input.

    Returns:
        The text.

    Raises:
        click.ClickException: If the file cannot be read or decompressed, or the input is not UTF-8.
    """
    source = file_path or "Standard input"
    try:
        if not file_path:
            return sys.stdin.read()
        name = file_path.lower()
        if name.endswith(".zip"):
            import zipfile

            with zipfile.ZipFile(file_path) as archive:
                files = [member for member in archive.infolist() if not member.is_dir()]
                return archive.read(_single_member(files)).decode("utf-8-sig")
        if name.endswith((".tar", ".tar.gz", ".tar.bz2", ".tar.xz")):
            import tarfile

            with tarfile.open(file_path, encoding="utf-8") as archive:
                files = [member for member in archive if not member.isdir()]
                member = _single_member(files)
                if not member.isfile():
                    raise ValueError("The archived JSON must be a regular file.")
                with archive.extractfile(member) as stream:
                    return stream.read().decode("utf-8-sig")
        if name.endswith(".gz"):
            from gzip import open as open_text
        elif name.endswith(".bz2"):
            from bz2 import open as open_text
        elif name.endswith(".xz"):
            from lzma import open as open_text
        elif name.endswith(".zst"):
            try:
                from zstandard import open as open_text
            except ImportError as exc:
                raise ValueError("Install zstandard to read .zst files.") from exc
        else:
            open_text = open

        with open_text(file_path, "rt", encoding="utf-8-sig", newline="") as stream:
            return stream.read()
    except UnicodeDecodeError as exc:
        raise click.ClickException(f"{source} is not UTF-8 text: {exc}") from exc
    except Exception as exc:  # noqa: BLE001 - each decompressor raises its own error
        raise click.ClickException(f"Cannot read {source}: {exc}") from exc


def _single_member(files: list) -> Any:
    if len(files) != 1:
        raise ValueError(f"Expected one file in the JSON archive, found {len(files)}.")
    return files[0]


def _feature_types(fg: Any) -> dict[str, str]:
    from hopsworks_common import util

    # A column fills the feature the SDK would match it to: names in lower case, with spaces as underscores.
    return {
        util._autofix_feature_name(f.name): str(f.type).lower()
        for f in fg.columns or []
    }


def _conform_to_schema(
    df: Any, fg: Any, types: dict[str, str], epoch_unit: str | None = None
) -> Any:
    """Type the columns of a CSV or JSON load as the feature group's schema declares them.

    Neither format carries the types a feature group needs: CSV cells are text, and JSON has no timestamps and turns nullable integers and booleans into floats.
    Columns the schema does not name are left as they are, so the SDK reports them.

    Args:
        df: The loaded rows.
        fg: The feature group the rows go into.
        types: Declared types keyed by the SDK's normalized feature names.
        epoch_unit: The unit of epoch numbers in time columns; inferred per column when None.

    Returns:
        The rows, with each schema column converted to its feature type.

    Raises:
        click.ClickException: If a value cannot be read as its feature's type, or a vector is not of its embedding's dimension.
    """
    from hopsworks_common import util

    dimensions = {
        util._autofix_feature_name(e["name"]): e["dimension"] for e in _embeddings(fg)
    }
    for column in df.columns:
        name = util._autofix_feature_name(str(column))
        feature_type = types.get(name)
        if feature_type is None:
            continue
        try:
            df[column] = _as_feature_type(df[column], feature_type, epoch_unit)
        except (TypeError, ValueError, OverflowError) as exc:
            raise click.ClickException(
                f"Column '{column}' does not hold {feature_type} values: {exc}"
            ) from exc
        _check_dimension(column, df[column], dimensions.get(name))
    return df


def _check_dimension(column: str, vectors: Any, dimension: int | None) -> None:
    """Refuse a vector whose length is not its embedding's dimension, or that holds a null, since the vector index drops its row."""
    if dimension is None:
        return
    for vector in vectors:
        if _is_missing(vector):
            continue
        if len(vector) != dimension:
            raise click.ClickException(
                f"Column '{column}' holds a vector of {len(vector)} values; its embedding takes {dimension}."
            )
        # A NumPy vector holds no null; one with a null is a list.
        if isinstance(vector, list) and any(element is None for element in vector):
            raise click.ClickException(
                f"Column '{column}' holds a vector with a null; its embedding takes {dimension} numbers."
            )


_INTEGER_DTYPES = {
    "bigint": "Int64",
    "int": "Int32",
    "smallint": "Int16",
    "tinyint": "Int8",
}
# The range of bigint, the widest integer feature.
_BIGINT_MIN, _BIGINT_MAX = -(2**63), 2**63 - 1
_TRUE = {"true", "1", "1.0", "yes"}
_FALSE = {"false", "0", "0.0", "no"}


def _as_feature_type(
    values: Any, feature_type: str, epoch_unit: str | None = None
) -> Any:
    """One column converted to a Hopsworks feature type; types the conversion does not know pass through."""
    import pandas as pd  # noqa: PLC0415 - pandas import cost is high

    def each(convert: Callable[[Any], Any]) -> list[Any]:
        return [None if _is_missing(value) else convert(value) for value in values]

    if "binary" in feature_type and re.search(r"[<:,]\s*binary\s*[,>]", feature_type):
        from hopsworks_common.core.type_systems import (
            _convert_offline_type_to_pyarrow_type,
        )

        dtype = _convert_offline_type_to_pyarrow_type(feature_type)
        times = _NestedTimes()
        cells = each(
            lambda value: _decode_binary_fields(
                json.loads(value, parse_float=_json_float)
                if isinstance(value, str)
                else value,
                dtype,
                times,
            )
        )
        if times:
            cells = times.fill(cells, epoch_unit)
        return pd.Series(cells, dtype=pd.ArrowDtype(dtype), index=values.index)
    if feature_type in _INTEGER_DTYPES:
        # Keep integers beyond 2**53 exact; a float intermediate would round them.
        dtype = _INTEGER_DTYPES[feature_type]
        if values.dtype == "int64":
            # A native array is safely range-checked by pandas, including when narrowing.
            return pd.array(values, dtype=dtype)
        if pd.api.types.infer_dtype(values, skipna=True) == "string":
            integers = _string_integers(values, dtype)
            if integers is not None:
                return integers
        return pd.array(each(_exact_int), dtype=dtype)
    if feature_type in ("double", "float"):
        dtype = "float64" if feature_type == "double" else "float32"
        return _float_column(values, dtype)
    if feature_type == "boolean":
        return pd.array(each(_boolean), dtype="boolean")
    if feature_type == "string":
        return pd.Series(each(_text), index=values.index, dtype=object)
    if feature_type in ("timestamp", "date"):
        kind = pd.api.types.infer_dtype(values, skipna=True)
        if feature_type == "timestamp" and kind == "integer":
            return _integer_timestamps(values, epoch_unit)
        if epoch_unit is None and kind == "string":
            texts = values.astype(object).where(values.notna(), None)
            return _as_times(texts, feature_type)
        texts = _timestamp_texts(each(lambda value: value), epoch_unit, feature_type)
        return _as_times(pd.Series(texts, index=values.index), feature_type)
    if feature_type.startswith("array<") and feature_type.endswith(">"):
        element_type = feature_type[len("array<") : -1]
        rows = each(_array_values)
        if element_type in _INTEGER_DTYPES:
            return _integer_arrays(rows, element_type, values.index)
        native_type = {"string": str, "boolean": bool}.get(element_type)
        if native_type and all(
            item is None or type(item) is native_type
            for row in rows
            if row is not None
            for item in row
        ):
            return pd.Series(rows, index=values.index, dtype=object)
        arrays = rows.copy()
        pending = []
        for index, row in enumerate(rows):
            if row is None:
                continue
            if element_type in ("float", "double"):
                vector = _float_vector(row, element_type)
                if vector is not None:
                    arrays[index] = vector
                    continue
            pending.append(index)
        if not pending:
            return _array_column(arrays, element_type, values.index)
        # One conversion per level also lets temporal inference see every row.
        flat = [item for index in pending for item in rows[index]]
        converted = _as_feature_type(
            pd.Series(flat, dtype=object), element_type, epoch_unit
        )
        elements = iter(_python_value(item) for item in converted.tolist())
        for index in pending:
            arrays[index] = list(islice(elements, len(rows[index])))
        return _array_column(arrays, element_type, values.index)
    return values


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, (str, int, list)):
        return False
    if isinstance(value, float):
        return math.isnan(value)
    import pandas as pd  # noqa: PLC0415 - pandas import cost is high

    return pd.api.types.is_scalar(value) and pd.isna(value)


# Element types a list of Python numbers does not carry, as the SDK reads a list of floats as array<double>; with the NumPy type of each.
_NUMPY_ELEMENTS = {
    "float": "float32",
    "int": "int32",
    "smallint": "int16",
    "tinyint": "int8",
}


def _decode_binary_fields(
    value: Any, dtype: Any, times: _NestedTimes, path: tuple = ()
) -> Any:
    """Restore binary fields from the octets in a nested CSV cell or JSON record.

    Each time and date is left to `times`, which reads those of one field of the column together.
    """
    import pyarrow as pa

    if value is None:
        return None
    if pa.types.is_binary(dtype):
        if isinstance(value, str):  # Older exports wrote valid UTF-8 as text.
            return value.encode("utf-8")
        if isinstance(value, bytes):
            return value
        if not isinstance(value, list) or not all(type(byte) is int for byte in value):
            raise ValueError("A binary field must contain a list of octets.")
        return bytes(value)
    if pa.types.is_list(dtype):
        if not isinstance(value, list):
            raise ValueError("An array field must be a JSON list.")
        return [
            _decode_binary_fields(item, dtype.value_type, times, (*path, "[]"))
            for item in value
        ]
    if pa.types.is_struct(dtype):
        if not isinstance(value, dict):
            raise ValueError("A struct field must be a JSON object.")
        if unknown := value.keys() - set(dtype.names):
            raise ValueError(f"Unknown struct fields: {', '.join(sorted(unknown))}")
        return {
            key: _decode_binary_fields(item, dtype.field(key).type, times, (*path, key))
            for key, item in value.items()
        }
    if pa.types.is_map(dtype):
        pairs = value.items() if isinstance(value, dict) else value
        return [
            (
                _decode_binary_fields(key, dtype.key_type, times, (*path, "{key}")),
                _decode_binary_fields(item, dtype.item_type, times, (*path, "{value}")),
            )
            for key, item in pairs
        ]
    if pa.types.is_timestamp(dtype):
        return times.add(path, "timestamp", value)
    if pa.types.is_date(dtype):
        return times.add(path, "date", value)
    if pa.types.is_decimal(dtype):
        return Decimal(_written(value))
    return value


class _NestedTimes:
    """The times and dates inside the nested values of one column, read as a top-level column of their type is.

    The epoch unit is guessed from all the numbers of one field, and text must be ISO 8601.
    """

    def __init__(self) -> None:
        self._values: dict[tuple, list[Any]] = {}
        self._kinds: dict[tuple, str] = {}

    def __bool__(self) -> bool:
        return bool(self._values)

    def add(self, path: tuple, kind: str, value: Any) -> _TimeSlot:
        """Hold `value`, a time or date of the field at `path`, and return its place."""
        values = self._values.setdefault(path, [])
        self._kinds[path] = kind
        values.append(value)
        return _TimeSlot(path, len(values) - 1)

    def fill(self, cells: list[Any], epoch_unit: str | None) -> list[Any]:
        """`cells` with each held value converted in its place."""
        import pandas as pd  # noqa: PLC0415 - pandas import cost is high

        converted = {}
        for path, values in self._values.items():
            column = _as_feature_type(
                pd.Series(values, dtype=object), self._kinds[path], epoch_unit
            )
            if column.dtype.kind == "M":
                # As `_python_value` gives each: naive UTC in microseconds, None for NaT.
                micros = column.dt.floor("us").to_numpy(dtype="datetime64[us]")
                converted[path] = micros.tolist()
            else:
                converted[path] = [_python_value(item) for item in column.tolist()]

        def put(value: Any) -> Any:
            if isinstance(value, _TimeSlot):
                return converted[value.path][value.index]
            if isinstance(value, dict):
                return {key: put(item) for key, item in value.items()}
            if isinstance(value, list):
                return [put(item) for item in value]
            if isinstance(value, tuple):
                return tuple(put(item) for item in value)
            return value

        return [put(cell) for cell in cells]


class _TimeSlot:
    """The place of a nested time or date in the values `_NestedTimes` holds."""

    __slots__ = ("index", "path")

    def __init__(self, path: tuple, index: int) -> None:
        self.path = path
        self.index = index


def _array_values(value: Any) -> list:
    """Read an array from a JSON row or a CSV cell."""
    if isinstance(value, list):
        return value
    import numpy as np

    if isinstance(value, str):
        value = json.loads(value, parse_float=_json_float)
    if isinstance(value, np.ndarray):
        value = value.tolist()
    if not isinstance(value, list):
        raise ValueError(f"{_written(value)} is not an array")
    return value


def _integer_arrays(rows: list[Any], element_type: str, index: Any) -> Any:
    """Keep integer conversion local to each row, including when a token needs parsing."""
    import numpy as np

    dtype = _NUMPY_ELEMENTS.get(element_type)
    high = int(_integer_max(element_type))
    low = -high - 1
    for i, row in enumerate(rows):
        if row is None:
            continue
        if not all(
            item is None or (type(item) is int and low <= item <= high) for item in row
        ):
            row = [None if _is_missing(item) else _exact_int(item) for item in row]
            for item in row:
                if item is not None and not low <= item <= high:
                    raise ValueError(f"{item} is out of range for {element_type}")
        # A nullable row stays a list until the Arrow column is built. Dense rows
        # can release their parsed Python integers as soon as the NumPy array owns them.
        rows[i] = np.asarray(row, dtype=dtype) if dtype and None not in row else row
    return _array_column(rows, element_type, index)


def _python_value(element: Any) -> Any:
    """An array element as the SDK's Avro writers take it: None when missing, and a Python value for a NumPy one, such as the bool of a boolean column.

    A time is a naive datetime in UTC, as the SDK writes a timestamp to an offline table, which holds no time zone.
    """
    if element is None or type(element) in (str, int, bool):
        return element
    import numpy as np  # noqa: PLC0415 - numpy import cost is high
    import pandas as pd  # noqa: PLC0415 - pandas import cost is high

    if _is_missing(element):
        return None
    if isinstance(element, pd.Timestamp):
        utc = element.tz_convert("UTC").tz_localize(None) if element.tzinfo else element
        # A timestamp feature holds microseconds.
        return utc.floor("us").to_pydatetime()
    return element.item() if isinstance(element, np.generic) else element


def _array_column(arrays: list[Any], element_type: str, index: Any) -> Any:
    """A column of array values, which the SDK reads as an array of `element_type`.

    Arrays of a type in `_NUMPY_ELEMENTS` are NumPy arrays, as the SDK takes an embedding.
    A NumPy array holds no null, and the SDK's Avro writers convert none inside a list.
    So a column where such an array holds a null, or lies inside another array, is an Arrow column of the declared type.
    """
    import pandas as pd  # noqa: PLC0415 - pandas import cost is high

    depth, innermost = 0, element_type
    while innermost.startswith("array<") and innermost.endswith(">"):
        depth, innermost = depth + 1, innermost[len("array<") : -1]
    dtype = _NUMPY_ELEMENTS.get(innermost)
    if dtype is None:
        return pd.Series(arrays, index=index, dtype=object)
    if depth == 0 and all(
        not isinstance(row, list) or None not in row for row in arrays
    ):
        import numpy as np

        native = [
            None if row is None else np.asarray(row, dtype=dtype) for row in arrays
        ]
        return pd.Series(native, index=index, dtype=object)
    import pyarrow as pa  # noqa: PLC0415 - pyarrow import cost is high

    arrow_type = pa.from_numpy_dtype(dtype)
    for _ in range(depth + 1):
        arrow_type = pa.list_(arrow_type)
    column = pa.array(arrays, type=arrow_type)
    return pd.Series(pd.arrays.ArrowExtensionArray(column), index=index)


def _float_vector(value: list[Any], element_type: str) -> Any:
    """`value` as an array<float> or array<double> value in one NumPy conversion, when it holds only numbers its type holds.

    An embedding of hundreds of elements a row would otherwise take seconds a thousand rows.
    Other values use the column converter, which also handles missing and invalid elements.
    """
    import numpy as np  # noqa: PLC0415 - numpy import cost is high

    if element_type == "double" and all(
        type(item) is float and math.isfinite(item) for item in value
    ):
        return value
    dtype = {"float": "float32", "double": "float64"}.get(element_type)
    if dtype is None:
        return None
    # Exact types, as a bool is an int, and `_float_in` refuses it.
    if not all(type(element) in (int, float, _JsonFloat) for element in value):
        return None
    try:
        with np.errstate(over="ignore"):
            vector = np.asarray(value, dtype=dtype)
    except OverflowError:
        return None
    if not np.isfinite(vector).all():
        return None
    return vector if element_type == "float" else vector.tolist()


def _as_times(texts: Any, feature_type: str) -> Any:
    """ISO 8601 texts as timestamps, or as the calendar days they name.

    A timestamp without an offset is in UTC, as the SDK takes one, and one with an offset keeps its instant, whatever the other rows hold.
    A date is the day each value names, in its own offset.
    """
    import pandas as pd  # noqa: PLC0415 - pandas import cost is high

    # Other formats are refused: pandas would read 01/02/2024 by guessing which is the day.
    for text in texts:
        if text is not None and not _ISO8601.fullmatch(text):
            raise ValueError(f"{text!r} is not an ISO 8601 timestamp")
    if feature_type == "date":
        days = [None if t is None else pd.Timestamp(t).date() for t in texts]
        return pd.Series(days, index=texts.index, dtype=object)
    # Each value on its own: pandas 2 reads one format from the first row, and its "ISO8601" format gives a naive value the first row's offset.
    mixed = {"format": "mixed"} if int(pd.__version__.split(".")[0]) >= 2 else {}
    return pd.to_datetime(texts, utc=True, **mixed).dt.tz_localize(None)


class _JsonFloat(float):
    """A JSON number with a fraction or an exponent, which also keeps the digits it was written with.

    A float holds 53 bits, so `9007199254740993.0` would otherwise reach an integer feature as 9007199254740992.
    """

    __slots__ = ("text",)
    text: str


def _json_float(text: str) -> float:
    number = float(text)
    # Canonical tokens already round-trip through _written without other storage.
    if str(number) == text:
        return number
    exact = _JsonFloat(number)
    exact.text = text
    return exact


def _written(value: Any) -> str:
    """A value as it was written: a JSON number with its own digits."""
    return getattr(value, "text", None) or str(value)


def _string_integers(values: Any, dtype: str) -> Any:
    """Parse a column of signed integer tokens in bulk without a float intermediate."""
    import numpy as np
    import pandas as pd

    missing = values.isna().to_numpy()
    tokens = values.to_numpy()
    present = tokens[~missing] if missing.any() else tokens
    try:
        numbers = pd.to_numeric(present)
    except (ValueError, TypeError, OverflowError):
        return None
    # Decimal/exponent tokens and out-of-range numbers require their original digits.
    if numbers.dtype.kind not in "iu":
        return None
    bounds = np.iinfo(dtype.lower())
    if numbers.size and (
        int(numbers.min()) < bounds.min or int(numbers.max()) > bounds.max
    ):
        return None
    if missing.any():
        data = np.zeros(len(tokens), dtype=bounds.dtype)
        data[~missing] = numbers
    else:
        data = numbers.astype(bounds.dtype, copy=False)
    return pd.arrays.IntegerArray(data, missing)


def _exact_int(value: Any) -> int:
    """An integer feature's value: an integer, or a whole number written as a JSON number or as text."""
    if isinstance(value, bool):
        raise ValueError(f"{value} is not a number")
    if isinstance(value, int):
        return value
    text = _written(value).strip()
    digits = text[1:] if text.startswith(("-", "+")) else text
    if len(digits) <= 18 and digits.isdecimal():
        return int(text)
    if not _NUMBER.fullmatch(text):
        raise ValueError(f"{text!r} is not a number")
    exact = Decimal(text)
    if exact != exact.to_integral_value():
        raise ValueError(f"{text} is not a whole number")
    # Before `int`, which would spend minutes on an exponent such as 1e999999999.
    if not _BIGINT_MIN <= exact <= _BIGINT_MAX:
        raise ValueError(f"{text} is out of range for an integer feature")
    return int(exact)


_INFINITIES = {"inf", "+inf", "-inf", "infinity", "+infinity", "-infinity"}


def _float_column(values: Any, dtype: str) -> Any:
    """Cast a numeric column in bulk, checking overflow against the original tokens."""
    import numpy as np
    import pandas as pd

    kind = pd.api.types.infer_dtype(values, skipna=True)
    if kind in ("integer", "floating", "mixed-integer-float", "string", "empty"):
        try:
            with np.errstate(over="ignore"):
                numbers = values.to_numpy(dtype=dtype, na_value=np.nan)
        except (ValueError, TypeError, OverflowError):
            pass  # The scalar check identifies the invalid value below.
        else:
            infinite = np.isinf(numbers)
            if infinite.any():
                for value in values.to_numpy()[infinite]:
                    # An explicit infinity is valid. Only overflow of a finite token is an error.
                    text = _written(value)
                    if text.strip().lower() in _INFINITIES:
                        continue
                    if Decimal(text).is_finite():
                        raise ValueError(f"{text} is out of range for {dtype}")
            return pd.Series(numbers, index=values.index)
    convert = _float_in(dtype)
    numbers = [None if _is_missing(value) else convert(value) for value in values]
    return pd.Series(numbers, index=values.index, dtype=dtype)


def _float_in(dtype: str) -> Callable[[Any], float]:
    """`float`, refusing a finite value that `dtype` cannot hold rather than storing it as infinity."""
    import numpy as np  # noqa: PLC0415 - numpy import cost is high

    def convert(value: Any) -> float:
        if isinstance(value, bool):
            raise ValueError(f"{value} is not a number")
        number = float(value)
        with np.errstate(over="ignore"):
            held = np.dtype(dtype).type(number)
        if np.isinf(held) and Decimal(_written(value)).is_finite():
            raise ValueError(f"{_written(value)} is out of range for {dtype}")
        return number

    return convert


def _text(value: Any) -> str:
    """A string feature's value: text, or a number as it was written."""
    if isinstance(value, (bool, dict, list)):
        raise ValueError(f"{json.dumps(value)} is not text")
    return _written(value)


def _boolean(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        # By the digits written, which a float may have rounded to 0 or 1.
        number = Decimal(_written(value))
        if number in (0, 1):
            return number == 1
        raise ValueError(f"{_written(value)} is not a boolean")
    text = str(value).strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    raise ValueError(f"{value!r} is not a boolean")


# ISO 8601 as pandas reads it: a year, a month or a day (2024, 2024-01, 2024-01-02, 20240102), or a day and a time from the hour on (2024-01-02T12, 2024-01-02 12:34:56.789, 20240102T123456) with an optional offset.
_ISO8601 = re.compile(
    r"\d{4}(-\d{2}(-\d{2})?)?|\d{8}"
    r"|(\d{4}-\d{2}-\d{2}[T ]\d{2}(:\d{2}(:\d{2}(\.\d+)?)?)?"
    r"|\d{8}T\d{2}(\d{2}(\d{2}(\.\d+)?)?)?)"
    r"(Z|[+-]\d{2}(:?\d{2})?)?"
)
# A decimal number as text: an integer, a fraction or an exponent.
_NUMBER = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?")


_EPOCH = datetime(1970, 1, 1)


def _nanoseconds_since_epoch(moment: datetime) -> int:
    return (moment - _EPOCH) // timedelta(microseconds=1) * 1000


# The times a datetime holds, the years 1 to 9999, in nanoseconds since the epoch; pandas holds only 1677 to 2262.
_DATETIME_RANGE = (
    _nanoseconds_since_epoch(datetime.min),
    _nanoseconds_since_epoch(datetime.max),
)


def _all_within(numbers: Any, scale: int, bounds: tuple[int, int]) -> bool:
    """Whether each epoch number, in the unit of `scale` nanoseconds, is a time within `bounds`."""
    lowest, highest = bounds
    return all(lowest <= number * scale <= highest for number in numbers)


def _guessed_scale(numbers: list[Decimal] | tuple[int, int]) -> int:
    """The unit of a column's epoch numbers, in nanoseconds, as `pandas.read_json` guesses it: the first unit in which pandas can hold every one.

    So epoch seconds read as seconds, and the epoch milliseconds a JSON export writes read back exactly, being too large to be seconds, except for times within about 106 days of 1970, which only `--epoch-unit` tells apart.

    Raises:
        ValueError: No unit fits, or the numbers also fit as milliseconds after 2262 or before 1677, as a JSON export writes 9999-12-31, which pandas would read as a finer unit near 1970.
    """
    import pandas as pd  # noqa: PLC0415 - pandas import cost is high

    pandas_range = (pd.Timestamp.min.value, pd.Timestamp.max.value)
    scale = next(
        (s for s in _EPOCH_UNITS.values() if _all_within(numbers, s, pandas_range)),
        None,
    )
    if scale is None:
        raise ValueError("its epoch numbers are out of range for a timestamp")
    milliseconds = _EPOCH_UNITS["ms"]
    if scale < milliseconds and _all_within(numbers, milliseconds, _DATETIME_RANGE):
        raise ValueError(
            "its epoch numbers are milliseconds after 2262 or before 1677, "
            "or a finer unit near 1970; give the unit with --epoch-unit"
        )
    return scale


def _integer_timestamps(values: Any, unit: str | None) -> Any:
    """Convert integral epoch ticks without an intermediate float or ISO string."""
    import numpy as np
    import pandas as pd

    present = values.dropna()
    bounds = (int(present.min()), int(present.max()))
    scale = _EPOCH_UNITS[unit] if unit else _guessed_scale(bounds)
    if not _all_within(bounds, scale, (pd.Timestamp.min.value, pd.Timestamp.max.value)):
        raise ValueError(
            "its epoch numbers are out of range for a timestamp, which holds the years 1677 to 2262"
        )
    # Multiply only the present values so the NaT sentinel and exact ticks survive.
    ticks = np.full(len(values), pd.NaT.value, dtype="int64")
    ticks[values.notna()] = present.to_numpy(dtype="int64") * scale
    return pd.Series(ticks.view("datetime64[ns]"), index=values.index)


def _epoch_text(nanoseconds: int) -> str:
    """The ISO 8601 text of the time `nanoseconds` after the epoch, with every digit of its fraction."""
    seconds, fraction = divmod(nanoseconds, 10**9)
    text = (_EPOCH + timedelta(seconds=seconds)).isoformat()
    return f"{text}.{fraction:09d}" if fraction else text


def _epoch_number(value: Any, unit: str | None) -> Decimal | None:
    """A time cell's epoch number, with its written digits, or None for a cell that is not one.

    A JSON number is one; text, such as a CSV cell, is one only when `unit` is given, since `2000` is also the year 2000.
    """
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return Decimal(_written(value))
    if unit and isinstance(value, str) and _NUMBER.fullmatch(value.strip()):
        return Decimal(value.strip())
    return None


def _timestamp_texts(
    values: list[Any], unit: str | None = None, feature_type: str = "timestamp"
) -> list[str | None]:
    """The timestamps of a column as ISO 8601 text, None where one is missing.

    The epoch numbers of a column are read in `unit`, or without one in the unit `_guessed_scale` finds.
    Numbers are converted with their written digits, so a fraction of a millisecond is not rounded.
    A date column holds the days of the years 1 to 9999, and a timestamp column only the times pandas holds.
    """
    import pandas as pd  # noqa: PLC0415 - pandas import cost is high

    numbers = {
        index: number
        for index, value in enumerate(values)
        if (number := _epoch_number(value, unit)) is not None
    }
    scale = _EPOCH_UNITS[unit] if unit else _guessed_scale(list(numbers.values()))
    if feature_type == "date":
        bounds, years = _DATETIME_RANGE, "1 to 9999"
    else:
        bounds, years = (pd.Timestamp.min.value, pd.Timestamp.max.value), "1677 to 2262"
    if not _all_within(numbers.values(), scale, bounds):
        raise ValueError(
            f"its epoch numbers are out of range for a {feature_type}, which holds the years {years}"
        )
    texts: list[str | None] = []
    for index, value in enumerate(values):
        if index in numbers:
            nanoseconds = int((numbers[index] * scale).to_integral_value())
            texts.append(_epoch_text(nanoseconds))
        else:
            texts.append(None if value is None else str(value))
    return texts


@fg_group.command("derive")
@click.argument("name")
@click.option("--base", "base_fg", required=True, help="Base feature group name.")
@click.option(
    "--join",
    "joins",
    multiple=True,
    help='Join spec, repeatable: "<fg>[:<ver>] <INNER|LEFT|RIGHT|FULL> <on>[=<right_on>][,...] [prefix]"; a composite key is comma-separated.',
)
@click.option(
    "--primary-key", "primary_key", required=True, help="Comma-separated primary keys."
)
@click.option(
    "--event-time", "event_time", help="Event-time column for the derived FG."
)
@click.option("--online", is_flag=True, help="Enable online store for the derived FG.")
@click.option("--description", default="", help="Free-form description.")
@click.pass_context
def fg_derive(
    ctx: click.Context,
    name: str,
    base_fg: str,
    joins: tuple[str, ...],
    primary_key: str,
    event_time: str | None,
    online: bool,
    description: str,
) -> None:
    """Create a feature group by joining existing ones.

    \f
    Args:
        ctx: Click context.
        name: Derived feature group name.
        base_fg: Base feature group on the left side of the join.
        joins: One or more join specs.
        primary_key: Comma-separated primary keys.
        event_time: Event-time column for the derived FG.
        online: Whether to enable online storage.
        description: Free-form description.
    """
    # The parents come from the store `hops fg --featurestore` names; the derived group goes in the project's own.
    fs = session.get_feature_store(ctx)
    source = _source_store(ctx)
    try:
        base = versions.feature_group(source, base_fg, None)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not find base feature group '{base_fg}': {exc}"
        ) from exc
    if base is None:
        raise click.ClickException(f"Base feature group '{base_fg}' not found.")

    query = base.select_all()
    parents = [base]
    for raw in joins:
        spec = _parse_join(raw)
        try:
            other = versions.feature_group(source, spec.fg_name, spec.version)
        except Exception as exc:  # noqa: BLE001
            raise click.ClickException(
                f"Could not find joined feature group '{spec.fg_name}': {exc}"
            ) from exc
        if other is None:
            raise click.ClickException(
                f"Joined feature group '{spec.fg_name}' not found."
            )
        parents.append(other)
        query = query.join(
            other.select_all(),
            **spec.join_kwargs(),
            join_type=spec.join_type.lower(),
            prefix=spec.prefix,
        )

    try:
        with output.sdk_quiet():
            fg = fs.create_feature_group(
                name=name,
                description=description or f"Derived from {base_fg}",
                primary_key=_split_csv(primary_key) or None,
                event_time=event_time,
                online_enabled=online,
                parents=parents,
            )
            _insert_rows(fg, query.read())
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not derive feature group: {exc}") from exc

    output.success("✓ Derived feature group %s from %s", name, base_fg)


@fg_feature_group.command("add")
@click.argument("name")
@click.option(
    "--features",
    "features_spec",
    required=True,
    help='New columns "name:type[:description]", e.g. "score:double:Risk score,tier:string". '
    "Types are Hive names: int is 32-bit, bigint 64-bit; a description holds no comma.",
)
@click.option("--version", type=int, help="Feature group version; defaults to latest.")
@click.pass_context
def fg_append_features(
    ctx: click.Context, name: str, features_spec: str, version: int | None
) -> None:
    """Add columns to a feature group, keeping its version.

    Append-only schema evolution: it keeps the same feature group version so
    downstream consumers are never disturbed. Existing columns cannot be
    dropped, renamed, or retyped from here; that is a breaking change, so bump
    to a new version instead. New columns cannot be primary or partition keys,
    and existing rows are not backfilled (they read null until reinserted).
    Feature views built on this feature group keep their old projection and do
    not see the appended columns; create a new feature view to use them.

    \f
    Args:
        ctx: Click context.
        name: Feature group name.
        features_spec: New columns as comma-separated `name:type[:description]` items.
        version: Feature group version; defaults to latest.
    """
    fg = _get_fg(ctx, name, version)
    features = _build_features(features_spec)
    if not features:
        raise click.UsageError("Provide at least one new column via --features.")
    try:
        fg.append_features(features)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not add features to feature group '{name}': {exc}"
        ) from exc
    output.success("✓ Appended %d feature(s) to %s", len(features), name)


@fg_group.command("update")
@click.argument("name")
@click.option(
    "--version", type=int, help="Feature group version; required when multiple exist."
)
@click.option(
    "--online",
    is_flag=True,
    help="Enable the online feature store on this version and copy its offline rows there.",
)
@click.option(
    "--no-backfill",
    is_flag=True,
    help="With --online: leave the online store empty; later inserts fill it.",
)
@click.pass_context
def fg_update(
    ctx: click.Context, name: str, version: int | None, online: bool, no_backfill: bool
) -> None:
    """Change an existing feature group in place.

    `--online` turns on online storage for this version, as Hopsworks allows for a
    managed or external feature group, then copies the offline rows into it, so a
    feature view reading it serves them at once. The rows are cast to the group's
    declared types and checked first: rows that cannot be copied leave the group
    offline, and the command fails with the reason.

    \f
    Args:
        ctx: Click context.
        name: Feature group name.
        version: Specific version.
        online: Enable online storage.
        no_backfill: Skip copying the offline rows.
    """
    import time

    if not online:
        raise click.UsageError("Nothing to update: pass --online.")
    fg = _get_fg(ctx, name, version, exact=True)
    label = f"'{name}' v{getattr(fg, 'version', '?')}"
    if getattr(fg, "_stream", False):
        # The backend refuses it (STREAM_FEATURE_GROUP_ONLINE_DISABLE_ENABLE).
        raise click.ClickException(
            f"Could not enable online storage on feature group {label}: Hopsworks enables it in "
            "place only on a managed or external feature group, and this one is a stream "
            "feature group. Create the next version with --online "
            f"(`hops fg create {name} --version <n> --online ...`) and insert its rows there."
        )
    rows = None
    started = time.time()
    if not no_backfill:
        try:
            rows = fg.read()
        except Exception as exc:  # noqa: BLE001
            raise click.ClickException(
                f"Could not read the offline rows of feature group {label}: {exc}"
            ) from exc
        if len(rows) > 0:
            # Checked before the switch, so rows that cannot be copied leave the group as it was.
            try:
                rows = _rows_as_declared(fg, rows)
                _check_online_copy(fg, rows)
            except Exception as exc:  # noqa: BLE001
                raise click.ClickException(
                    f"Could not copy the offline rows of feature group {label} online: {exc}"
                ) from exc
    if getattr(fg, "online_enabled", False):
        output.info(f"Feature group {label} is already online.")
    else:
        try:
            fg._feature_group_engine._feature_group_api._update_metadata(
                fg, fg, "enableOnline", True
            )
        except Exception as exc:  # noqa: BLE001
            raise click.ClickException(
                f"Could not enable online storage on feature group {label}: {exc}"
            ) from exc
        output.success(f"✓ Online storage enabled on feature group {label}")
    if rows is None:
        return
    if len(rows) == 0:
        output.info("No offline rows to copy.")
        return
    write_options = {"wait_for_online_ingestion": True}
    try:
        with output.sdk_quiet():
            if _fg_type_label(fg) == "external":
                # An external group's insert writes to the online store only.
                fg.insert(rows, write_options=write_options)
            else:
                fg.insert(rows, storage="online", write_options=write_options)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not copy the offline rows of feature group {label} online: {exc}"
        ) from exc
    output.success(
        f"✓ Copied {len(rows)} offline rows online in {time.time() - started:.1f}s"
    )


def _rows_as_declared(fg: Any, rows: Any) -> Any:
    """Cast the columns of `rows` the insert's schema check refuses to the group's declared types.

    `fg.read()` returns decimals as Decimal objects, whose precision pyarrow takes from the
    values, and a narrow source integer as int32. The cast is the one the SDK's Delta write
    makes (`DeltaEngine._cast_to_declared_types`); it is safe, so a value that does not fit
    raises instead of being cut.
    """
    import pandas as pd
    import pyarrow as pa
    from hsfs.core.delta_engine import DeltaEngine

    if not isinstance(rows, pd.DataFrame):
        return rows
    table = pa.Table.from_pandas(rows, preserve_index=False)
    typed = rows.copy(deep=False)
    for name in table.column_names:
        column = table.select([name])
        try:
            cast = DeltaEngine._cast_to_declared_types(column, fg)
        except pa.ArrowInvalid as exc:
            raise ValueError(f"{name}: {exc}") from exc
        if cast.schema != column.schema:
            # An Arrow-backed column keeps its type through the SDK's schema parse.
            typed[name] = pd.Series(
                pd.arrays.ArrowExtensionArray(cast.column(0)), index=rows.index
            )
    return typed


def _check_online_copy(fg: Any, rows: Any) -> None:
    """Run the schema checks the online insert of `rows` will run, without writing.

    Each group type's engine checks with its own arguments: an external group's
    (`ExternalFeatureGroupEngine._insert`), a managed group's with online storage on
    (`FeatureGroupEngine._insert`).
    """
    from hsfs import engine
    from hsfs.core.schema_validation import DataFrameValidator

    sdk = engine._get_instance()
    frame = sdk._convert_to_default_dataframe(rows)
    fg_engine = fg._feature_group_engine
    if _fg_type_label(fg) == "external":
        schema = sdk._parse_schema_feature_group(frame)
        fg_engine._verify_schema_compatibility(fg.columns, schema)
        return
    schema = sdk._parse_schema_feature_group(
        frame, fg.time_travel_format, features=fg.columns
    )
    schema = DataFrameValidator()._validate_schema(fg, frame, schema)
    fg_engine._verify_schema_compatibility(
        fg_engine._columns_for_user_schema(fg),
        schema,
        timestamp_ntz_converts=fg.time_travel_format == "DELTA",
        numbers_widen=fg_engine._python_delta_write(fg),
    )


@fg_group.command("delete")
@click.argument("name")
@click.option(
    "--version", type=int, help="Feature group version; required when multiple exist."
)
@click.option("--yes", is_flag=True, help="Skip the interactive confirmation prompt.")
@click.option(
    "--force",
    is_flag=True,
    help="Delete even if used by feature views, leaving those feature views in place.",
)
@click.option(
    "--delete-feature-views",
    is_flag=True,
    help="Also delete the feature views that depend on this feature group, along with "
    "their training data.",
)
@click.option(
    "--keep-data",
    is_flag=True,
    help="Keep the offline data the feature group stores on its S3, GCS or Glue data "
    "source. Needs Hopsworks 5.3 or later.",
)
@click.pass_context
def fg_delete(
    ctx: click.Context,
    name: str,
    version: int | None,
    yes: bool,
    force: bool,
    delete_feature_views: bool,
    keep_data: bool,
) -> None:
    """Delete a feature group and all its data.

    \f
    Args:
        ctx: Click context.
        name: Feature group name.
        version: Specific version to delete.
        yes: Skip confirmation when True.
        force: Delete even if feature views depend on it, leaving them in place.
        delete_feature_views: Also delete the dependent feature views and their training data.
        keep_data: Keep the offline data on the feature group's S3, GCS or Glue data source.
    """
    fg = _get_fg(ctx, name, version, exact=True)
    if not yes:
        if delete_feature_views:
            extra = " Any feature views using it (and their training data) will also be deleted."
        elif force:
            extra = (
                " It will be deleted even if feature views depend on it; "
                "those feature views are left in place but will no longer work."
            )
        else:
            extra = ""
        if _fg_type_label(fg) == "external":
            wipes = (
                "This removes its metadata and any online rows; the external "
                "table is left untouched."
            )
        elif keep_data:
            wipes = (
                "This removes its metadata and online data; its offline data on "
                "the data source is kept."
            )
        else:
            wipes = "This wipes all offline and online data."
        target = f"feature group '{name}' v{getattr(fg, 'version', '?')}"
        store = getattr(fg, "feature_store_name", None)
        if isinstance(store, str) and store != session.get_feature_store(ctx).name:
            target += f" of the shared feature store '{store}'"
        if _connector_store(fg):
            # The backend deletes every object under the location, whoever wrote it.
            target += f" and every object under {fg.location}"
        output.confirm(f"Delete {target}? {wipes}{extra}", f"Deleting {target}")
    try:
        fg.delete(
            force=force,
            delete_feature_views=delete_feature_views,
            delete_data=not keep_data,
        )
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not delete feature group '{name}': {exc}"
        ) from exc
    output.success("✓ Deleted feature group %s", name)


@fg_stats_group.command("compute")
@click.argument("name")
@click.option("--version", type=int, help="Feature group version.")
@click.pass_context
def fg_stats_compute(ctx: click.Context, name: str, version: int | None) -> None:
    """Compute statistics and wait; turns them on if off.

    \f
    Args:
        ctx: Click context.
        name: Feature group name.
        version: Feature group version.
    """
    fg = _get_fg(ctx, name, version)
    # compute_statistics() only warns on a group with statistics off, so they are
    # turned on and persisted first.
    if not fg.statistics_config.enabled:
        fg.statistics_config.enabled = True
        try:
            fg.update_statistics_config()
        except Exception as exc:  # noqa: BLE001
            raise click.ClickException(
                f"Could not turn statistics on for feature group '{name}': {exc}"
            ) from exc
        output.success("✓ Enabled statistics on %s v%s", fg.name, fg.version)
    try:
        fg.compute_statistics()
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not compute statistics of feature group '{name}': {exc}"
        ) from exc
    output.success("✓ Computed statistics for %s v%s", fg.name, fg.version)


@fg_stats_group.command("info")
@click.argument("name")
@click.option("--version", type=int, help="Feature group version.")
@click.pass_context
def fg_stats_info(ctx: click.Context, name: str, version: int | None) -> None:
    """Show the latest statistics per feature.

    \f
    Args:
        ctx: Click context.
        name: Feature group name.
        version: Feature group version.
    """
    fg = _get_fg(ctx, name, version)
    try:
        stats = fg.statistics
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not read stats: {exc}") from exc

    if stats is None:
        if output.JSON_MODE:
            output.print_json({"statistics": None})
            return
        output.info(
            "No statistics for %s v%s yet; compute them with `hops fg stats compute %s --version %s`.",
            fg.name,
            fg.version,
            fg.name,
            fg.version,
        )
        return

    if output.JSON_MODE:
        to_dict = getattr(stats, "to_dict", None)
        output.print_json(to_dict() if callable(to_dict) else {"stats": str(stats)})
        return

    fds = getattr(stats, "feature_descriptive_statistics", None)
    if not fds:
        output.info("%s", stats)
        return
    rows = [
        [
            getattr(s, "feature_name", "?"),
            _stat_num(getattr(s, "count", None), as_int=True),
            _stat_num(getattr(s, "completeness", None)),
            _stat_num(getattr(s, "min", None)),
            _stat_num(getattr(s, "max", None)),
            _stat_num(getattr(s, "mean", None)),
            _stat_num(getattr(s, "stddev", None)),
        ]
        for s in fds
    ]
    output.print_table(
        ["FEATURE", "COUNT", "COMPLETE", "MIN", "MAX", "MEAN", "STDDEV"], rows
    )


@fg_group.command("search")
@click.argument("name")
@click.option(
    "--vector", required=True, help='Comma-separated query vector, e.g. "0.1,0.2,0.3".'
)
@click.option("--col", help="Embedding column name; inferred when only one exists.")
@click.option(
    "--k", type=int, default=5, show_default=True, help="Number of neighbors."
)
@click.option("--version", type=int, help="Feature group version.")
@click.pass_context
def fg_search(
    ctx: click.Context,
    name: str,
    vector: str,
    col: str | None,
    k: int,
    version: int | None,
) -> None:
    """KNN similarity search on an embedding column.

    \f
    Args:
        ctx: Click context.
        name: Feature group name.
        vector: Comma-separated query vector.
        col: Embedding column; inferred when omitted.
        k: Number of neighbors to return.
        version: Feature group version.
    """
    fg = _get_fg(ctx, name, version)
    try:
        query = [float(x) for x in vector.split(",") if x.strip()]
    except ValueError as exc:
        raise click.BadParameter(
            f"Invalid vector: {exc}", param_hint="--vector"
        ) from exc

    try:
        results = fg.find_neighbors(embedding=query, col=col, k=k)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not search feature group '{name}': {exc}"
        ) from exc

    if output.JSON_MODE:
        output.print_json(
            [{"score": score, "row": list(row)} for score, row in results or []]
        )
        return
    rows = [
        [f"{score:.4f}", ", ".join(str(v) for v in row)] for score, row in results or []
    ]
    output.print_table(["SCORE", "ROW"], rows)


# Printed to stderr rather than raised as a DeprecationWarning: Python's default filters hide
# DeprecationWarning outside __main__, and these commands run from click, so the one audience that
# needs to read this would never see it.
_KEYWORD_SEMANTICS_CHANGED = (
    "The *-keyword commands now operate on keywords (plain labels without "
    "values); tag name/value pairs moved to 'hops fg tag list/add-tag/remove-tag'."
)


@fg_keyword_group.command("list")
@click.argument("name")
@click.option("--version", type=int, help="Feature group version.")
@click.pass_context
def fg_keywords(ctx: click.Context, name: str, version: int | None) -> None:
    """Show all keywords attached to a feature group.

    \f
    Args:
        ctx: Click context.
        name: Feature group name.
        version: Feature group version.
    """
    output.warn(_KEYWORD_SEMANTICS_CHANGED)
    fg = _get_fg(ctx, name, version)
    try:
        keywords = fg.get_keywords_metadata()
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not read keywords: {exc}") from exc

    if output.JSON_MODE:
        output.print_json(
            {k: output.format_ts(v, empty=None) for k, v in (keywords or {}).items()}
        )
        return
    rows = [[k, output.format_ts(v)] for k, v in (keywords or {}).items()]
    output.print_table(["KEYWORD", "ADDED"], rows)


@fg_keyword_group.command("add")
@click.argument("name")
@click.argument("keyword")
@click.option(
    "--value",
    default=None,
    help="Retired. Keywords carry no value; use 'hops fg tag add' for name/value tags.",
)
@click.option("--version", type=int, help="Feature group version.")
@click.pass_context
def fg_add_keyword(
    ctx: click.Context, name: str, keyword: str, value: str | None, version: int | None
) -> None:
    """Attach a keyword to a feature group.

    \f
    Args:
        ctx: Click context.
        name: Feature group name.
        keyword: The keyword.
        value: Retired; fails loudly when supplied.
        version: Feature group version.
    """
    output.warn(_KEYWORD_SEMANTICS_CHANGED)
    # Failing beats both alternatives: dropping the option outright would make
    # scripts that passed it die on "no such option", while accepting it would
    # silently turn their tag write into a keyword write.
    if value is not None:
        raise click.UsageError(
            "--value is retired: keywords carry no value. To write a "
            f"name/value tag use: hops fg tag add {name} {keyword} --value ..."
        )
    fg = _get_fg(ctx, name, version)
    try:
        fg.add_keywords([keyword])
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not add keyword: {exc}") from exc
    output.success("✓ Added keyword '%s' to %s", keyword, name)


@fg_keyword_group.command("remove")
@click.argument("name")
@click.argument("keyword")
@click.option(
    "--version", type=int, help="Feature group version; required when multiple exist."
)
@click.pass_context
def fg_remove_keyword(
    ctx: click.Context, name: str, keyword: str, version: int | None
) -> None:
    """Remove a keyword from a feature group.

    \f
    Args:
        ctx: Click context.
        name: Feature group name.
        keyword: The keyword.
        version: Feature group version.
    """
    output.warn(_KEYWORD_SEMANTICS_CHANGED)
    fg = _get_fg(ctx, name, version, exact=True)
    try:
        fg.delete_keyword(keyword)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not remove keyword: {exc}") from exc
    output.success("✓ Removed keyword '%s' from %s", keyword, name)


@fg_tag_group.command("list")
@click.argument("name")
@click.option("--version", type=int, help="Feature group version.")
@click.pass_context
def fg_tags(ctx: click.Context, name: str, version: int | None) -> None:
    """Show all tags attached to a feature group.

    \f
    Args:
        ctx: Click context.
        name: Feature group name.
        version: Feature group version.
    """
    fg = _get_fg(ctx, name, version)
    try:
        tags = fg.get_tags_metadata()
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not read tags: {exc}") from exc
    output.render_tags(tags)


@fg_tag_group.command("add")
@click.argument("name")
@click.argument("tag")
@click.option("--value", required=True, help="Tag value, JSON or a plain string.")
@click.option("--version", type=int, help="Feature group version.")
@click.pass_context
def fg_add_tag(
    ctx: click.Context, name: str, tag: str, value: str, version: int | None
) -> None:
    """Attach a tag (name/value pair) to a feature group.

    \f
    Args:
        ctx: Click context.
        name: Feature group name.
        tag: Tag name (a registered tag schema).
        value: Tag value, JSON or a plain string.
        version: Feature group version.
    """
    fg = _get_fg(ctx, name, version)
    try:
        fg.add_tag(name=tag, value=output.parse_tag_value(value))
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not add tag: {exc}") from exc
    output.success("✓ Added tag '%s' to %s", tag, name)


@fg_tag_group.command("remove")
@click.argument("name")
@click.argument("tag")
@click.option(
    "--version", type=int, help="Feature group version; required when multiple exist."
)
@click.pass_context
def fg_remove_tag(ctx: click.Context, name: str, tag: str, version: int | None) -> None:
    """Remove a tag from a feature group.

    \f
    Args:
        ctx: Click context.
        name: Feature group name.
        tag: Tag name.
        version: Feature group version.
    """
    fg = _get_fg(ctx, name, version, exact=True)
    try:
        fg.delete_tag(tag)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not remove tag: {exc}") from exc
    output.success("✓ Removed tag '%s' from %s", tag, name)


# region Helpers


def _stat_num(value: Any, as_int: bool = False) -> str:
    """Format a single statistic for the table view; ``None`` renders as ``-``."""
    if value is None:
        return "-"
    if as_int and isinstance(value, (int, float)):
        return str(int(value))
    if isinstance(value, float):
        return f"{value:.4g}"
    return str(value)


def _truncate_cell(value: Any, width: int = 60) -> str:
    """Collapse a wide list/array cell to a length + head preview.

    Embeddings and struct arrays would otherwise blow up the row; long scalars
    are truncated to ``width``.
    """
    is_seq = isinstance(value, (list, tuple)) or (
        hasattr(value, "tolist") and hasattr(value, "__len__")
    )
    if is_seq:
        try:
            size = len(value)
            head = ", ".join(str(x)[:12] for x in islice(value, 3))
        except TypeError:
            pass  # A zero-dimensional array displays as a scalar.
        else:
            tail = ", …" if size > 3 else ""
            return f"[len={size}] {head}{tail}"
    # A line break in a value (an address) would split the table row.
    text = " ".join(str(value).splitlines())
    return text if len(text) <= width else text[: width - 1] + "…"


def _reason(exc: Exception) -> str:
    """The server's user message of a REST error, else the exception text."""
    response = getattr(exc, "response", None)
    try:
        body = response.json()
    except Exception:  # noqa: BLE001 - no response or not JSON
        return str(exc)
    return body.get("usrMsg") or body.get("errorMsg") or str(exc)


def _split_csv(value: str | None) -> list[str]:
    if not value:
        return []
    return [v.strip() for v in value.split(",") if v.strip()]


def _check_hopsfs_path(project: Any, connector: Any, path: str) -> None:
    """Refuse a path that is not in the HopsFS data source's dataset, before Hopsworks fails on it.

    Hopsworks answers a missing path with "Schema fetch failed ... Detail: Failed". A
    dataset outside this project, or a listing that fails, is left to Hopsworks.

    Args:
        project: The SDK project.
        connector: The HopsFS storage connector.
        path: The `--path`, relative to the connector's dataset.

    Raises:
        click.ClickException: If the path does not exist, naming what the dataset holds.
    """
    root = (getattr(connector, "_hopsfs_path", None) or "").rstrip("/")
    prefix = f"/Projects/{getattr(project, 'backing_name', None)}/"
    if not root.startswith(prefix):
        return
    dataset = getattr(connector, "_dataset_name", None) or root.rsplit("/", 1)[-1]
    sub = path.strip("/")
    api = project.get_dataset_api()
    try:
        if not sub or api.exists(f"{root}/{sub}"[len(prefix) :]):
            return
        names = sorted(
            e.rstrip("/").rsplit("/", 1)[-1] for e in api.list(root[len(prefix) :])
        )
    except Exception:  # noqa: BLE001
        return
    if not names:
        raise click.ClickException(
            f"{sub} does not exist in dataset {dataset}: the dataset is empty."
        )
    shown = ", ".join(names[:10]) + (", ..." if len(names) > 10 else "")
    raise click.ClickException(
        f"{sub} does not exist in dataset {dataset}; it has {len(names)} entries: {shown}."
    )


def _build_features(spec: str | None) -> list[Any]:
    """Parse ``--features`` into a list of SDK ``Feature`` objects.

    Args:
        spec: ``name:type[:description]`` items separated by commas, or None.
            A comma or colon inside a type's brackets, as in ``map<string,string>``, ``decimal(10,2)`` or ``struct<a:int>``, belongs to the type.
            A description runs to the next comma, so it may hold colons but no comma.

    Returns:
        A list of ``hsfs.feature.Feature`` instances.

    Raises:
        click.BadParameter: An item has no type, or its type's brackets are not closed.
    """
    if not spec:
        return []
    from hsfs.feature import Feature  # noqa: PLC0415

    out = []
    rest = spec.lstrip(", ")
    while rest:
        name, colon, rest = rest.partition(":")
        dtype = ""
        if colon and "," not in name:
            dtype, rest = _leading_type(rest)
        if not dtype.strip():
            raise click.BadParameter(
                f"Feature '{name.split(',')[0].strip()}' must be 'name:type[:description]'.",
                param_hint="--features",
            )
        description = None
        if rest.startswith(":"):
            description, _, rest = rest[1:].partition(",")
        out.append(
            Feature(
                name.strip(),
                dtype.strip(),
                description=(description or "").strip() or None,
            )
        )
        rest = rest.lstrip(", ")
    return out


def _leading_type(text: str) -> tuple[str, str]:
    """The type that starts `text`, up to a comma or colon outside its brackets, and the text after it."""
    depth, end = 0, len(text)
    for index, char in enumerate(text):
        if char in "<(":
            depth += 1
        elif char in ">)":
            depth -= 1
        elif char in ",:" and depth == 0:
            end = index
            break
        if depth < 0:
            end = index + 1
            break
    if depth:
        raise click.BadParameter(
            f"Type '{text[:end].strip()}' does not match its brackets.",
            param_hint="--features",
        )
    return text[:end], text[end:]


def _build_embedding(spec: str) -> tuple[Any, Any]:
    """Parse ``--embedding`` into an ``(EmbeddingIndex, Feature)`` pair.

    Args:
        spec: ``col:dim[:metric]``, where metric is ``l2_norm``, ``cosine`` (the default) or ``dot_product``.

    Returns:
        Tuple of the EmbeddingIndex to attach to the FG and the array feature.
    """
    parts = spec.split(":")
    if len(parts) < 2:
        raise click.BadParameter(
            f"Embedding '{spec}' must be 'col:dim[:metric]'.",
            param_hint="--embedding",
        )
    col = parts[0].strip()
    try:
        dim = int(parts[1])
    except ValueError as exc:
        raise click.BadParameter(f"Embedding dim must be int: {exc}") from exc
    metric = parts[2].strip() if len(parts) >= 3 else "cosine"
    from hsfs.embedding import EmbeddingIndex, SimilarityFunctionType  # noqa: PLC0415
    from hsfs.feature import Feature  # noqa: PLC0415

    metrics = (
        SimilarityFunctionType.L2,
        SimilarityFunctionType.COSINE,
        SimilarityFunctionType.DOT_PRODUCT,
    )
    if metric not in metrics:
        raise click.BadParameter(
            f"Embedding metric must be one of {', '.join(metrics)}, got '{metric}'.",
            param_hint="--embedding",
        )
    index = EmbeddingIndex()
    index.add_embedding(col, dim, similarity_function_type=metric)
    feature = Feature(col, "array<float>")
    return index, feature


def _generate_dataframe(fg: Any, n: int) -> Any:
    """Build a synthetic DataFrame matching the feature group schema.

    Values are drawn from simple distributions keyed by the declared SDK type
    so that an ``insert`` smoke-test does not require real data, and each column
    is converted to its declared type as the rows of a file are.

    Args:
        fg: Feature group with a populated ``features`` list.
        n: Number of rows to generate.

    Returns:
        A pandas DataFrame.
    """
    import pandas as pd  # noqa: PLC0415

    dimensions = {e["name"]: e["dimension"] for e in _embeddings(fg)}
    data: dict[str, Any] = {}
    for feat in getattr(fg, "features", []) or []:
        name = getattr(feat, "name", None)
        if not name:
            continue
        dtype = str(getattr(feat, "type", "") or "").lower()
        if dtype in _INTEGER_DTYPES:
            import numpy as np

            numbers = np.arange(n, dtype="int64") % _integer_max(dtype) + 1
            data[name] = pd.array(numbers, dtype=_INTEGER_DTYPES[dtype])
            continue
        size = dimensions.get(name, 3)
        values = [_synth_value(dtype, i, size) for i in range(n)]
        data[name] = _as_feature_type(pd.Series(values, dtype=object), dtype)
    return pd.DataFrame(data)


@cache
def _integer_max(dtype: str) -> int:
    import numpy as np

    return np.iinfo(_INTEGER_DTYPES[dtype].lower()).max


def _synth_value(dtype: str, i: int, size: int = 3) -> Any:
    """A synthetic value of `dtype`; an array holds `size` elements."""
    if dtype.startswith("array<"):
        element_type = dtype[len("array<") : -1]
        return [_synth_value(element_type, i) for _ in range(size)]
    if dtype in _INTEGER_DTYPES:
        return i % _integer_max(dtype) + 1
    if "double" in dtype or "float" in dtype:
        return round(random.random() * 100, 2)  # noqa: S311 - synthetic data only
    if "bool" in dtype:
        return bool(i % 2)
    if "timestamp" in dtype or "date" in dtype:
        import pandas as pd  # noqa: PLC0415

        return pd.Timestamp("2026-01-01") + pd.Timedelta(days=i)
    return f"val_{i}"


def _parse_join(raw: str) -> joinspec.JoinSpec:
    try:
        return joinspec.parse(raw)
    except joinspec.JoinSpecError as exc:
        raise click.BadParameter(str(exc), param_hint="--join") from exc
