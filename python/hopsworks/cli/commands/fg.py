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

import json
import random
import re
import sys
from pathlib import Path
from typing import Any

import click
from hopsworks.cli import joinspec, lineage, output, rest_endpoint, session, versions
from hopsworks.cli.commands.alert import fg_alert_group
from hopsworks.cli.commands.embed import fg_embed_group
from hopsworks.cli.commands.job import _ts_label, _ts_or_none
from hopsworks.cli.commands.parse import fg_parse_group


@click.group("fg")
def fg_group() -> None:
    """Feature groups: tables of features."""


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
    "--limit", "n", type=int, default=10, show_default=True, help="Number of rows."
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
        known = {f.name for f in fg.features}
        missing = [c for c in wanted if c not in known]
        if missing:
            raise click.BadParameter(
                f"Unknown column(s): {', '.join(missing)}", param_hint="--columns"
            )
        query = fg.select(wanted)
    try:
        # show() pushes the limit into the query, so a ten-row preview of a
        # large table reads ten rows rather than the whole group.
        shown = query.show(n, online=online)
        # The Python engine returns a DataFrame; the online vector-index path
        # returns plain rows, which take the selected features' names.
        df = (
            shown
            if isinstance(shown, pd.DataFrame)
            else pd.DataFrame(
                shown, columns=[f.name for f in query._left_features] or None
            )
        )
    except Exception as exc:  # noqa: BLE001 - SDK raises a bag of types
        raise click.ClickException(f"Could not read feature group: {exc}") from exc
    # The online vector-index read ignores the query's selection.
    if wanted:
        df = df[wanted]

    if output.JSON_MODE:
        output.print_json(df.to_dict(orient="records"))
        return

    cols = list(df.columns)
    # itertuples keeps each column's dtype; iterrows upcasts a row of ints and floats to float.
    rows = [
        [_truncate_cell(v) for v in row]
        for row in df.itertuples(index=False, name=None)
    ]
    output.print_table(cols, rows)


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
    own = session.get_feature_store(ctx)
    last_exc: Exception | None = None
    # The own store answers most lookups; the shared stores are listed only on a miss.
    if featurestore is None or featurestore == getattr(own, "name", None):
        try:
            fg = versions.feature_group(own, name, version, exact=exact)
        except versions.AmbiguousVersionError:
            raise
        except Exception as exc:  # noqa: BLE001 - not in this store, try the next
            fg, last_exc = None, exc
        if fg is not None:
            return fg
    if featurestore is None or featurestore != getattr(own, "name", None):
        own_id = getattr(own, "id", None)
        stores = [
            s
            for s in session.get_accessible_feature_stores(ctx)
            if getattr(s, "id", None) != own_id
        ]
        if featurestore is not None:
            stores = [s for s in stores if getattr(s, "name", None) == featurestore]
            if not stores:
                raise click.ClickException(
                    f"Feature store '{featurestore}' is not accessible from this project."
                )
        for fs in stores:
            try:
                fg = versions.feature_group(fs, name, version, exact=exact)
            except versions.AmbiguousVersionError:
                raise
            except Exception as exc:  # noqa: BLE001 - not in this store, try the next
                last_exc = exc
                continue
            # The SDK returns None (rather than raising) when a store lacks the
            # feature group; keep searching the remaining accessible stores.
            if fg is not None:
                return fg
    suffix = f": {last_exc}" if last_exc else ""
    raise click.ClickException(
        f"Feature group '{name}' not found in any accessible feature store{suffix}"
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
    from hopsworks.cli.commands import (
        datasource as ds_cmd,  # noqa: PLC0415 - it imports fg
    )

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
    data_source = ds_cmd._resolve_table(data_source, table, database)
    if strategy.startswith("incremental-"):
        _require_source_cursor(data_source, cursor)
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


def _require_source_cursor(data_source, cursor: str) -> None:
    """Refuse an incremental cursor the source does not return: the worker reads it before any transform runs.

    This is the preview the group's save reads anyway (schema_from_data_source), so the save
    that follows gets it from the cache. A failed or empty preview is left to the save, which
    refuses it with its own message. Names compare as dlt normalizes them (updatedAt is
    updated_at), and a nested REST path matches on its first segment.
    """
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
):
    """The sink feature group on ``data_source``, saved: its schema read from the source."""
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
@click.pass_context
def fg_insert(
    ctx: click.Context,
    name: str,
    version: int | None,
    file_path: str | None,
    generate: int | None,
    online: bool,
) -> None:
    """Insert rows from a file, stdin or synthetic data.

    \f
    Args:
        ctx: Click context.
        name: Feature group name.
        version: Feature group version.
        file_path: CSV or JSON file path. When omitted, read JSON from stdin.
        generate: Generate N synthetic rows instead.
        online: When True, pass `start_offline_materialization=False`.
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
    elif file_path:
        path = Path(file_path)
        df = pd.read_csv(path) if path.suffix.lower() == ".csv" else pd.read_json(path)
    else:
        data = sys.stdin.read()
        if not data.strip():
            raise click.UsageError(
                "No data provided. Pass --file, --generate N, or pipe JSON on stdin."
            )
        df = pd.DataFrame(json.loads(data))

    _parse_time_columns(df, fg)
    write_options = {"start_offline_materialization": False} if online else None

    try:
        with output.sdk_quiet():
            job, _ = fg.insert(df, write_options=write_options)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not insert into feature group '{name}': {exc}"
        ) from exc

    output.success("✓ Inserted %d rows into %s", len(df), getattr(fg, "name", name))
    if job is not None and not output.JSON_MODE:
        output.info("Materialization job: %s", getattr(job, "name", "?"))
    if output.JSON_MODE:
        output.print_json({"rows": len(df), "feature_group": getattr(fg, "name", name)})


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
    fs = session.get_feature_store(ctx)
    try:
        base = versions.feature_group(fs, base_fg, None)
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
            other = versions.feature_group(fs, spec.fg_name, spec.version)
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
            fg.insert(query.read())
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
@click.pass_context
def fg_delete(
    ctx: click.Context,
    name: str,
    version: int | None,
    yes: bool,
    force: bool,
    delete_feature_views: bool,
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
        else:
            wipes = "This wipes all offline and online data."
        target = f"feature group '{name}' v{getattr(fg, 'version', '?')}"
        if _connector_store(fg):
            # The backend deletes every object under the location, whoever wrote it.
            target += f" and every object under {fg.location}"
        output.confirm(f"Delete {target}? {wipes}{extra}", f"Deleting {target}")
    try:
        fg.delete(force=force, delete_feature_views=delete_feature_views)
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
            seq = list(value)
        except TypeError:
            seq = None
        if seq is not None:
            head = ", ".join(str(x)[:12] for x in seq[:3])
            tail = ", …" if len(seq) > 3 else ""
            return f"[len={len(seq)}] {head}{tail}"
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


def _parse_time_columns(df: Any, fg: Any) -> None:
    """Turn the string columns of a file into the timestamps and dates the group declares.

    A CSV or JSON file holds a timestamp as text, and the insert refuses text for a
    timestamp column after the group exists. Only ISO 8601 text is parsed, a time without an
    offset as UTC; any other value stops here.

    Args:
        df: The rows to insert; changed in place.
        fg: The feature group they go into.

    Raises:
        click.ClickException: If a value of a timestamp or date column does not parse.
    """
    import pandas as pd  # noqa: PLC0415 - pandas import cost is high

    columns = {str(c).lower().replace(" ", "_"): c for c in df.columns}
    for feature in getattr(fg, "features", None) or []:
        kind = str(getattr(feature, "type", "")).lower()
        column = columns.get(str(feature.name).lower())
        if kind not in ("timestamp", "date") or column is None:
            continue
        if not (
            pd.api.types.is_object_dtype(df[column])
            or pd.api.types.is_string_dtype(df[column])
        ):
            continue
        # ISO 8601 only: any other text form is ambiguous (05/11/2026 is May 11 or 5 November),
        # and a guess would store some days in the month without an error.
        parsed = pd.to_datetime(df[column], utc=True, format="ISO8601", errors="coerce")
        bad = parsed.isna() & df[column].notna()
        if bad.any():
            raise click.ClickException(
                f"Column '{column}' is {kind} in the feature group, but {int(bad.sum())} of "
                f"{len(df)} values are not ISO 8601, e.g. {df[column][bad].iloc[0]!r}. "
                "Write them as 2026-11-05 or 2026-11-05T10:00:00Z; a time without an offset "
                "is taken as UTC. Nothing was inserted."
            )
        df[column] = parsed.dt.date if kind == "date" else parsed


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
        spec: ``name:type`` pairs separated by commas, or None.

    Returns:
        A list of ``hsfs.feature.Feature`` instances.
    """
    if not spec:
        return []
    from hsfs.feature import Feature  # noqa: PLC0415

    out = []
    for item in spec.split(","):
        item = item.strip()
        if not item:
            continue
        if ":" not in item:
            raise click.BadParameter(
                f"Feature '{item}' must be 'name:type[:description]'.",
                param_hint="--features",
            )
        # name:type[:description]; the description (optional) is everything
        # after the second colon, so it may contain colons but not a comma,
        # which separates items. CLI-expressible types carry no inner colon.
        col, dtype, *desc = item.split(":", 2)
        description = desc[0].strip() if desc else None
        out.append(Feature(col.strip(), dtype.strip(), description=description or None))
    return out


def _build_embedding(spec: str) -> tuple[Any, Any]:
    """Parse ``--embedding`` into an ``(EmbeddingIndex, Feature)`` pair.

    Args:
        spec: ``col:dim[:metric]`` where metric defaults to ``cosine``.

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
    from hsfs.embedding import EmbeddingIndex  # noqa: PLC0415
    from hsfs.feature import Feature  # noqa: PLC0415

    index = EmbeddingIndex()
    index.add_embedding(col, dim, similarity_function_type=metric)
    feature = Feature(col, "array<float>")
    return index, feature


def _generate_dataframe(fg: Any, n: int) -> Any:
    """Build a synthetic DataFrame matching the feature group schema.

    Values are drawn from simple distributions keyed by the declared SDK type
    so that an ``insert`` smoke-test does not require real data.

    Args:
        fg: Feature group with a populated ``features`` list.
        n: Number of rows to generate.

    Returns:
        A pandas DataFrame.
    """
    import pandas as pd  # noqa: PLC0415

    data: dict[str, list[Any]] = {}
    narrow: dict[str, str] = {}
    for feat in getattr(fg, "features", []) or []:
        name = getattr(feat, "name", None)
        if not name:
            continue
        dtype = str(getattr(feat, "type", "") or "").lower()
        data[name] = [_synth_value(dtype, i) for i in range(n)]
        if dtype in _NARROW_INTS:
            narrow[name] = _NARROW_INTS[dtype]
    # pandas makes every Python int an int64, which the schema check reads as bigint.
    return pd.DataFrame(data).astype(narrow)


_NARROW_INTS = {"int": "int32", "smallint": "int16", "tinyint": "int8"}


def _synth_value(dtype: str, i: int) -> Any:
    if "bigint" in dtype or dtype.startswith("int"):
        return i + 1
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
