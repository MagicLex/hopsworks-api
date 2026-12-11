"""``hops trino`` — run SQL against the project's Trino coordinator.

Trino in Hopsworks is exposed via ``project.get_trino_api()``. That class
handles host resolution (internal service-discovery vs external loadbalancer),
fetches the per-project user's password from the Hopsworks Secrets storage,
and configures TLS, so the CLI just wraps the resulting DBAPI connection.

Defaults: ``--catalog delta`` (the format feature groups are created in) and
``--schema <backing name>_featurestore`` (the project's feature store), so
``hops sql "SELECT * FROM <fg>_<version>"`` reads a feature group. Override
per-command, e.g. ``--catalog iceberg`` for Iceberg feature groups, or
``--catalog hive`` / ``--catalog system`` for the built-in catalogs.
"""

from __future__ import annotations

import contextlib
import math
import re
import time
from typing import TYPE_CHECKING, Any

import click
import requests
from hopsworks.cli import output, session
from hopsworks_common.client.exceptions import TrinoAccountPendingError


if TYPE_CHECKING:
    from collections.abc import Callable, Iterator


# Soft cap on rows pulled back into the terminal. ``--limit 0`` removes it.
_DEFAULT_LIMIT = 10_000

# The DBAPI cursor's fetchmany() page size; only affects internal pacing,
# not what the user sees.
_FETCH_BATCH = 1_000


@click.group("trino")
def trino_group() -> None:
    """Trino: SQL over the feature store and data sources."""


def _api(ctx: click.Context) -> Any:
    return session.get_project(ctx).get_trino_api()


def _featurestore_schema(ctx: click.Context) -> str:
    """The project's feature store, the Trino schema its feature groups live in."""
    return session.get_feature_store(ctx).name


def _connect(ctx: click.Context, catalog: str | None, schema: str | None) -> Any:
    """Open a DBAPI connection with CLI-friendly defaults applied."""
    api = _api(ctx)
    cat = catalog or "delta"
    sch = schema or _featurestore_schema(ctx)
    verify = session.trino_verify(ctx)
    try:
        http = _VerifyingSession()
        http.verify = api._get_ca_chain_path(verify)
        return api.connect(catalog=cat, schema=sch, verify=verify, http_session=http)
    except TrinoAccountPendingError as exc:
        # from None: the root's REST rewrite would replace the message with the 409 behind it.
        raise click.ClickException(str(exc)) from None
    except Exception as exc:  # noqa: BLE001 - SDK raises a mix of types
        raise click.ClickException(f"Could not connect to Trino: {exc}") from exc


class _VerifyingSession(requests.Session):
    """A session on which `--no-verify` wins over REQUESTS_CA_BUNDLE, as a request's `verify` does.

    The Trino client sets `verify` only on its session, and requests lets REQUESTS_CA_BUNDLE replace a session's `verify`, so `--no-verify` would verify again.
    While verifying, the variable's bundle replaces the cluster's CA, as requests has it.
    """

    def merge_environment_settings(self, url, proxies, stream, verify, cert):
        settings = super().merge_environment_settings(
            url, proxies, stream, verify, cert
        )
        if verify is None and self.verify is False:
            settings["verify"] = False
        return settings


def _column_converter(column: Any) -> Callable[[Any], Any] | None:
    """Choose the JSON conversion once using the type the driver reports for this column."""
    kind = getattr(column, "type_code", None)
    if not isinstance(kind, str):
        return _jsonable
    if kind in {"array(real)", "array(double)"}:
        return _float_array
    while kind.startswith("array(") and kind.endswith(")"):
        kind = kind[6:-1]
    if kind in {"boolean", "tinyint", "smallint", "integer", "bigint", "varchar"}:
        return None
    return _jsonable


def _float_array(values: list[float | None] | None) -> list[float | None] | None:
    """Reuse an ordinary vector and convert its nonfinite entries to JSON null when needed."""
    # Null and signed zero are already valid JSON, so only nonzero floats need a finiteness check.
    if values is None or all(map(math.isfinite, filter(None, values))):
        return values
    return _jsonable(values)


def _iter_rows(cursor: Any, limit: int) -> Iterator[tuple[Any, ...]]:
    """Yield rows up to ``limit`` (0 = unlimited)."""
    pulled = 0
    while limit == 0 or pulled < limit:
        size = min(_FETCH_BATCH, limit - pulled) if limit else _FETCH_BATCH
        batch = cursor.fetchmany(size)
        if not batch:
            return
        yield from batch
        pulled += len(batch)


def _render_rows(
    description: list, rows: Iterator[tuple[Any, ...]], limit: int
) -> None:
    """Print rows as a table, or a list-of-dicts when in JSON mode."""
    headers = [str(column[0]) for column in description]
    if output.JSON_MODE:
        if len(set(headers)) != len(headers):
            raise click.ClickException(
                "Duplicate result column names. Give each column a unique SQL alias for JSON output."
            )
        columns = [
            (name, _column_converter(col))
            for name, col in zip(headers, description, strict=True)
        ]
        output.print_json(
            [
                {
                    name: convert(value) if convert else value
                    for (name, convert), value in zip(columns, row, strict=False)
                }
                for row in rows
            ]
        )
        return
    text_rows = [[_stringify(v) for v in r] for r in rows]
    output.print_table([h.upper() for h in headers], text_rows)
    if limit and len(text_rows) >= limit:
        output.warn(f"Output truncated to {limit} rows. Pass --limit 0 for unlimited.")


def _jsonable(value: Any) -> Any:
    """Coerce DBAPI-returned scalars to JSON-friendly types.

    The trino driver returns Python scalars for most types, but Decimal
    serialises through the existing ``default=str`` of ``output.print_json``.
    Bytes don't, so we hex-encode them.
    """
    if isinstance(value, (bytes, bytearray)):
        return value.hex()
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if isinstance(key, bool):
                key = str(key).lower()
            elif isinstance(key, (bytes, bytearray)):
                key = key.hex()
            result[str(key)] = _jsonable(item)
        return result
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def _stringify(value: Any) -> str:
    if value is None:
        return ""
    return str(value)


_MISSING_TABLE = re.compile(r"Table '(?:[^.']+\.)*([^.']+)' does not exist")
_DIGIT_IDENTIFIER = "identifiers must not start with a digit"


def _table_hint(ctx: click.Context, exc: Exception, schema: str | None) -> str:
    """Name the table a failed query most likely meant."""
    name = getattr(exc, "error_name", None)
    if name == "SYNTAX_ERROR" and _DIGIT_IDENTIFIER in str(exc):
        return (
            ". A catalog or feature store name that starts with a digit goes in double quotes: "
            '"<catalog>".<schema>.<table>, "<store>".<name>_<version>.'
        )
    if name != "TABLE_NOT_FOUND":
        return ""
    match = _MISSING_TABLE.search(str(exc))
    if not match:
        return ""
    table = match.group(1)
    versioned = re.fullmatch(r"(.+)_(\d+)", table)
    if not versioned:
        return f". A feature group is the table <name>_<version>, such as {table}_1."
    name, version = versioned.group(1), int(versioned.group(2))
    external = _external_hint(ctx, name, version, schema)
    if external or schema is not None:
        return external
    store = _shared_store_of(ctx, name, version)
    if store is None:
        return ""
    return (
        f". {table} is in the shared feature store {store}: write "
        f'"{store}".{table}, or pass --schema {store}.'
    )


def _external_hint(
    ctx: click.Context, name: str, version: int, schema: str | None
) -> str:
    """Say that the missing table is a group of the queried store that Trino has no table for."""
    from hopsworks.cli.commands import fg as fg_commands  # noqa: PLC0415

    try:
        store = session.get_feature_store(ctx)
        if schema is not None and schema.lower() != store.name.lower():
            store = next(
                fs
                for fs in session.get_accessible_feature_stores(ctx)
                if fs.name.lower() == schema.lower()
            )
        group = store.get_feature_group(name, version=version)
    except Exception:  # noqa: BLE001 - without the group the Trino error stands as it is
        return ""
    if group is None:
        return ""
    connector_store = fg_commands._connector_store(group)
    if connector_store:
        return (
            f". {name} v{version} keeps its files on the data source {connector_store}: "
            "the project's Trino catalog has no table for it. Read it with "
            f"`hops fg preview {name}` or `fg.read()`."
        )
    if fg_commands._fg_type_label(group) != "external":
        return ""
    return (
        f". {name} v{version} is an external feature group (a mounted data source): "
        f"Trino has no table for it. Read it with `hops fg preview {name}` or `fg.read()`, "
        "or copy it into a table to query it with SQL: "
        f"`{fg_commands._ingest_command(group)}`."
    )


def _shared_store_of(ctx: click.Context, name: str, version: int) -> str | None:
    """The first feature store shared with the project that holds this group."""
    own = _featurestore_schema(ctx)
    for fs in session.get_accessible_feature_stores(ctx):
        if fs.name == own:
            continue
        try:
            if fs.get_feature_group(name, version=version) is not None:
                return fs.name
        except Exception:  # noqa: BLE001, S112 - not in this store, try the next
            continue
    return None


def _execute(
    ctx: click.Context,
    sql: str,
    catalog: str | None,
    schema: str | None,
    limit: int,
) -> None:
    """Run ``sql`` and render the result set."""
    sql = sql.strip().rstrip(";")
    if not sql:
        raise click.ClickException("Empty SQL.")
    conn = _connect(ctx, catalog, schema)
    # Installed when there is a connection: hopsworks needs trino to make one.
    from trino import exceptions as trino_errors  # noqa: PLC0415

    cur = None
    try:
        cur = conn.cursor()
        try:
            cur.execute(sql)
        except Exception as exc:  # noqa: BLE001 - the driver raises a mix of types
            if isinstance(exc, trino_errors.TrinoUserError):
                shown = f"{exc.error_name}: {exc.message}"
            else:
                shown = str(exc)
            raise click.ClickException(
                f"Could not run the query: {shown}{_table_hint(ctx, exc, schema)}"
            ) from exc
        description = cur.description
        if description is None:
            # Statement that returned no rowset (e.g. CREATE/INSERT). Most users
            # don't run these from the CLI, but report the rowcount if the
            # driver provides one.
            affected = getattr(cur, "rowcount", -1)
            if not output.JSON_MODE:
                output.success(f"OK (affected rows: {affected})")
            else:
                output.print_json({"affected_rows": affected})
            return
        try:
            _render_rows(description, _iter_rows(cur, limit), limit)
        except click.ClickException:
            raise
        except trino_errors.TrinoQueryError as exc:
            raise click.ClickException(
                f"Could not read the query's rows: {exc.error_name}: {exc.message}"
            ) from exc
        except Exception as exc:  # noqa: BLE001 - rows stream, so a failure can come late
            raise click.ClickException(
                f"Could not read the query's rows: {exc}"
            ) from exc
    except (trino_errors.Error, trino_errors.HttpError) as exc:
        raise click.ClickException(f"Could not run the query: {exc}") from exc
    finally:
        # Closing the Trino cursor cancels outstanding pages. Closing the connection only closes HTTP.
        if cur is not None:
            with contextlib.suppress(Exception):
                cur.close()
        with contextlib.suppress(Exception):
            conn.close()


# region: query -----------------------------------------------------------


@trino_group.command("query")
@click.argument("sql", required=False)
@click.option(
    "-f",
    "--file",
    "sql_file",
    type=click.Path(exists=True, dir_okay=False, readable=True),
    help="Read SQL from a file.",
)
@click.option(
    "-i",
    "--stdin",
    "from_stdin",
    is_flag=True,
    help="Read SQL from standard input.",
)
@click.option(
    "--catalog",
    "catalog",
    default=None,
    help="Trino catalog (default: delta).",
)
@click.option(
    "--schema",
    "schema",
    default=None,
    help="Trino schema (default: the project's feature store).",
)
@click.option(
    "--limit",
    "limit",
    type=int,
    default=_DEFAULT_LIMIT,
    show_default=True,
    help="Soft cap on rows printed; 0 means unlimited.",
)
@click.pass_context
def trino_query(
    ctx: click.Context,
    sql: str | None,
    sql_file: str | None,
    from_stdin: bool,
    catalog: str | None,
    schema: str | None,
    limit: int,
) -> None:
    """Run an ad-hoc SQL query.

    Provide the SQL as a positional argument, or use `-f` to read from a
    file, or `-i` to read from stdin (useful in shell pipelines).

    The dialect is Trino's: `date_diff('day', a, b)`, `date_trunc('month', ts)`,
    `approx_percentile(x, 0.5)`. A feature group is the table `<name>_<version>` in
    the feature store's schema, the project's own store by default. A group of a
    store shared with the project is `"<store>".<name>_<version>`, or pass
    `--schema <store>`; `hops fg info` names the table.

    \f
    Args:
        ctx: Click context.
        sql: SQL string passed positionally.
        sql_file: Path to a file containing SQL.
        from_stdin: Read SQL from standard input.
        catalog: Trino catalog override.
        schema: Trino schema override.
        limit: Soft cap on rows printed.
    """
    sources = [bool(sql), bool(sql_file), bool(from_stdin)]
    if sum(sources) != 1:
        raise click.UsageError(
            "Provide exactly one of: positional SQL, --file, or --stdin."
        )
    if sql_file:
        with open(sql_file, encoding="utf-8") as fh:
            sql = fh.read()
    elif from_stdin:
        sql = click.get_text_stream("stdin").read()
    assert sql is not None  # narrowed by the count-check above
    _execute(ctx, sql, catalog, schema, limit)


# region: discovery shortcuts ---------------------------------------------


@trino_group.command("catalogs")
@click.pass_context
def trino_catalogs(ctx: click.Context) -> None:
    """List Trino catalogs visible to the current user.

    \f
    Args:
        ctx: Click context.
    """
    _execute(ctx, "SHOW CATALOGS", catalog=None, schema=None, limit=0)


def _quoted(ref: str) -> str:
    """Quote each part of a dotted name, since catalog and store names may start with a digit.

    A name the caller already quoted is used as given.
    """
    if '"' in ref:
        return ref
    return ".".join(f'"{part}"' for part in ref.split("."))


@trino_group.command("schemas")
@click.argument("catalog")
@click.pass_context
def trino_schemas(ctx: click.Context, catalog: str) -> None:
    """List schemas in CATALOG.

    \f
    Args:
        ctx: Click context.
        catalog: Trino catalog name.
    """
    _execute(
        ctx, f"SHOW SCHEMAS FROM {_quoted(catalog)}", catalog=None, schema=None, limit=0
    )


@trino_group.command("tables")
@click.argument("target")
@click.pass_context
def trino_tables(ctx: click.Context, target: str) -> None:
    """List tables in a schema.

    List tables in TARGET (`<catalog>.<schema>` or just `<schema>`).

    When TARGET has no dot the active project's default catalog is assumed.

    \f
    Args:
        ctx: Click context.
        target: `<catalog>.<schema>` or just `<schema>`.
    """
    _execute(
        ctx, f"SHOW TABLES FROM {_quoted(target)}", catalog=None, schema=None, limit=0
    )


@trino_group.command("columns")
@click.argument("table_ref")
@click.pass_context
def trino_describe(ctx: click.Context, table_ref: str) -> None:
    """Describe a table.

    Describe TABLE_REF (`<catalog>.<schema>.<table>` or `<schema>.<table>`).

    Output is one row per column with name, type, extra-info, and comment.

    \f
    Args:
        ctx: Click context.
        table_ref: `<catalog>.<schema>.<table>` or `<schema>.<table>`.
    """
    parts = table_ref.split(".")
    if len(parts) not in (2, 3):
        raise click.UsageError(
            "TABLE_REF must be <catalog>.<schema>.<table> or <schema>.<table>."
        )
    _execute(ctx, f"DESCRIBE {_quoted(table_ref)}", catalog=None, schema=None, limit=0)


# region: connection info -------------------------------------------------


@trino_group.command("info")
@click.pass_context
def trino_info(ctx: click.Context) -> None:
    """Show the host/port/user the CLI would connect with.

    \f
    Args:
        ctx: Click context.
    """
    api = _api(ctx)
    try:
        host = api.get_host()
        port = api.get_port()
        user, _ = api.get_basic_auth()
    except TrinoAccountPendingError as exc:
        # from None: the root's REST rewrite would replace the message with the 409 behind it.
        raise click.ClickException(str(exc)) from None
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not read Trino server info: {exc}") from exc
    payload = {"host": host, "port": port, "user": user}
    if output.JSON_MODE:
        output.print_json(payload)
        return
    output.print_table(
        ["FIELD", "VALUE"],
        [[k.upper(), str(v)] for k, v in payload.items()],
    )


# region: catalogs ----------------------------------------------------------

# A catalog applied without a restart (dynamic Trino) is SYNCED within one backend
# poll (1 min) plus its CREATE CATALOG; the wait covers two polls.
_CATALOG_WAIT_S = 150
_CATALOG_POLL_S = 2


@trino_group.group("catalog")
def trino_catalog_group() -> None:
    """Trino catalogs: query a data source through Trino."""


def _catalog_api(ctx: click.Context) -> Any:
    return session.get_project(ctx).get_trino_catalog_api()


def _print_catalog(catalog: dict[str, Any]) -> None:
    if output.JSON_MODE:
        output.print_json(catalog)
        return
    fields = ("name", "connectorType", "scope", "status", "operation", "failureReason")
    output.print_table(
        ["FIELD", "VALUE"],
        [[f.upper(), str(catalog.get(f) or "-")] for f in fields],
    )


def _wait_synced(api: Any, name: str, timeout_s: int) -> dict[str, Any]:
    """Poll the catalog until Trino has it (SYNCED) or refused it (FAILED), within timeout_s."""
    deadline = time.monotonic() + timeout_s
    while True:
        catalog = api.get_catalog(name)
        if catalog.get("status") in ("SYNCED", "FAILED"):
            return catalog
        if time.monotonic() >= deadline:
            return catalog
        time.sleep(_CATALOG_POLL_S)


@trino_catalog_group.command("create")
@click.argument("data_source")
@click.option(
    "--name",
    default=None,
    help="Catalog name, with the prefix of the suggested one (default: the suggested name).",
)
@click.option(
    "--wait/--no-wait",
    default=True,
    show_default=True,
    help=f"Wait up to {_CATALOG_WAIT_S} s until Trino answers on the catalog.",
)
@click.pass_context
def trino_catalog_create(
    ctx: click.Context, data_source: str, name: str | None, wait: bool
) -> None:
    """Create a Trino catalog from DATA_SOURCE.

    Query it as `"<catalog>".<schema>.<table>`.

    Credentials come from the data source; none are passed here. On a Trino with dynamic
    catalogs the catalog answers within about a minute. On a static one it answers after the
    next Trino restart, whose time this prints.

    \f
    Args:
        ctx: Click context.
        data_source: Data source name in the project's feature store.
        name: Catalog name; the suggested one when unset.
        wait: Wait until the catalog answers.
    """
    api = _catalog_api(ctx)
    fs_id = session.get_feature_store(ctx).id
    template = api.get_catalog_template(data_source, fs_id)
    if not template.get("supported"):
        raise click.ClickException(
            f"Data source {data_source} cannot be a Trino catalog: {template.get('reason') or 'unsupported type'}."
        )
    catalog = api.create_catalog(
        name or template["suggestedName"],
        template["connectorType"],
        template["properties"],
        data_source_name=data_source,
        featurestore_id=fs_id,
        scope=template.get("scope"),
    )
    # Named before any further call, so a failure below still says which catalog exists now.
    output.info("Created Trino catalog %s.", catalog["name"])
    capabilities = api.get_capabilities()
    if not capabilities.get("dynamicCatalogs"):
        _print_catalog(catalog)
        output.info(
            "Trino here loads catalogs at a restart: %s answers after the next one (%s).",
            catalog["name"],
            capabilities.get("nextScheduledRestart")
            or "none scheduled; ask an administrator",
        )
        return
    if wait:
        catalog = _wait_synced(api, catalog["name"], _CATALOG_WAIT_S)
    _print_catalog(catalog)
    if catalog.get("status") == "FAILED":
        raise click.ClickException(
            f"Trino refused catalog {catalog['name']}: {catalog.get('failureReason') or 'no reason given'}."
        )
    if catalog.get("status") == "SYNCED":
        output.success(
            "Catalog %s answers: hops trino schemas %s",
            catalog["name"],
            catalog["name"],
        )
    elif wait:
        raise click.ClickException(
            f"Catalog {catalog['name']} is still {catalog.get('status')} after {_CATALOG_WAIT_S} s."
        )


@trino_catalog_group.command("info")
@click.argument("name")
@click.pass_context
def trino_catalog_info(ctx: click.Context, name: str) -> None:
    """Show catalog NAME: its connector, scope and status.

    \f
    Args:
        ctx: Click context.
        name: Catalog name.
    """
    _print_catalog(_catalog_api(ctx).get_catalog(name))


@trino_catalog_group.command("delete")
@click.argument("name")
@click.option("--yes", is_flag=True, help="Delete without asking.")
@click.pass_context
def trino_catalog_delete(ctx: click.Context, name: str, yes: bool) -> None:
    """Delete catalog NAME. Its data source stays.

    \f
    Args:
        ctx: Click context.
        name: Catalog name.
        yes: Skip the confirmation.
    """
    if not yes:
        output.confirm(f"Delete Trino catalog {name}?")
    _catalog_api(ctx).delete_catalog(name)
    output.success("Deleted Trino catalog %s", name)
