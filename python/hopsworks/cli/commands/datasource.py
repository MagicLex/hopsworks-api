"""``hops datasource`` — storage connector read + write commands.

The SDK does not expose a ``create_storage_connector``; we POST straight to
``/featurestores/{id}/storageconnectors`` via the authenticated REST client.
The connector DTO is deserialized polymorphically (Jackson ``@JsonTypeInfo``
keyed on a ``type`` property), so every create body must carry the subtype
discriminator (e.g. ``"type": "featurestoreJdbcConnectorDTO"``). Omitting it
deserializes into the base DTO and the backend 500s with a class-cast error.
``databases``/``tables``/``preview`` delegate to the SDK's ``DataSource``
methods where available.
"""

from __future__ import annotations

import copy
import ipaddress
import json
import os
import posixpath
import re
import shutil
import sys
import tempfile
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import click
from click.core import ParameterSource
from hopsworks.cli import causes, output, rest_endpoint, session
from hopsworks.cli.commands import fg as fg_cmd
from hopsworks.cli.commands import job as job_cmd
from hopsworks.cli.commands.files import makedirs
from hopsworks.cli.redact import redact
from hopsworks_common import util


if TYPE_CHECKING:
    from collections.abc import Callable


@click.group("datasource")
def datasource_group() -> None:
    """Data sources: connections to external storage."""


def _data_source(ctx: click.Context, name: str) -> Any:
    """The data source of the current feature store called *name*.

    The SDK answers a name it does not know with a data source that has no connector, so that is reported as not found too.
    """
    fs = session.get_feature_store(ctx)
    try:
        ds = fs.get_data_source(name)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not find data source '{name}': {exc}"
        ) from exc
    if ds.storage_connector is None:
        raise click.ClickException(f"Data source '{name}' not found.")
    return ds


def _table(
    ds: Any, name: str, table: str, database: str | None, schema: str | None = None
) -> Any:
    """Resolve a table or object-store path in the data source.

    BigQuery can read a fully qualified table directly, while listing enumerates every dataset in the project.
    Resolve special names through the catalog so a wildcard or partition decorator cannot expand a literal table selection.
    """
    if (
        database
        and schema
        and ds.storage_connector.type == "BIGQUERY"
        and all(re.fullmatch(r"[\w-]+", part) for part in (database, schema, table))
    ):
        from hsfs.core.data_source import DataSource

        return DataSource(
            storage_connector=ds.storage_connector,
            database=database,
            group=schema,
            table=table,
        )
    try:
        tables = ds.get_tables(database=database) or []
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not list tables: {exc}") from exc
    matches = [t for t in tables if _is_table(t, table, schema)]
    if not matches:
        raise click.ClickException(
            f"Table '{table}' not found in connector '{name}'"
            + (f" / database '{database}'" if database else "")
            + (f" / schema '{schema}'" if schema else "")
            + "."
            + _unlisted_hint([(table, None)], tables)
        )
    if len(matches) > 1:
        names = ", ".join(sorted(_table_label(t) for t in matches))
        files = any(getattr(t, "path", None) for t in matches)
        hint = "Name one by its path." if files else "Choose one with --schema."
        raise click.ClickException(
            f"Several tables are named '{table}' in connector '{name}': {names}. {hint}"
        )
    return matches[0]


def _is_table(listed: Any, table: str, schema: str | None) -> bool:
    """Whether a listed table is *table*, by its name or, for a file in an object store, its path."""
    named = table in (listed.table, getattr(listed, "path", None))
    return named and (schema is None or getattr(listed, "group", None) == schema)


def _table_label(listed: Any) -> str:
    """A listed table as the user names it: a file by its path, a table by its database, schema and name."""
    path = getattr(listed, "path", None)
    if path:
        return path
    return ".".join(
        part for part in (listed.database, listed.group, listed.table) if part
    )


@datasource_group.command("list")
@click.pass_context
def connector_list(ctx: click.Context) -> None:
    """List all storage connectors in the active project.

    \f
    Args:
        ctx: Click context.
    """
    fs = session.get_feature_store(ctx)
    items = _list_connectors(fs)
    rows = []
    for c in items:
        rows.append(
            [
                c.get("id", "?"),
                c.get("name", "?"),
                c.get("storageConnectorType", c.get("connectorType", "?")),
                _credentials_label(c),
                _state(c)[0],
                output.first_line(c.get("description"), empty=""),
            ]
        )
    output.print_table(
        ["ID", "NAME", "TYPE", "CREDENTIALS", "STATE", "DESCRIPTION"], rows
    )


def _state(connector: dict[str, Any]) -> tuple[str, str]:
    """The source's state as its owner last told Hopsworks, and Hopsworks' message.

    The trust link of an S3 or Redshift source, the service account impersonation of a
    BigQuery source, the OAuth grant of a CRM or Google source. "-" for a type Hopsworks
    keeps no state for.
    """
    link = connector.get("trustLink") or {}
    for state, message in (
        (link.get("state"), link.get("message")),
        (connector.get("impersonateState"), connector.get("impersonateMessage")),
        (connector.get("oauthState"), None),
    ):
        if state:
            return str(state), message or ""
    return "-", ""


def _get_connector(fs: Any, name: str) -> dict[str, Any]:
    # The connector is read as the backend sends it, so that one of a type this client cannot read can still be deleted, and without credentials, which the delete does not need and a user may not be allowed to assume a role for.
    from hsfs.core import storage_connector_api

    try:
        found = storage_connector_api.StorageConnectorApi()._get_response(
            getattr(fs, "id", None), name, temporary_credentials=False
        )
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not look up data source '{name}': {exc}"
        ) from exc
    if found is None:
        raise click.ClickException(f"Data source '{name}' not found.")
    return found


def _groups_on(fs: Any, connector_id: int) -> list[str]:
    """The feature groups Hopsworks deletes with the source: every one made from it."""
    from hopsworks_common.core import rest

    try:
        payload = rest._send_request(
            "GET",
            rest._project_path(
                "featurestores", getattr(fs, "id", None), "featuregroups"
            ),
        )
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not list the feature groups made from it: {exc}"
        ) from exc
    items = payload if isinstance(payload, list) else (payload or {}).get("items", [])
    return [
        f"{g.get('name')} v{g.get('version')}"
        for g in items
        if ((g.get("dataSource") or {}).get("storageConnector") or {}).get("id")
        == connector_id
    ]


def _credentials_label(connector: dict[str, Any]) -> str:
    if connector.get("credentialsMode", "SHARED") != "PROVIDED":
        return "shared"
    status = (connector.get("userCredentials") or {}).get("status")
    return {
        "VALID": "provided: yours set",
        "INCOMPLETE": "provided: incomplete",
    }.get(status, "provided: missing")


@datasource_group.command("info")
@click.argument("name")
@click.pass_context
def connector_info(ctx: click.Context, name: str) -> None:
    """Show details for a single storage connector.

    \f
    Args:
        ctx: Click context.
        name: Connector name.
    """
    sc = _data_source(ctx, name).storage_connector
    if output.JSON_MODE:
        to_dict = getattr(sc, "to_dict", None)
        payload = to_dict() if callable(to_dict) else _connector_to_dict(sc)
        output.print_json(redact(payload))
        return

    fs = session.get_feature_store(ctx)
    state, message = _state(_get_connector(fs, name))
    rows = [
        ["ID", getattr(sc, "id", "?")],
        ["Name", getattr(sc, "name", "?")],
        ["Type", type(sc).__name__],
        ["Description", output.first_line(getattr(sc, "description", ""))],
        ["State", state],
    ]
    if message:
        rows.append(["Message", output.first_line(message)])
    for label, attr in _INFO_FIELDS.get(getattr(sc, "type", None), ()):
        value = getattr(sc, attr, None)
        rows.append([label, "-" if value is None else value])
    group = _synced_group(sc)
    # A Google Drive source with a key path is read by files ingestion jobs, not syncs.
    if group in _GOOGLE and getattr(sc, "key_path", None) is None:
        syncs = (_google_send("GET", _google_syncs_path(fs, group, name)) or {}).get(
            "items"
        ) or []
        rows += [
            [f"Sync {s.get('id')}", f"{s.get('datasetName')} ({s.get('state')})"]
            for s in syncs
        ]
        rows.append(["Syncs", f"hops datasource {group} sync list {name}"])
    output.print_table(["FIELD", "VALUE"], rows)


# The fields of a files-only data source, which has no tables to browse, so
# ``info`` is where its settings are read; the credentials are never among them.
_INFO_FIELDS: dict[str, tuple[tuple[str, str], ...]] = {
    "SFTP": (
        ("Host", "host"),
        ("Port", "port"),
        ("Username", "username"),
        ("Root path", "path"),
        ("Auth type", "auth_type"),
        ("Credentials set", "credentials_set"),
    ),
    "GOOGLE_DRIVE": (
        ("Key path", "key_path"),
        ("Folder ID", "folder_id"),
        ("Folder name", "folder_name"),
        ("Service account", "service_account_email"),
    ),
    "CONFLUENCE": (
        ("Deployment", "deployment"),
        ("URL", "base_url"),
        ("Username", "username"),
        ("Cloud ID", "cloud_id"),
        ("Credentials set", "credentials_set"),
    ),
}


def _list_connectors(fs: Any) -> list[dict[str, Any]]:
    from hopsworks_common.core import rest

    fs_id = getattr(fs, "id", None)
    if fs_id is None:
        return []
    try:
        payload = rest._send_request(
            "GET", rest._project_path("featurestores", fs_id, "storageconnectors")
        )
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not list connectors: {exc}") from exc
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        return payload.get("items") or []
    return []


def _connector_to_dict(sc: Any) -> dict[str, Any]:
    return {
        "id": getattr(sc, "id", None),
        "name": getattr(sc, "name", None),
        "type": type(sc).__name__,
        "description": getattr(sc, "description", None),
    }


# region Secret options
#
# A secret never has to travel on the command line.
# Every secret option also reads ``HOPSWORKS_DS_<CONNECTOR>_<OPTION>`` from the
# environment, scoped to the connector type so a variable exported for one
# connector cannot ride along on another.
# It also accepts ``-`` to read one line from stdin, and ``account:NAME`` to
# read the user's account variable NAME, so a credential saved there (as the
# Factory's forms do) reaches the data source without passing through a shell.
# When required and stdin is a terminal, it asks for the value without echo.

_SECRET_ENV_PREFIX = "HOPSWORKS_DS_"
_STDIN_SECRET_KEY = "hops.datasource.secret_from_stdin"
_ACCOUNT_SECRET_PREFIX = "account:"


def _dest(flag: str) -> str:
    """The keyword Click passes a ``--some-flag`` or ``--on/--off`` option under."""
    return flag.split("/")[0].lstrip("-").replace("-", "_")


def _env(connector: str, flag: str) -> str:
    return f"{_SECRET_ENV_PREFIX}{connector.upper().replace('-', '_')}_{_dest(flag).upper()}"


def _read_secret(
    ctx: click.Context, param: click.Parameter, value: str | None, required: bool
) -> str | None:
    """Resolve a secret option at parse time.

    ``-`` reads one line from stdin (the whole stream for a PEM private key).
    A required secret that was not given is prompted for without echo when
    stdin is a terminal, and is a missing option otherwise, so a script or an
    agent gets an error instead of a hang.
    """
    flag = param.opts[0]
    if value and value.startswith(_ACCOUNT_SECRET_PREFIX):
        return _account_secret(ctx, param, value[len(_ACCOUNT_SECRET_PREFIX) :])
    if value == "-":
        taken = ctx.meta.get(_STDIN_SECRET_KEY)
        if taken:
            raise click.UsageError(
                f"Only one secret can be read from stdin; {taken} already was.", ctx
            )
        ctx.meta[_STDIN_SECRET_KEY] = flag
        value = (
            sys.stdin.read()
            if param.name == "private_key"
            else sys.stdin.readline().rstrip("\r\n")
        )
        if not value:
            raise click.BadParameter("stdin was empty", ctx=ctx, param=param)
    # An empty value (``--password ""`` or an empty env var) is missing, not a secret.
    if not value and required:
        if not output.no_input():
            value = click.prompt(flag.lstrip("-").replace("-", " "), hide_input=True)
        else:
            raise click.MissingParameter(ctx=ctx, param=param)
    return value


def _account_secret(ctx: click.Context, param: click.Parameter, name: str) -> str:
    """The value of the user's account variable `name`, for a secret option."""
    from hopsworks_common.core import env_var_api

    session.get_project(ctx)
    var = env_var_api.EnvVarsApi().get_env_var(name)
    if var is None or not var.value:
        raise click.BadParameter(
            f"your account has no variable {name}", ctx=ctx, param=param
        )
    return var.value


def _secret_option(
    connector: str, flag: str, help: str, required: bool = False
) -> Callable[[Any], Any]:
    """``click.option`` for a secret-bearing option of ``connector``."""

    def callback(ctx: click.Context, param: click.Parameter, value: str | None):
        return _read_secret(ctx, param, value, required)

    text = f"{help} Pass - to read it from stdin, or account:NAME to read your account variable NAME."
    if required:
        # Click cannot flag a callback-enforced secret as required, so say it here.
        text += "  [required]"
    return click.option(
        flag,
        envvar=_env(connector, flag),
        show_envvar=True,
        callback=callback,
        help=text,
    )


# endregion


# region Write commands


@datasource_group.group("create")
def connector_create() -> None:
    """Create a data source; one command per source type."""


@connector_create.command("jdbc", help="Register a JDBC connector.")
@click.argument("name")
@click.option("--url", required=True, help="JDBC connection URL.")
@click.option("--user", help='Connection user, stored as "user".')
@_secret_option("jdbc", "--password", 'Connection password, stored as "password".')
@click.option("--description", default="", help="Free-form description.")
@click.pass_context
def connector_create_jdbc(
    ctx: click.Context,
    name: str,
    url: str,
    user: str | None,
    password: str | None,
    description: str,
) -> None:
    """Register a JDBC connector.

    \f
    Args:
        ctx: Click context.
        name: Connector name.
        url: JDBC connection URL.
        user: Optional user.
        password: Optional password.
        description: Description.
    """
    args = []
    if user:
        args.append({"name": "user", "value": user})
    if password:
        args.append({"name": "password", "value": password})
    body = {
        "type": "featurestoreJdbcConnectorDTO",
        "name": name,
        "storageConnectorType": "JDBC",
        "connectionString": url,
        "description": description,
        "arguments": args,
    }
    _create_connector(ctx, body)


@connector_create.command("s3", help="Register an S3 connector.")
@click.argument("name")
@click.option("--bucket", required=True, help="S3 bucket name.")
@click.option("--access-key", help="AWS access key ID.")
@_secret_option("s3", "--secret-key", "AWS secret access key.")
@click.option(
    "--region",
    help="AWS region. With --endpoint it defaults to us-east-1, which stores without regions accept.",
)
@click.option(
    "--endpoint",
    help="S3-compatible store as http(s)://host[:port], e.g. MinIO or Dell ECS. "
    "Needs --access-key and --secret-key.",
)
@click.option(
    "--path-style-access",
    is_flag=True,
    help="Name the bucket in the URL path instead of the host; most S3-compatible stores need it.",
)
@click.option("--description", default="", help="Free-form description.")
@click.pass_context
def connector_create_s3(
    ctx: click.Context,
    name: str,
    bucket: str,
    access_key: str | None,
    secret_key: str | None,
    region: str | None,
    endpoint: str | None,
    path_style_access: bool,
    description: str,
) -> None:
    """Register an S3 connector.

    \f
    Args:
        ctx: Click context.
        name: Connector name.
        bucket: S3 bucket.
        access_key: AWS access key.
        secret_key: AWS secret key.
        region: AWS region.
        endpoint: S3-compatible store, or None for AWS.
        path_style_access: Whether to address the bucket in the URL path.
        description: Description.
    """
    body = {
        "type": "featurestoreS3ConnectorDTO",
        "name": name,
        "storageConnectorType": "S3",
        "bucket": bucket,
        "description": description,
    }
    if access_key:
        body["accessKey"] = access_key
    if secret_key:
        body["secretKey"] = secret_key
    if region:
        body["region"] = region
    if endpoint:
        body["endpoint"] = endpoint
    if path_style_access:
        body["pathStyleAccess"] = True
    _create_connector(ctx, body)


_SNOWFLAKE_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")


def _snowflake_setup_sql(
    user: str,
    database: str,
    db_schema: str,
    warehouse: str,
    egress_ip: str,
    public_key: str,
) -> str:
    """The script that makes the Snowflake user and role a generated key pair signs in as."""
    return f"""-- Run in Snowsight as a role that can create roles, users and network policies.
create role if not exists {user};
grant usage on warehouse {warehouse} to role {user};
grant usage on database {database} to role {user};
grant usage on schema {database}.{db_schema} to role {user};
grant select on all tables in schema {database}.{db_schema} to role {user};
grant select on all views in schema {database}.{db_schema} to role {user};
grant select on future tables in schema {database}.{db_schema} to role {user};
grant select on future views in schema {database}.{db_schema} to role {user};
create network policy if not exists {user} allowed_ip_list = ('{egress_ip}');
create user if not exists {user} type = service rsa_public_key = '{public_key}' default_role = {user} default_warehouse = {warehouse} network_policy = {user};
grant role {user} to user {user};
"""


def _generate_snowflake_key() -> tuple[str, str]:
    """A fresh RSA 2048 pair: the PKCS8 PEM private key and the base64 body of the public key."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public_pem = (
        key.public_key()
        .public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        .decode()
    )
    public_body = "".join(
        line for line in public_pem.splitlines() if not line.startswith("-----")
    )
    return private_pem, public_body


@connector_create.command(
    "snowflake",
    help="""Register a Snowflake connector.

Give one way to authenticate: --password, --token (an OAuth token), --private-key
or --private-key-file (a PKCS8 PEM key, with --passphrase when it is encrypted), or
--generate-key. With none, the password is asked for on a terminal. --generate-key makes an RSA 2048 key pair, keeps the private key in
the data source only (it is never written to disk or printed), and prints a Snowsight
script that creates the Snowflake role, network policy and service user (all named
after --user) holding the public key. Run that script as a Snowflake administrator.
It needs --egress-ip, the address Snowflake sees the Hopsworks cluster connect from.""",
)
@click.argument("name")
@click.option("--url", required=True, help="Snowflake account URL.")
@click.option("--user", required=True, help="User name.")
@_secret_option("snowflake", "--password", "Password.")
@_secret_option("snowflake", "--token", "OAuth token.")
@_secret_option(
    "snowflake",
    "--private-key",
    "PEM private key for key-pair authentication. Use --private-key - < key.p8 to keep the key out of the process list.",
)
@click.option(
    "--private-key-file",
    type=click.Path(dir_okay=False),
    help="PEM file with a PKCS8 private key for key-pair authentication.",
)
@_secret_option("snowflake", "--passphrase", "Passphrase for an encrypted private key.")
@click.option(
    "--generate-key",
    is_flag=True,
    help="Generate an RSA key pair and print the Snowflake setup script for its public key.",
)
@click.option(
    "--egress-ip",
    help="IPv4 address of the cluster's egress, for the network policy of --generate-key.",
)
@click.option("--database", required=True, help="Database name.")
@click.option("--schema", "db_schema", required=True, help="Schema name.")
@click.option("--warehouse", required=True, help="Warehouse name.")
@click.option("--role", help="Role to assume.")
@click.option("--description", default="", help="Free-form description.")
@click.pass_context
def connector_create_snowflake(
    ctx: click.Context,
    name: str,
    url: str,
    user: str,
    password: str | None,
    token: str | None,
    private_key: str | None,
    private_key_file: str | None,
    passphrase: str | None,
    generate_key: bool,
    egress_ip: str | None,
    database: str,
    db_schema: str,
    warehouse: str,
    role: str | None,
    description: str,
) -> None:
    """Register a Snowflake connector.

    \f
    Args:
        ctx: Click context.
        name: Connector name.
        url: Snowflake account URL.
        user: User.
        password: Password for password authentication.
        token: OAuth token.
        private_key: PEM key for key-pair authentication.
        private_key_file: PEM file with a PKCS8 private key.
        passphrase: Optional passphrase for an encrypted key.
        generate_key: Generate the key pair and print the Snowflake setup script.
        egress_ip: Egress IPv4 address for the network policy of the setup script.
        database: Database.
        db_schema: Schema.
        warehouse: Warehouse.
        role: Optional role.
        description: Description.
    """
    v = {
        "password": password,
        "token": token,
        "private_key": private_key,
        "private_key_file": private_key_file,
        "generate_key": generate_key,
        "passphrase": passphrase,
        "egress_ip": egress_ip,
    }
    modes = (
        "--password",
        "--token",
        "--private-key",
        "--private-key-file",
        "--generate-key",
    )
    given = sum(_given(v, f) for f in modes)
    # With none given, the password is asked for on a terminal.
    problem = (
        _one_of(v, "snowflake", *modes)
        if given > 1 or (given == 0 and output.no_input())
        else None
    )
    if (
        not problem
        and _given(v, "--passphrase")
        and not (_given(v, "--private-key") or _given(v, "--private-key-file"))
    ):
        problem = "--passphrase needs --private-key-file or --private-key."
    if not problem and _given(v, "--egress-ip") and not generate_key:
        problem = "--egress-ip needs --generate-key."
    if not problem and generate_key and role:
        problem = "--generate-key creates the role, named after --user, so it does not take --role."
    if not problem and generate_key:
        problem = _needs(v, "--generate-key", "--egress-ip")
    if not problem and generate_key:
        for flag, value in (
            ("--user", user),
            ("--database", database),
            ("--schema", db_schema),
            ("--warehouse", warehouse),
        ):
            if not _SNOWFLAKE_IDENTIFIER.fullmatch(value):
                problem = f"{flag} must match [A-Za-z_][A-Za-z0-9_$]* to appear in the setup script."
                break
        else:
            try:
                ipaddress.IPv4Address(egress_ip)
            except ValueError:
                problem = "--egress-ip is not an IPv4 address."
    if not problem and private_key_file:
        problem = _pem_problem(private_key_file)
    if problem:
        raise click.UsageError(problem, ctx)
    if given == 0:
        password = click.prompt("password", hide_input=True)

    body = {
        "type": "featurestoreSnowflakeConnectorDTO",
        "name": name,
        "storageConnectorType": "SNOWFLAKE",
        "url": url,
        "user": user,
        "database": database,
        "schema": db_schema,
        "warehouse": warehouse,
        "description": description,
    }
    if password:
        body["password"] = password
    if token:
        body["token"] = token
    if private_key or private_key_file:
        body["privateKey"] = private_key or _file_text(private_key_file)
        if passphrase:
            body["passphrase"] = passphrase
    public_key = ""
    if generate_key:
        body["privateKey"], public_key = _generate_snowflake_key()
        body["role"] = user
    elif role:
        body["role"] = role
    stored = _create_connector(ctx, body)
    if not generate_key:
        return
    sql = _snowflake_setup_sql(
        user, database, db_schema, warehouse, egress_ip or "", public_key
    )
    if output.JSON_MODE:
        output.print_json(
            {"name": name, "id": (stored or {}).get("id"), "setup_sql": sql}
        )
    else:
        click.echo(sql, nl=False)


# region Connector specs
#
# The four commands above are written out by hand; the fourteen below differ only in
# their fields, so they are declared and built rather than copied. Each entry names the
# DTO Jackson expects on ``type``, the ``storageConnectorType`` enum value, the options,
# whose ``json`` is the DTO property (dotted for the payloads that nest), and a check
# for the rules that hold between options, mirroring the backend's create validation
# so a bad combination is refused before anything is sent.


@dataclass(frozen=True)
class _Opt:
    """One CLI option and the connector property it fills.

    ``kind`` is ``str``, ``int``, ``flag`` (sent only when set), ``bool`` (an
    on/off pair, sent only when either is given), ``args`` (repeatable
    ``key=value``, sent as the connector's argument list), ``file`` (a local
    file whose text is sent, so a key never has to be pasted) or ``path`` (a
    local file the spec's ``prepare`` handles, not sent as a field).
    A ``secret`` option also reads ``HOPSWORKS_DS_<CONNECTOR>_<OPTION>`` and
    accepts ``-`` for stdin, so the value never has to be an argument.
    """

    flag: str
    json: str
    help: str
    required: bool = False
    kind: str = "str"
    choices: tuple[str, ...] = ()
    default: str | int | None = None
    secret: bool = False


@dataclass(frozen=True)
class _Spec:
    """A connector type: what to send, what to ask for, and what must go together."""

    dto: str
    connector_type: str
    summary: str
    opts: tuple[_Opt, ...]
    check: Callable[[dict[str, Any]], str | None] | None = None
    epilog: str = ""
    # Completes the body from the options once they are checked, e.g. by
    # uploading a file or deriving a field; returns how to undo what it did
    # outside the body, run when the connector is not created after all.
    prepare: (
        Callable[
            [click.Context, dict[str, Any], dict[str, Any]], Callable[[], None] | None
        ]
        | None
    ) = None


def _given(values: dict[str, Any], flag: str) -> bool:
    value = values.get(_dest(flag))
    return value is not None and value is not False and value != "" and value != ()


def _needs(values: dict[str, Any], context: str, *flags: str) -> str | None:
    missing = [f for f in flags if not _given(values, f)]
    return f"{context} needs {', '.join(missing)}." if missing else None


def _refuses(values: dict[str, Any], context: str, *flags: str) -> str | None:
    extra = [f for f in flags if _given(values, f)]
    return f"{context} does not take {', '.join(extra)}." if extra else None


def _one_of(values: dict[str, Any], context: str, *flags: str) -> str | None:
    if sum(_given(values, f) for f in flags) == 1:
        return None
    return f"{context} takes exactly one of {', '.join(flags)}."


def _check_redshift(v: dict[str, Any]) -> str | None:
    if _given(v, "--iam-role") and _given(v, "--password"):
        return "--iam-role and --password are alternatives; pass one."
    return (
        None
        if v.get("auto_create")
        else _needs(v, "redshift without --auto-create", "--user")
    )


def _check_adls(v: dict[str, Any]) -> str | None:
    if v["generation"] not in (1, 2):
        return "--generation must be 1 or 2."
    return (
        _needs(v, "--generation 2", "--container-name")
        if v["generation"] == 2
        else None
    )


_KAFKA_SSL_FLAGS = (
    "--ssl-truststore-location",
    "--ssl-truststore-password",
    "--ssl-keystore-location",
    "--ssl-keystore-password",
    "--ssl-key-password",
)


def _check_kafka(v: dict[str, Any]) -> str | None:
    protocol = v["security_protocol"]
    if protocol == "SSL":
        return _needs(
            v,
            "--security-protocol SSL",
            "--ssl-truststore-location",
            "--ssl-keystore-location",
            "--ssl-key-password",
        )
    if protocol.endswith("PLAINTEXT"):
        return _refuses(v, f"--security-protocol {protocol}", *_KAFKA_SSL_FLAGS)
    return None


def _check_gcs(v: dict[str, Any]) -> str | None:
    if not _given(v, "--algorithm"):
        return None
    return _needs(v, "--algorithm", "--encryption-key", "--encryption-key-hash")


_SQL_CREDENTIAL_FLAGS = ("--user", "--password", "--wallet-path", "--wallet-password")


def _check_sql(v: dict[str, Any]) -> str | None:
    if v["credentials_mode"] == "PROVIDED":
        if v["database_type"] != "ORACLE":
            return "--credentials-mode PROVIDED is supported for --database-type ORACLE only."
        return _refuses(v, "--credentials-mode PROVIDED", *_SQL_CREDENTIAL_FLAGS)
    problem = _needs(v, "--credentials-mode SHARED", "--user")
    if problem:
        return problem
    if v["database_type"] == "ORACLE":
        return _one_of(v, "--database-type ORACLE", "--host", "--wallet-path")
    context = f"--database-type {v['database_type']}"
    return _needs(v, context, "--host") or _refuses(
        v, context, "--wallet-path", "--wallet-password"
    )


_UC_OAUTH_FLAGS = (
    "--client-id",
    "--client-secret",
    "--oauth-endpoint",
    "--account-id",
    "--account-host",
)


def _check_unity_catalog(v: dict[str, Any]) -> str | None:
    if v["auth_method"] == "PAT":
        return _needs(v, "--auth-method PAT", "--access-token") or _refuses(
            v, "--auth-method PAT", *_UC_OAUTH_FLAGS
        )
    problem = _needs(
        v,
        "--auth-method OAUTH_M2M",
        "--oauth-endpoint",
        "--client-id",
        "--client-secret",
    ) or _refuses(v, "--auth-method OAUTH_M2M", "--access-token")
    if problem:
        return problem
    if v["oauth_endpoint"] == "WORKSPACE":
        return _refuses(
            v, "--oauth-endpoint WORKSPACE", "--account-id", "--account-host"
        )
    return _needs(v, "--oauth-endpoint ACCOUNT", "--account-id", "--account-host")


def _check_glue(v: dict[str, Any]) -> str | None:
    if _given(v, "--iam-role"):
        return _refuses(
            v, "--iam-role", "--access-key", "--secret-key", "--session-token"
        )
    if _given(v, "--access-key") or _given(v, "--secret-key"):
        return _needs(v, "AWS access keys", "--access-key", "--secret-key")
    if _given(v, "--session-token"):
        return _needs(v, "--session-token", "--access-key", "--secret-key")
    return None


# Required, then optional, per auth type; every other auth option is refused,
# so a credential meant for another mode (or another shell) is never stored.
_REST_AUTH_NEEDS = {
    "NONE": (),
    "API_KEY": ("--api-key",),
    "BEARER_TOKEN": ("--bearer-token",),
    "HTTP_BASIC": ("--user", "--password"),
    "OAUTH2_CLIENT": ("--access-token-url", "--client-id", "--client-secret"),
}
_REST_AUTH_OPTIONAL = {
    "OAUTH2_CLIENT": ("--access-token", "--token-timeout-minutes"),
    "API_KEY": ("--api-key-name", "--api-key-location"),
}
_REST_AUTH_FLAGS = frozenset(
    f
    for flags in (*_REST_AUTH_NEEDS.values(), *_REST_AUTH_OPTIONAL.values())
    for f in flags
)


def _check_rest(v: dict[str, Any]) -> str | None:
    auth = v["auth_type"]
    allowed = {*_REST_AUTH_NEEDS[auth], *_REST_AUTH_OPTIONAL.get(auth, ())}
    return _needs(v, f"--auth-type {auth}", *_REST_AUTH_NEEDS[auth]) or _refuses(
        v, f"--auth-type {auth}", *sorted(_REST_AUTH_FLAGS - allowed)
    )


_CRM_NEEDS = {
    "HUBSPOT": ("--api-key",),
    "PIPEDRIVE": ("--api-key",),
    "SALESFORCE": ("--api-key", "--user", "--password"),
    "FRESHDESK": ("--api-key", "--domain"),
    "FACEBOOK_ADS": ("--api-key", "--account-id"),
    "GOOGLE_ANALYTICS": ("--key-path", "--property-id"),
    "GOOGLE_ADS": (
        "--key-path",
        "--dev-token",
        "--customer-id",
        "--impersonated-email",
        "--refresh-token",
    ),
    "SHOPIFY": ("--shop-url",),
}
# Shopify takes a private app password, or an app's client ID and secret (a token is
# minted at each run).
_SHOPIFY_AUTH = ("--private-app-password", "--client-id", "--client-secret")


_CRM_FLAGS = frozenset(
    f for flags in (*_CRM_NEEDS.values(), _SHOPIFY_AUTH) for f in flags
)


def _check_crm(v: dict[str, Any]) -> str | None:
    crm = v["crm_type"]
    allowed = set(_CRM_NEEDS[crm]) | (set(_SHOPIFY_AUTH) if crm == "SHOPIFY" else set())
    problem = _needs(v, f"--crm-type {crm}", *_CRM_NEEDS[crm]) or _refuses(
        v, f"--crm-type {crm}", *sorted(_CRM_FLAGS - allowed)
    )
    if problem or crm != "SHOPIFY":
        return problem
    if _given(v, "--client-id") or _given(v, "--client-secret"):
        return _needs(v, "--client-id", "--client-id", "--client-secret") or _refuses(
            v, "--client-id", "--private-app-password"
        )
    return _needs(v, f"--crm-type {crm}", "--private-app-password")


def _check_mongodb(v: dict[str, Any]) -> str | None:
    return _needs(v, "--password", "--user") if _given(v, "--password") else None


def _check_elasticsearch(v: dict[str, Any]) -> str | None:
    auth = (v.get(_dest("--auth-type")) or "").upper()
    if not auth:
        if _given(v, "--user"):
            auth = "BASIC"
        elif _given(v, "--api-key"):
            auth = "API_KEY"
        else:
            auth = "NONE"
    if auth == "BASIC":
        return _needs(v, "basic authentication", "--user", "--password") or _refuses(
            v, "basic authentication", "--api-key"
        )
    if auth == "API_KEY":
        return _needs(v, "--auth-type API_KEY", "--api-key") or _refuses(
            v, "--auth-type API_KEY", "--user", "--password"
        )
    return _refuses(v, "--auth-type NONE", "--user", "--password", "--api-key")


def _check_hopsworks(v: dict[str, Any]) -> str | None:
    host = v.get(_dest("--host")) or ""
    if "://" in host or "/" in host:
        return "--host takes the bare host name of the remote cluster, without scheme or path; pass the port as --port."
    return None


_GMAIL_AUTH_NEEDS = {
    "OAUTH": ("--client-id", "--client-secret", "--refresh-token"),
    "SERVICE_ACCOUNT": ("--key-path",),
}


def _check_gmail(v: dict[str, Any]) -> str | None:
    auth = v["auth_type"]
    others = [f for a, flags in _GMAIL_AUTH_NEEDS.items() if a != auth for f in flags]
    return _needs(v, f"--auth-type {auth}", *_GMAIL_AUTH_NEEDS[auth]) or _refuses(
        v, f"--auth-type {auth}", *others
    )


_OUTLOOK_TENANT_ALIASES = ("common", "consumers", "organizations")


def _check_outlook(v: dict[str, Any]) -> str | None:
    if v["auth_type"] == "OAUTH":
        return _needs(v, "--auth-type OAUTH", "--refresh-token")
    tenant = (v.get(_dest("--tenant-id")) or "").lower()
    if not tenant or tenant in _OUTLOOK_TENANT_ALIASES:
        return "--auth-type CLIENT_CREDENTIALS needs --tenant-id, the mailbox's tenant id or domain."
    return _needs(v, "--auth-type CLIENT_CREDENTIALS", "--client-secret") or _refuses(
        v, "--auth-type CLIENT_CREDENTIALS", "--refresh-token"
    )


def _check_confluence(v: dict[str, Any]) -> str | None:
    if not (v.get(_dest("--url")) or "").lower().startswith("https://"):
        return "--url takes the https:// URL of the Confluence site or server."
    if v["deployment"] == "CLOUD":
        return _needs(v, "--deployment CLOUD", "--username")
    return _refuses(v, "--deployment DATA_CENTER", "--username")


def _check_bigquery(v: dict[str, Any]) -> str | None:
    if (
        _given(v, "--project-id")
        or _given(v, "--dataset")
        or _given(v, "--query-table")
    ):
        return None
    return _needs(
        v,
        "bigquery without a query project, dataset or table",
        "--materialization-dataset",
    )


def _pem_problem(path: str) -> str | None:
    first = next(
        (line for line in _file_text(path).splitlines() if line.strip()),
        "",
    )
    if not (first.startswith("-----BEGIN ") and first.endswith("PRIVATE KEY-----")):
        return "--private-key-file is not a PEM private key (-----BEGIN ... PRIVATE KEY-----)."
    return None


def _check_sftp(v: dict[str, Any]) -> str | None:
    host = v.get("host") or ""
    # The same rule as the backend: a host is neither a URL nor user@host:port.
    if "/" in host or "@" in host or ":" in host or any(c.isspace() for c in host):
        return "--host takes the bare host name or address, without a scheme, user, port or path."
    port = v.get("port")
    if port is not None and not 1 <= port <= 65535:
        return "--port is between 1 and 65535."
    path = v.get("path") or ""
    if not path.startswith("/") or ".." in path.split("/"):
        return "--path is an absolute path on the server, starting with / and without .. segments."
    problem = _one_of(v, "sftp", "--password", "--private-key-file")
    if problem:
        return problem
    if _given(v, "--passphrase") and not _given(v, "--private-key-file"):
        return "--passphrase needs --private-key-file."
    if _given(v, "--private-key-file"):
        return _pem_problem(v["private_key_file"])
    return None


def _prepare_sftp(ctx: click.Context, v: dict[str, Any], body: dict[str, Any]) -> None:
    body["authType"] = "PRIVATE_KEY" if _given(v, "--private-key-file") else "PASSWORD"


_DRIVE_FOLDER_ID = re.compile(r"^[A-Za-z0-9_-]+$")


def _check_google_drive(v: dict[str, Any]) -> str | None:
    if not _DRIVE_FOLDER_ID.match(v.get("folder_id") or ""):
        return "--folder-id is the folder's Drive ID, letters, digits, - and _ only; it is the last part of the folder's URL."
    problem = _one_of(v, "google-drive", "--key-file", "--key-path")
    if problem:
        return problem
    if _given(v, "--key-file"):
        return _service_account_key_problem(v["key_file"])
    return None


def _service_account_key_problem(local_path: str) -> str | None:
    try:
        key = json.loads(_file_text(local_path))
    except ValueError:
        return f"--key-file {local_path} is not JSON."
    if (
        not isinstance(key, dict)
        or not key.get("client_email")
        or not key.get("private_key")
    ):
        return f"--key-file {local_path} is not a service account key: it has no client_email and private_key."
    return None


def _prepare_google_drive(
    ctx: click.Context, v: dict[str, Any], body: dict[str, Any]
) -> Callable[[], None] | None:
    if not _given(v, "--key-file"):
        return None
    body["keyPath"], created = _upload_key_file(ctx, body["name"], v["key_file"])
    return lambda: _discard_upload(ctx, created)


def _file_text(local_path: str) -> str:
    try:
        with open(local_path, encoding="utf-8") as handle:
            return handle.read()
    except UnicodeDecodeError as exc:
        raise click.ClickException(
            f"{local_path} is not UTF-8 text; a key file is a PEM or JSON text file."
        ) from exc
    except OSError as exc:
        raise click.ClickException(f"Could not read {local_path}: {exc}") from exc


# The upload path is built from the connector name, so the name must not be able
# to walk out of Resources/datasources/.
_UPLOAD_NAME = re.compile(r"^[A-Za-z0-9_-]+$")


def _upload_key_file(
    ctx: click.Context, connector_name: str, local_path: str
) -> tuple[str, list[str]]:
    """Upload a key file to ``Resources/datasources/<connector>/`` of the project.

    A file already there belongs to an existing data source, so it is never replaced.

    Returns:
        The HopsFS path to send and the project-relative paths this call created, the file first, to undo it by.
    """
    if not _UPLOAD_NAME.match(connector_name):
        raise click.ClickException(
            f"A --key-file upload needs a data source name of letters, digits, - and _, not {connector_name!r}; "
            "upload the key yourself and pass --key-path instead."
        )
    project = session.get_project(ctx)
    target_dir = f"Resources/datasources/{connector_name}"
    relative = f"{target_dir}/{os.path.basename(local_path)}"
    dataset_api = project.get_dataset_api()
    created: list[str] = []
    try:
        if dataset_api.exists(relative):
            raise click.ClickException(
                f"{relative} already exists in the project; pass --key-path "
                f"/Projects/{project.backing_name}/{relative} to reuse it, or choose another name."
            )
        for directory in (os.path.dirname(target_dir), target_dir):
            if not dataset_api.exists(directory):
                dataset_api.mkdir(directory)
                if directory == target_dir:
                    created.append(directory)
        dataset_api.upload(local_path, target_dir, overwrite=False)
        created.insert(0, relative)
    except click.ClickException:
        _discard_upload(ctx, created)
        raise
    except Exception as exc:  # noqa: BLE001
        _discard_upload(ctx, created)
        raise click.ClickException(
            f"Could not upload the key file '{relative}': {exc}"
        ) from exc
    output.info("Uploaded key to %s", relative)
    return f"/Projects/{project.backing_name}/{relative}", created


def _discard_upload(ctx: click.Context, created: list[str]) -> None:
    """Remove what an upload created, the file before its directory."""
    dataset_api = session.get_project(ctx).get_dataset_api()
    for relative in created:
        try:
            dataset_api.remove(relative)
        except Exception as exc:  # noqa: BLE001
            output.warn("Could not remove the uploaded %s: %s", relative, exc)


_ARGS = _Opt(
    "--argument",
    "arguments",
    'Extra connector argument as "key=value". Repeat for several.',
    kind="args",
)
_OPTIONS = _Opt(
    "--option",
    "options",
    'Extra client property as "key=value". Repeat for several.',
    kind="args",
)
_KEY_PATH_HELP = (
    "Service-account key file, as a full HopsFS path "
    "(/Projects/<backing name>/Resources/key.json)."
)

_SPECS: dict[str, _Spec] = {
    "hopsfs": _Spec(
        "featurestoreHopsfsConnectorDTO",
        "HOPSFS",
        "Register a HopsFS connector over a project dataset.",
        (
            _Opt(
                "--dataset",
                "datasetName",
                "Dataset name as `hops files list` shows it (Resources, "
                "<backing name>_featurestore.db), not a path. Create checks that it exists.",
                required=True,
            ),
        ),
    ),
    "redshift": _Spec(
        "featurestoreRedshiftConnectorDTO",
        "REDSHIFT",
        "Register an Amazon Redshift connector.",
        (
            _Opt(
                "--cluster-identifier",
                "clusterIdentifier",
                "Redshift cluster identifier.",
                required=True,
            ),
            _Opt(
                "--endpoint",
                "databaseEndpoint",
                "Cluster endpoint, without the port.",
                required=True,
            ),
            _Opt("--database", "databaseName", "Database name.", required=True),
            _Opt("--port", "databasePort", "Database port.", required=True, kind="int"),
            _Opt(
                "--user",
                "databaseUserName",
                "Database user. Required unless --auto-create.",
            ),
            _Opt(
                "--password",
                "databasePassword",
                "Database password. Not with --iam-role.",
                secret=True,
            ),
            _Opt("--iam-role", "iamRole", "IAM role to assume instead of a password."),
            _Opt("--group", "databaseGroup", "Database group."),
            _Opt("--driver", "databaseDriver", "JDBC driver class."),
            _Opt("--table", "tableName", "Default table."),
            _Opt(
                "--auto-create",
                "autoCreate",
                "Let Redshift create the user on connect.",
                kind="flag",
            ),
            _ARGS,
        ),
        check=_check_redshift,
    ),
    "adls": _Spec(
        "featurestoreADLSConnectorDTO",
        "ADLS",
        "Register an Azure Data Lake Storage connector.",
        (
            _Opt(
                "--account-name", "accountName", "Storage account name.", required=True
            ),
            _Opt(
                "--generation",
                "generation",
                "ADLS generation, 1 or 2.",
                required=True,
                kind="int",
            ),
            _Opt(
                "--container-name",
                "containerName",
                "Container name. Required for --generation 2.",
            ),
            _Opt(
                "--directory-id",
                "directoryId",
                "Azure AD directory (tenant) id.",
                required=True,
            ),
            _Opt(
                "--application-id",
                "applicationId",
                "Application (client) id.",
                required=True,
            ),
            _Opt(
                "--service-credential",
                "serviceCredential",
                "Service principal credential.",
                required=True,
                secret=True,
            ),
        ),
        check=_check_adls,
    ),
    "kafka": _Spec(
        "featureStoreKafkaConnectorDTO",
        "KAFKA",
        "Register an external Kafka connector.",
        (
            _Opt(
                "--bootstrap-servers",
                "bootstrapServers",
                "Comma-separated broker list.",
                required=True,
            ),
            _Opt(
                "--security-protocol",
                "securityProtocol",
                "Broker security protocol.",
                required=True,
                choices=("PLAINTEXT", "SSL", "SASL_PLAINTEXT", "SASL_SSL"),
            ),
            _Opt(
                "--ssl-truststore-location",
                "sslTruststoreLocation",
                "Truststore, as a full HopsFS path. Required for SSL.",
            ),
            _Opt(
                "--ssl-truststore-password",
                "sslTruststorePassword",
                "Truststore password.",
                secret=True,
            ),
            _Opt(
                "--ssl-keystore-location",
                "sslKeystoreLocation",
                "Keystore, as a full HopsFS path. Required for SSL.",
            ),
            _Opt(
                "--ssl-keystore-password",
                "sslKeystorePassword",
                "Keystore password.",
                secret=True,
            ),
            _Opt(
                "--ssl-key-password",
                "sslKeyPassword",
                "Key password. Required for SSL.",
                secret=True,
            ),
            _Opt(
                "--ssl-endpoint-identification-algorithm",
                "sslEndpointIdentificationAlgorithm",
                'Endpoint identification algorithm. "" turns hostname verification off.',
                # The backend upper-cases this without a null check, so omitting it
                # answers 500 rather than a validation error.
                default="HTTPS",
                choices=("HTTPS", ""),
            ),
            _Opt(
                "--external",
                "externalKafka",
                "Cluster is outside Hopsworks.",
                kind="flag",
            ),
            _OPTIONS,
        ),
        check=_check_kafka,
    ),
    "gcs": _Spec(
        "featureStoreGcsConnectorDTO",
        "GCS",
        "Register a Google Cloud Storage connector.",
        (
            _Opt("--bucket", "bucket", "GCS bucket.", required=True),
            _Opt("--key-path", "keyPath", _KEY_PATH_HELP, required=True),
            _Opt(
                "--algorithm",
                "algorithm",
                "Customer-supplied encryption algorithm.",
                choices=("AES256",),
            ),
            _Opt(
                "--encryption-key",
                "encryptionKey",
                "Customer-supplied encryption key. Required with --algorithm.",
                secret=True,
            ),
            _Opt(
                "--encryption-key-hash",
                "encryptionKeyHash",
                "Hash of the encryption key. Required with --algorithm.",
            ),
        ),
        check=_check_gcs,
    ),
    "opensearch": _Spec(
        "featurestoreOpensearchConnectorDTO",
        "OPENSEARCH",
        "Register an OpenSearch connector.",
        (
            _Opt("--host", "host", "OpenSearch host.", required=True),
            _Opt("--port", "port", "OpenSearch port.", required=True, kind="int"),
            _Opt("--scheme", "scheme", "http or https.", choices=("http", "https")),
            _Opt("--user", "username", "User name."),
            _Opt("--password", "password", "Password.", secret=True),
            _Opt(
                "--truststore-path",
                "trustStorePath",
                "Truststore, as a full HopsFS path.",
            ),
            _Opt(
                "--truststore-password",
                "trustStorePassword",
                "Truststore password.",
                secret=True,
            ),
            _Opt(
                "--tls-verify/--no-tls-verify",
                "verify",
                "Verify the OpenSearch certificate; the server verifies when unset.",
                kind="bool",
            ),
            _ARGS,
        ),
    ),
    "elasticsearch": _Spec(
        "featurestoreElasticsearchConnectorDTO",
        "ELASTICSEARCH",
        "Register an Elasticsearch connector.",
        (
            _Opt(
                "--host",
                "host",
                "Elasticsearch host, without scheme or port.",
                required=True,
            ),
            _Opt("--port", "port", "HTTP port; 9200 when unset.", kind="int"),
            _Opt(
                "--scheme",
                "scheme",
                "http or https; https when unset.",
                choices=("http", "https"),
            ),
            _Opt(
                "--auth-type",
                "authType",
                "NONE, BASIC or API_KEY; when unset, BASIC with --user, API_KEY with only --api-key, else NONE.",
                choices=("NONE", "BASIC", "API_KEY"),
            ),
            _Opt("--user", "username", "User name for BASIC authentication."),
            _Opt(
                "--password",
                "password",
                "Password for BASIC authentication.",
                secret=True,
            ),
            _Opt(
                "--api-key",
                "apiKey",
                "Encoded API key for API_KEY authentication.",
                secret=True,
            ),
            _Opt(
                "--default-index",
                "defaultIndex",
                "Index, alias, data stream or pattern read when none is given.",
            ),
            _Opt(
                "--truststore-path",
                "trustStorePath",
                "JKS truststore with the cluster's CA, as a full HopsFS path.",
            ),
            _Opt(
                "--truststore-password",
                "trustStorePassword",
                "Truststore password.",
                secret=True,
            ),
            _Opt(
                "--tls-verify/--no-tls-verify",
                "verify",
                "Verify the server certificate and hostname; verified when unset.",
                kind="bool",
            ),
            _ARGS,
        ),
        check=_check_elasticsearch,
    ),
    "sql": _Spec(
        "featurestoreSqlConnectorDTO",
        "SQL",
        "Register a SQL database connector.",
        (
            _Opt(
                "--database-type",
                "databaseType",
                "Database engine.",
                required=True,
                choices=(
                    "MYSQL",
                    "POSTGRESQL",
                    "ORACLE",
                    "CLICKHOUSE",
                    "TERADATA",
                    "SQLSERVER",
                ),
            ),
            _Opt(
                "--credentials-mode",
                "credentialsMode",
                "SHARED stores one set of credentials on the data source for every member; "
                "PROVIDED (ORACLE only) stores none, and each member adds their own with "
                "`hops datasource credentials set`.",
                choices=("SHARED", "PROVIDED"),
                default="SHARED",
            ),
            _Opt(
                "--host",
                "host",
                "Database host. Required, except for ORACLE with --wallet-path or "
                "--credentials-mode PROVIDED.",
            ),
            _Opt(
                "--port",
                "port",
                "Database port; the HTTP interface port (8123) for CLICKHOUSE, 1025 for TERADATA, 1433 for SQLSERVER.",
                required=True,
                kind="int",
            ),
            _Opt(
                "--database",
                "database",
                "Database name; the service name, SID or TNS alias for ORACLE.",
                required=True,
            ),
            _Opt("--user", "user", "Database user. Required with SHARED credentials."),
            _Opt("--password", "password", "Database password.", secret=True),
            _Opt(
                "--wallet-path",
                "walletPath",
                "Oracle wallet, as a full HopsFS path. Replaces --host.",
            ),
            _Opt(
                "--wallet-password",
                "walletPassword",
                "Oracle wallet password.",
                secret=True,
            ),
            _ARGS,
        ),
        check=_check_sql,
    ),
    "sap-hana": _Spec(
        "featureStoreSapHanaConnectorDTO",
        "SAP_HANA",
        "Register an SAP HANA connector.",
        (
            _Opt("--host", "host", "HANA host.", required=True),
            _Opt("--port", "port", "HANA port.", kind="int"),
            _Opt("--database", "database", "Database name."),
            _Opt("--schema", "schema", "Schema name."),
            _Opt("--table", "table", "Default table."),
            _Opt("--user", "user", "User name.", required=True),
            _Opt("--password", "password", "Password.", required=True, secret=True),
            _Opt("--application", "application", "Application name reported to HANA."),
            _ARGS,
        ),
    ),
    "unity-catalog": _Spec(
        "featurestoreUnityCatalogConnectorDTO",
        "UNITY_CATALOG",
        "Register a Databricks Unity Catalog connector.",
        (
            _Opt(
                "--workspace-url",
                "workspaceUrl",
                "Databricks workspace URL.",
                required=True,
            ),
            _Opt(
                "--auth-method",
                "authMethod",
                "Authentication method.",
                default="PAT",
                choices=("PAT", "OAUTH_M2M"),
            ),
            _Opt(
                "--access-token",
                "accessToken",
                "Personal access token, for --auth-method PAT.",
                secret=True,
            ),
            _Opt(
                "--oauth-endpoint",
                "oauthEndpoint",
                "Where the service principal is registered, for --auth-method OAUTH_M2M.",
                choices=("WORKSPACE", "ACCOUNT"),
            ),
            _Opt(
                "--client-id",
                "clientId",
                "Service principal id, for --auth-method OAUTH_M2M.",
            ),
            _Opt(
                "--client-secret",
                "clientSecret",
                "Service principal secret, for --auth-method OAUTH_M2M.",
                secret=True,
            ),
            _Opt(
                "--account-id",
                "accountId",
                "Databricks account id (a UUID), for --oauth-endpoint ACCOUNT.",
            ),
            _Opt(
                "--account-host",
                "accountHost",
                "Databricks account host, for --oauth-endpoint ACCOUNT.",
            ),
            _Opt(
                "--default-catalog",
                "defaultCatalog",
                "Catalog used when a query names none.",
            ),
            _Opt("--aws-region", "awsRegion", "AWS region of the workspace."),
            _ARGS,
        ),
        check=_check_unity_catalog,
    ),
    "glue": _Spec(
        "featurestoreGlueConnectorDTO",
        "GLUE",
        "Register an AWS Glue Data Catalog connector.",
        (
            _Opt("--database", "database", "Glue database.", required=True),
            _Opt("--region", "region", "AWS region.", required=True),
            _Opt(
                "--catalog-id",
                "catalogId",
                "Glue catalog id; defaults to the account's.",
            ),
            _Opt("--iam-role", "iamRole", "IAM role to assume. Not with access keys."),
            _Opt("--access-key", "accessKey", "AWS access key id."),
            _Opt("--secret-key", "secretKey", "AWS secret access key.", secret=True),
            _Opt("--session-token", "sessionToken", "AWS session token.", secret=True),
            _ARGS,
        ),
        check=_check_glue,
    ),
    "google-sheets": _Spec(
        "featurestoreGoogleSheetsConnectorDTO",
        "GOOGLE_SHEETS",
        "Register a Google Sheets connector.",
        (
            _Opt(
                "--spreadsheet-id",
                "spreadsheetId",
                "Spreadsheet id from its URL. Optional; a feature group can set its own.",
            ),
            _Opt("--key-path", "keyPath", _KEY_PATH_HELP, required=True),
        ),
    ),
    "rest": _Spec(
        "featurestoreRESTConnectorDTO",
        "REST",
        "Register a REST API connector.",
        (
            _Opt(
                "--base-url",
                "clientConfig.baseUrl",
                "Base URL every request is built on.",
                required=True,
            ),
            _Opt(
                "--auth-type",
                "authConfig.authType",
                "How requests authenticate.",
                required=True,
                choices=tuple(_REST_AUTH_NEEDS),
            ),
            _Opt(
                "--api-key",
                "authConfig.apiKey",
                "API key, for --auth-type API_KEY.",
                secret=True,
            ),
            _Opt(
                "--api-key-name",
                "authConfig.name",
                "Header or query parameter that carries the API key (x-api-key); default Authorization.",
            ),
            _Opt(
                "--api-key-location",
                "authConfig.location",
                "Where the API key goes: header (default) or query.",
                choices=("header", "query"),
            ),
            _Opt(
                "--bearer-token",
                "authConfig.bearerToken",
                "Token, for --auth-type BEARER_TOKEN.",
                secret=True,
            ),
            _Opt(
                "--user",
                "authConfig.username",
                "User name, for --auth-type HTTP_BASIC.",
            ),
            _Opt(
                "--password",
                "authConfig.password",
                "Password, for --auth-type HTTP_BASIC.",
                secret=True,
            ),
            _Opt(
                "--client-id",
                "authConfig.clientId",
                "Client id, for --auth-type OAUTH2_CLIENT.",
            ),
            _Opt(
                "--client-secret",
                "authConfig.clientSecret",
                "Client secret, for --auth-type OAUTH2_CLIENT.",
                secret=True,
            ),
            _Opt(
                "--access-token",
                "authConfig.accessToken",
                "Access token, for --auth-type OAUTH2_CLIENT.",
                secret=True,
            ),
            _Opt(
                "--access-token-url",
                "authConfig.accessTokenUrl",
                "Token endpoint, for --auth-type OAUTH2_CLIENT.",
            ),
            _Opt(
                "--token-timeout-minutes",
                "authConfig.defaultTokenTimeoutMinutes",
                "Minutes before a fetched token is refreshed.",
                kind="int",
            ),
        ),
        check=_check_rest,
        epilog="Example: hops datasource create rest umami --base-url https://api.umami.is/v1 --auth-type API_KEY --api-key-name x-umami-api-key --api-key - < key.txt",
    ),
    "crm": _Spec(
        "featurestoreCRMConnectorDTO",
        "CRM",
        "Register a CRM or analytics connector.",
        (
            _Opt(
                "--crm-type",
                "crmType",
                "Which service to connect to; it decides which other options apply.",
                required=True,
                choices=tuple(_CRM_NEEDS),
            ),
            _Opt(
                "--api-key",
                "apiKey",
                "API key or token. Required except for GOOGLE_ADS, GOOGLE_ANALYTICS and SHOPIFY.",
                secret=True,
            ),
            _Opt("--user", "username", "User name, for SALESFORCE."),
            _Opt("--password", "password", "Password, for SALESFORCE.", secret=True),
            _Opt("--account-id", "accountId", "Ad account id, for FACEBOOK_ADS."),
            _Opt("--domain", "domain", "Account domain, for FRESHDESK."),
            _Opt(
                "--key-path",
                "keyPath",
                "Service-account key file as a full HopsFS path, for GOOGLE_ADS and GOOGLE_ANALYTICS.",
            ),
            _Opt("--property-id", "propertyId", "Property id, for GOOGLE_ANALYTICS."),
            _Opt(
                "--dev-token",
                "devToken",
                "Developer token, for GOOGLE_ADS.",
                secret=True,
            ),
            _Opt("--customer-id", "customerId", "Customer id, for GOOGLE_ADS."),
            _Opt(
                "--impersonated-email",
                "impersonatedEmail",
                "Impersonated user, for GOOGLE_ADS.",
            ),
            _Opt(
                "--refresh-token",
                "refreshToken",
                "Refresh token, for GOOGLE_ADS.",
                secret=True,
            ),
            _Opt("--shop-url", "shopUrl", "Shop URL, for SHOPIFY."),
            _Opt(
                "--private-app-password",
                "privateAppPassword",
                "Private app password, for SHOPIFY. Or pass --client-id and --client-secret.",
                secret=True,
            ),
            _Opt(
                "--client-id",
                "clientId",
                "App client ID, for SHOPIFY: each run mints a token valid 24 h from issuance. "
                "The shop URL must then be https://<shop>.myshopify.com.",
            ),
            _Opt(
                "--client-secret",
                "clientSecret",
                "App client secret, for SHOPIFY with --client-id.",
                secret=True,
            ),
        ),
        check=_check_crm,
    ),
    "mongodb": _Spec(
        "featurestoreMongoConnectorDTO",
        "MONGODB",
        "Register a MongoDB connector.",
        (
            _Opt(
                "--connection-string",
                "connectionString",
                "mongodb:// or mongodb+srv:// URI without credentials; "
                "pass those as --user and --password.",
                required=True,
            ),
            _Opt("--database", "database", "Database name.", required=True),
            _Opt("--collection", "collection", "Default collection."),
            _Opt("--user", "user", "Database user."),
            _Opt(
                "--password",
                "password",
                "Database password, kept in the Hopsworks secret store.",
                secret=True,
            ),
            _Opt(
                "--auth-source", "authSource", "authSource URI parameter, e.g. admin."
            ),
            _Opt(
                "--auth-mechanism",
                "authMechanism",
                "authMechanism URI parameter, e.g. SCRAM-SHA-256.",
            ),
            _OPTIONS,
        ),
        check=_check_mongodb,
    ),
    "hopsworks": _Spec(
        "featurestoreHopsworksConnectorDTO",
        "HOPSWORKS",
        "Register a connector to a project on another Hopsworks cluster.",
        (
            _Opt(
                "--host",
                "host",
                "Host name or IP address of the remote cluster, without scheme or port.",
                required=True,
            ),
            _Opt("--port", "port", "HTTPS port; 443 when unset.", kind="int"),
            _Opt(
                "--project",
                "project",
                "Project on the remote cluster that the API key belongs to.",
                required=True,
            ),
            _Opt(
                "--api-key",
                "apiKey",
                "API key on the remote cluster with the PROJECT and FEATURESTORE scopes.",
                required=True,
                secret=True,
            ),
            _Opt(
                "--tls-verify/--no-tls-verify",
                "verify",
                "Verify the remote cluster's certificate and host name; verified when unset.",
                kind="bool",
            ),
        ),
        check=_check_hopsworks,
    ),
    "gmail": _Spec(
        "featurestoreGmailConnectorDTO",
        "GMAIL",
        "Register a Gmail mailbox. Copy it into a feature group with `hops datasource sync`.",
        (
            _Opt(
                "--mailbox", "mailbox", "Email address of the mailbox.", required=True
            ),
            _Opt(
                "--auth-type",
                "authType",
                "OAUTH for a refresh token granted by the mailbox owner, SERVICE_ACCOUNT for "
                "a Workspace service account with domain-wide delegation.",
                required=True,
                choices=tuple(_GMAIL_AUTH_NEEDS),
            ),
            _Opt("--client-id", "clientId", "OAuth client id, for --auth-type OAUTH."),
            _Opt(
                "--client-secret",
                "clientSecret",
                "OAuth client secret, for --auth-type OAUTH.",
                secret=True,
            ),
            _Opt(
                "--refresh-token",
                "refreshToken",
                "OAuth refresh token with the gmail.readonly scope, for --auth-type OAUTH.",
                secret=True,
            ),
            _Opt(
                "--key-path",
                "keyPath",
                "HopsFS path of the service account's JSON key, for --auth-type SERVICE_ACCOUNT. "
                "Hopsworks stores its contents, so the file can be deleted afterwards.",
            ),
        ),
        check=_check_gmail,
    ),
    "outlook": _Spec(
        "featurestoreOutlookConnectorDTO",
        "OUTLOOK",
        "Register an Outlook mailbox, read through Microsoft Graph. Copy it into a feature group with `hops datasource sync`.",
        (
            _Opt(
                "--mailbox", "mailbox", "Email address of the mailbox.", required=True
            ),
            _Opt(
                "--auth-type",
                "authType",
                "OAUTH for a refresh token granted by the mailbox owner, CLIENT_CREDENTIALS for "
                "an app with the Mail.Read application permission in the mailbox's tenant.",
                required=True,
                choices=("OAUTH", "CLIENT_CREDENTIALS"),
            ),
            _Opt(
                "--tenant-id",
                "tenantId",
                "Microsoft Entra tenant id or domain; defaults to common for --auth-type OAUTH.",
            ),
            _Opt(
                "--client-id",
                "clientId",
                "Application (client) id of the app registration.",
                required=True,
            ),
            _Opt(
                "--client-secret",
                "clientSecret",
                "Client secret; required for --auth-type CLIENT_CREDENTIALS, omitted for a public client.",
                secret=True,
            ),
            _Opt(
                "--refresh-token",
                "refreshToken",
                "Refresh token granted with Mail.Read offline_access, for --auth-type OAUTH.",
                secret=True,
            ),
        ),
        check=_check_outlook,
    ),
    "confluence": _Spec(
        "featurestoreConfluenceConnectorDTO",
        "CONFLUENCE",
        "Register a Confluence Cloud site or Data Center server. Mirror its spaces into a feature group with `hops datasource sync`.",
        (
            _Opt(
                "--deployment",
                "deployment",
                "CLOUD for a Confluence Cloud site, DATA_CENTER for a Confluence Data Center 7.9+ server.",
                required=True,
                choices=("CLOUD", "DATA_CENTER"),
            ),
            _Opt(
                "--url",
                "baseUrl",
                "Site URL, e.g. https://example.atlassian.net, or the Data Center server URL with its context path.",
                required=True,
            ),
            _Opt(
                "--username",
                "username",
                "Email address of the Cloud account the API token belongs to; Cloud only.",
            ),
            _Opt(
                "--token",
                "token",
                "API token (Cloud) or personal access token (Data Center).",
                required=True,
                secret=True,
            ),
        ),
        check=_check_confluence,
    ),
    "bigquery": _Spec(
        "featurestoreBigqueryConnectorDTO",
        "BIGQUERY",
        "Register a Google BigQuery connector.",
        (
            _Opt(
                "--parent-project",
                "parentProject",
                "GCP project billed for the query.",
                required=True,
            ),
            _Opt("--key-path", "keyPath", _KEY_PATH_HELP, required=True),
            _Opt("--project-id", "queryProject", "GCP project of the table to read."),
            _Opt("--dataset", "dataset", "Dataset that contains the table."),
            _Opt("--query-table", "queryTable", "Default table to read."),
            _Opt(
                "--materialization-dataset",
                "materializationDataset",
                "Dataset that materialized query results are written to. "
                "Required when no project, dataset or table is given.",
            ),
            _ARGS,
        ),
        check=_check_bigquery,
    ),
    "sharepoint": _Spec(
        "featurestoreSharePointConnectorDTO",
        "SHAREPOINT",
        "Register a SharePoint Online site, to copy or sync its library folders into datasets.",
        (
            _Opt(
                "--tenant-id",
                "tenantId",
                "Directory (tenant) id of the Microsoft Entra ID tenant.",
                required=True,
            ),
            _Opt(
                "--client-id",
                "clientId",
                "Application (client) id of the Entra ID app registration.",
                required=True,
            ),
            _Opt(
                "--client-secret",
                "clientSecret",
                "Client secret of the app registration.",
                required=True,
                secret=True,
            ),
            _Opt(
                "--site-url",
                "siteUrl",
                "Site URL, e.g. https://contoso.sharepoint.com/sites/Finance.",
                required=True,
            ),
            _Opt(
                "--site-id",
                "siteId",
                "Graph site id, for an app granted Sites.Selected that cannot look the site up by URL.",
            ),
            _Opt(
                "--cloud",
                "cloud",
                "Microsoft cloud of the tenant; GLOBAL when unset.",
                choices=("GLOBAL", "US_GOV", "CHINA"),
            ),
        ),
        epilog="Copy or sync folders with `hops datasource sharepoint`.",
    ),
    "sftp": _Spec(
        "featurestoreSftpConnectorDTO",
        "SFTP",
        "Register an SFTP server, to copy its files into datasets with `hops datasource ingest-files`.",
        (
            _Opt(
                "--host",
                "host",
                "Host name or address of the server, without a scheme or a path.",
                required=True,
            ),
            _Opt("--port", "port", "TCP port of the server.", kind="int", default=22),
            _Opt("--username", "username", "User to log in as.", required=True),
            _Opt(
                "--path",
                "path",
                "Absolute root path on the server; ingest-files prefixes are relative to it.",
                default="/",
            ),
            _Opt(
                "--password",
                "password",
                "Password of the user. Alternative to --private-key-file.",
                secret=True,
            ),
            _Opt(
                "--private-key-file",
                "privateKey",
                "Local PEM private key of the user, read and stored in Hopsworks. Alternative to --password.",
                kind="file",
            ),
            _Opt(
                "--passphrase",
                "passphrase",
                "Passphrase of an encrypted private key.",
                secret=True,
            ),
        ),
        check=_check_sftp,
        prepare=_prepare_sftp,
        epilog="Copy files with `hops datasource ingest-files`; the data source holds no tables.",
    ),
    "google-drive": _Spec(
        "featurestoreGoogleDriveConnectorDTO",
        "GOOGLE_DRIVE",
        "Register a Google Drive folder, to copy its files into datasets with `hops datasource ingest-files`.",
        (
            _Opt(
                "--key-file",
                "keyPath",
                "Local JSON key of the service account; uploaded to "
                "Resources/datasources/<name>/ in the project. Alternative to --key-path.",
                kind="path",
            ),
            _Opt(
                "--key-path",
                "keyPath",
                "Service-account key already in the project, as a full HopsFS path. "
                "Alternative to --key-file.",
            ),
            _Opt(
                "--folder-id",
                "folderId",
                "ID of the Drive folder shared with the service account, the last part of its URL.",
                required=True,
            ),
            _Opt("--folder-name", "folderName", "Display name of the folder."),
        ),
        check=_check_google_drive,
        prepare=_prepare_google_drive,
        epilog="Copy files with `hops datasource ingest-files`; the data source holds no tables.",
    ),
}


def _set_path(body: dict[str, Any], path: str, value: Any) -> None:
    """Assign ``value`` at a dotted ``path``, creating the objects it walks through."""
    keys = path.split(".")
    for key in keys[:-1]:
        body = body.setdefault(key, {})
    body[keys[-1]] = value


# Connector arguments are stored in a plain-text column and returned by the API,
# so a credential must not travel in one (Kafka's sasl.jaas.config is the usual
# offender); the connector's own secret options go to the secret store instead.
_CREDENTIAL_KEY = re.compile(
    r"(?i)(password|passwd|secret|token|credential|jaas|api[._-]?key|private[._-]?key)"
)


def _parse_arguments(flag: str, values: tuple[str, ...]) -> list[dict[str, str]]:
    """Turn repeated ``key=value`` options into the list of name/value pairs connectors take."""
    parsed = []
    for item in values:
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise click.BadParameter(
                f'expected "key=value", got {item!r}', param_hint=flag
            )
        if _CREDENTIAL_KEY.search(key):
            raise click.BadParameter(
                f"{key!r} looks like a credential, and connector arguments are stored "
                f"and returned in plain text; use the connector's own secret options.",
                param_hint=flag,
            )
        parsed.append({"name": key, "value": value})
    return parsed


def _option(opt: _Opt, connector: str) -> Callable[[Any], Any]:
    """The ``click.option`` decorator for one spec option of ``connector``."""
    if opt.secret:
        return _secret_option(connector, opt.flag, opt.help, opt.required)
    kwargs: dict[str, Any] = {"help": opt.help}
    if opt.kind == "flag":
        return click.option(opt.flag, is_flag=True, **kwargs)
    if opt.kind == "bool":
        return click.option(opt.flag, default=None, **kwargs)
    if opt.kind == "args":
        return click.option(opt.flag, multiple=True, **kwargs)
    if opt.kind in ("file", "path"):
        return click.option(
            opt.flag, type=click.Path(exists=True, dir_okay=False), **kwargs
        )
    if opt.choices:
        kwargs["type"] = click.Choice(opt.choices, case_sensitive=False)
    elif opt.kind == "int":
        kwargs["type"] = int
    # Click 8.3 and later read an explicit ``default=None`` as "None is a valid
    # value" and stop enforcing ``required``, so the default is only passed when
    # there is one.
    if opt.default is not None:
        kwargs.update(default=opt.default, show_default=True)
    return click.option(opt.flag, required=opt.required, **kwargs)


# The types the backend can test a connection of; it refuses the others as not yet supported.
_TESTABLE_TYPES = {
    "CONFLUENCE",
    "ELASTICSEARCH",
    "GMAIL",
    "GOOGLE_DRIVE",
    "HOPSWORKS",
    "OUTLOOK",
    "SFTP",
    "SHAREPOINT",
    "SQL",
    "UNITY_CATALOG",
}


def _build_create_command(name: str, spec: _Spec) -> click.Command:
    """Build the ``create <name>`` command for one connector type."""

    def run(
        ctx: click.Context,
        connector_name: str,
        description: str,
        test: bool = False,
        **values: Any,
    ) -> None:
        problem = spec.check(values) if spec.check else None
        if problem:
            # A refused credential that arrived from the environment is invisible
            # on the command line, so say where it came from.
            from_env = [
                f"{opt.flag} came from ${_env(name, opt.flag)}"
                for opt in spec.opts
                if opt.secret
                and opt.flag in problem
                and ctx.get_parameter_source(_dest(opt.flag))
                is ParameterSource.ENVIRONMENT
            ]
            if from_env:
                problem += " (" + "; ".join(from_env) + ")"
            raise click.UsageError(problem, ctx)
        body: dict[str, Any] = {
            "type": spec.dto,
            "name": connector_name,
            "storageConnectorType": spec.connector_type,
            "description": description,
        }
        for opt in spec.opts:
            value = values.get(_dest(opt.flag))
            if value is None or value == () or (opt.kind == "flag" and not value):
                continue
            if opt.kind == "path":
                continue
            if opt.kind == "args":
                value = _parse_arguments(opt.flag, value)
            elif opt.kind == "file":
                value = _file_text(value)
            _set_path(body, opt.json, value)
        undo = spec.prepare(ctx, values, body) if spec.prepare else None
        try:
            if test:
                _test_connector(ctx, body)
            else:
                _create_connector(ctx, body)
        except BaseException:
            if undo:
                undo()
            raise
        if test and undo:
            undo()

    # Click renders a command's docstring as its help, so the docstring is the
    # summary alone; the options carry their own help and the parameters are
    # generated, which leaves nothing for an Args section to say.
    run.__doc__ = spec.summary
    cmd = click.pass_context(run)
    cmd = click.option("--description", default="", help="Free-form description.")(cmd)
    if spec.connector_type in _TESTABLE_TYPES:
        cmd = click.option(
            "--test",
            is_flag=True,
            help="Only test the connection; create nothing. Exits 1 when it fails.",
        )(cmd)
    for opt in reversed(spec.opts):
        cmd = _option(opt, name)(cmd)
    cmd = click.argument("connector_name", metavar="NAME")(cmd)
    return click.command(name, short_help=spec.summary, epilog=spec.epilog or None)(cmd)


for _name, _spec in _SPECS.items():
    connector_create.add_command(_build_create_command(_name, _spec))

# endregion


# region Member credentials
#
# A data source created with ``--credentials-mode PROVIDED`` stores no credentials.
# Each member stores their own in their account and binds them to the data source,
# so every command here acts on the caller's binding only.


@datasource_group.group("credentials")
def connector_credentials() -> None:
    """Your own credentials for a data source."""


_CREDENTIAL_PAIRS = (
    ("--user", "--user-env-var"),
    ("--password", "--password-secret"),
    ("--wallet-password", "--wallet-password-secret"),
)


def _credential_options(command: Callable[..., Any]) -> Callable[..., Any]:
    """The options ``set`` and ``validate`` share: each credential by value or by account entry name."""
    options = (
        click.option(
            "--user", help="Database username; saved as an env var in your account."
        ),
        click.option(
            "--user-env-var",
            help="Name of an env var in your account holding the username, or to save it under. "
            "Default: the one already bound when --user is not given, else "
            "DS_<NAME>_<feature store id>_USER.",
        ),
        _secret_option(
            "credentials",
            "--password",
            "Database password; saved as a secret in your account.",
        ),
        click.option(
            "--password-secret",
            help="Name of a secret in your account holding the password, or to save it under. "
            "Default: the one already bound when --password is not given, else "
            "ds_<name>_<feature store id>_password.",
        ),
        click.option(
            "--wallet",
            type=click.Path(exists=True, dir_okay=False),
            help="Local Oracle wallet zip; uploaded as a new .datasources/<name>/wallet-<id>.zip "
            "in your home directory in the project, so the wallet you already use stays "
            "untouched until the new one is saved. Without it, the wallet already bound is "
            "kept.",
        ),
        _secret_option(
            "credentials",
            "--wallet-password",
            "Wallet password; saved as a secret in your account.",
        ),
        click.option(
            "--wallet-password-secret",
            help="Name of a secret in your account holding the wallet password, or to save it "
            "under. Default: the one already bound when --wallet-password is not given, else "
            "ds_<name>_<feature store id>_wallet_password.",
        ),
    )
    for option in reversed(options):
        command = option(command)
    return command


def _credential_arguments(
    ctx: click.Context, sc: Any, values: dict[str, Any]
) -> dict[str, Any]:
    """Turn the options into ``set_credentials`` keyword arguments, prompting for a missing password.

    An option not given keeps what is already bound, which ``set_credentials`` fills in.
    """
    for value_flag, name_flag in _CREDENTIAL_PAIRS:
        if _given(values, value_flag) and _given(values, name_flag):
            raise click.UsageError(
                f"{value_flag} and {name_flag} are alternatives; pass one.", ctx
            )
    bound = getattr(sc, "user_credentials", None) or {}
    if not _given(values, "--password") and not _given(values, "--password-secret"):
        if not output.no_input():
            values["password"] = click.prompt("password", hide_input=True)
        elif not bound.get("password_secret_name"):
            raise click.UsageError(
                "Pass --password (- reads it from stdin), --password-secret, or export "
                f"${_env('credentials', '--password')}.",
                ctx,
            )
    if (
        not _given(values, "--wallet")
        and not bound.get("wallet_path")
        and (
            _given(values, "--wallet-password")
            or _given(values, "--wallet-password-secret")
        )
    ):
        raise click.UsageError(
            "A wallet password needs --wallet, or a wallet already bound.", ctx
        )
    return {
        key: values.get(key) or None
        for key in (
            "user",
            "password",
            "wallet_password",
            "user_env_var",
            "password_secret",
            "wallet_password_secret",
        )
    }


def _provided_connector(ctx: click.Context, name: str) -> Any:
    sc = _data_source(ctx, name).storage_connector
    mode = getattr(sc, "credentials_mode", None)
    if mode == "SHARED":
        raise click.ClickException(
            f"Data source '{name}' has shared credentials; its owner sets them on the "
            "data source itself."
        )
    # Only a data source with provided credentials binds a member's own; every
    # other type (SFTP, Gmail, ...) keeps its owner's credentials, set at
    # creation or with set_credentials() and update() in the SDK.
    if mode != "PROVIDED" or not hasattr(sc, "set_credentials"):
        raise click.ClickException(
            f"Data source '{name}' does not take member credentials; its owner sets "
            "them with `hops datasource create`, or with set_credentials() and "
            "update() in the SDK."
        )
    return sc


def _upload_wallet(ctx: click.Context, sc: Any, local_zip: str) -> tuple[str, str]:
    """Stage the wallet under a new name in the caller's own home, where the backend accepts it.

    Returns:
        The HopsFS path to bind and the project-relative path to remove it by.
    """
    import hopsworks

    project = session.get_project(ctx)
    try:
        username = hopsworks.get_users_api()._get_current_user().username
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not resolve your username: {exc}") from exc
    target_dir = f"Users/{username}/.datasources/{sc._env_name().lower()}"
    file_name = f"wallet-{uuid.uuid4().hex}.zip"
    dataset_api = project.get_dataset_api()
    try:
        makedirs(dataset_api, target_dir)
        with tempfile.TemporaryDirectory() as tmp:
            staged = os.path.join(tmp, file_name)
            shutil.copyfile(local_zip, staged)
            dataset_api.upload(staged, target_dir)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not upload the wallet: {exc}") from exc
    relative = f"{target_dir}/{file_name}"
    output.info("Uploaded wallet to %s", relative)
    return f"/Projects/{project.backing_name}/{relative}", relative


def _discard_wallet(ctx: click.Context, relative: str | None) -> None:
    if not relative:
        return
    try:
        session.get_project(ctx).get_dataset_api().remove(relative)
    except Exception as exc:  # noqa: BLE001
        output.warn("Could not remove the uploaded wallet %s: %s", relative, exc)


def _validate(sc: Any, name: str, args: dict[str, Any]) -> dict[str, Any]:
    """The backend's verdict on the credentials, as a click error when they are rejected."""
    try:
        result = sc._validate_credentials(**args)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not validate credentials for data source '{name}': {exc}"
        ) from exc
    if not result.get("valid"):
        code = result.get("errorCode")
        detail = result.get("message") or "the data source rejected the credentials"
        raise click.ClickException(
            f"Data source '{name}' rejected the credentials"
            + (f" ({code})" if code else "")
            + f": {detail}"
        )
    return result


def _binding_rows(binding: dict[str, Any]) -> list[list[Any]]:
    return [
        ["Status", binding.get("status", "?")],
        ["Username env var", binding.get("username_env_var") or "-"],
        ["Password secret", binding.get("password_secret_name") or "-"],
        ["Wallet path", binding.get("wallet_path") or "-"],
        ["Wallet password secret", binding.get("wallet_password_secret_name") or "-"],
        ["Validated at", output.format_ts(binding.get("validated_at"))],
    ]


# D417 asks for an Args entry for **values, which docsig (ignore_kwargs) refuses.
@connector_credentials.command("set")
@click.argument("name")
@_credential_options
@click.pass_context
def credentials_set(ctx: click.Context, name: str, **values: Any) -> None:  # noqa: D417
    """Save your credentials for a data source.

    Save your credentials for a data source to your account, once the data source accepts them.

    Nothing is saved when the data source rejects them.
    An option not given keeps what is already bound, so `--password` alone rotates the password and keeps the username and wallet.
    Each credential option is given by value or by account entry name.

    \f
    Args:
        ctx: Click context.
        name: Data source name.
    """
    sc = _provided_connector(ctx, name)
    args = _credential_arguments(ctx, sc, values)
    staged = None
    if values.get("wallet"):
        args["wallet_path"], staged = _upload_wallet(ctx, sc, values["wallet"])
    # Once saved, the backend owns the staged wallet and removes the one it replaced.
    try:
        binding = sc.set_credentials(**args)
    except Exception as exc:  # noqa: BLE001
        _discard_wallet(ctx, staged)
        raise click.ClickException(f"Could not save the credentials: {exc}") from exc
    except BaseException:
        _discard_wallet(ctx, staged)
        raise
    output.success("✓ Saved your credentials for %s", name)
    if output.JSON_MODE:
        output.print_json(redact(binding))
    else:
        output.print_table(["FIELD", "VALUE"], _binding_rows(binding))


@connector_credentials.command("validate")
@click.argument("name")
@_credential_options
@click.pass_context
def credentials_validate(ctx: click.Context, name: str, **values: Any) -> None:  # noqa: D417
    """Test credentials against a data source without saving.

    A wallet is uploaded under a new name for the test, which reads it from HopsFS,
    and removed again afterwards.
    Each credential option is given by value or by account entry name.

    \f
    Args:
        ctx: Click context.
        name: Data source name.
    """
    sc = _provided_connector(ctx, name)
    args = _credential_arguments(ctx, sc, values)
    staged = None
    if values.get("wallet"):
        args["wallet_path"], staged = _upload_wallet(ctx, sc, values["wallet"])
    try:
        result = _validate(sc, name, args)
    finally:
        _discard_wallet(ctx, staged)
    if output.JSON_MODE:
        output.print_json(redact(result))
        return
    output.success("✓ Data source %s accepted the credentials", name)


@connector_credentials.command("info")
@click.argument("name")
@click.pass_context
def credentials_show(ctx: click.Context, name: str) -> None:
    """Show your credential binding, never the values.

    Show your binding for a data source: status and account entry names, never values.

    \f
    Args:
        ctx: Click context.
        name: Data source name.
    """
    sc = _provided_connector(ctx, name)
    try:
        binding = sc.get_credentials()
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not read your credentials: {exc}") from exc
    if output.JSON_MODE:
        output.print_json(redact(binding))
        return
    output.print_table(["FIELD", "VALUE"], _binding_rows(binding))


@connector_credentials.command("delete")
@click.argument("name")
@click.option("--yes", is_flag=True, help="Skip confirmation.")
@click.pass_context
def credentials_delete(ctx: click.Context, name: str, yes: bool) -> None:
    """Remove your credentials for a data source.

    Remove your binding for a data source, its wallet file and its default-named account entries.

    The default env var and secrets (DS_<NAME>_<feature store id>_USER, ds_<name>_<feature store id>_password and ds_<name>_<feature store id>_wallet_password) are deleted from your account; ones you named yourself stay.

    \f
    Args:
        ctx: Click context.
        name: Data source name.
        yes: Skip confirmation when True.
    """
    sc = _provided_connector(ctx, name)
    if not yes:
        output.confirm(f"Remove your credentials for '{name}'?")
    try:
        sc.delete_credentials()
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not remove the credentials: {exc}") from exc
    output.success("✓ Removed your credentials for %s", name)


# endregion


@datasource_group.command("delete")
@click.argument("name")
@click.option("--yes", is_flag=True, help="Skip confirmation.")
@click.option(
    "--keep-data",
    is_flag=True,
    help="Keep the offline data its feature groups store on it. Needs Hopsworks 5.3 "
    "or later.",
)
@click.pass_context
def connector_delete(ctx: click.Context, name: str, yes: bool, keep_data: bool) -> None:
    """Delete a data source and its feature groups.

    The source read here is the one deleted: a same-name source made since is kept.

    \f
    Args:
        ctx: Click context.
        name: Connector name.
        yes: Skip confirmation when True.
        keep_data: Keep the offline data of its feature groups on an S3, GCS or Glue data source.
    """
    fs = session.get_feature_store(ctx)
    if keep_data:
        from hopsworks_common import client

        backend_version = client._backend_before_5_3()
        if backend_version:
            raise click.ClickException(
                f"Hopsworks {backend_version} cannot keep the data of the feature "
                "groups of a deleted data source; it needs Hopsworks 5.3 or later."
            )
    # The backend answers the delete of an unknown name as a success.
    connector_id = _get_connector(fs, name)["id"]
    groups = _groups_on(fs, connector_id)
    if groups:
        with_what = (
            "with the jobs Hopsworks made for them (their offline data on it is kept)"
            if keep_data
            else "with their data and the jobs Hopsworks made for them"
        )
        click.echo(f"Deleted with it, {with_what}: " + ", ".join(groups), err=True)
    if not yes:
        kept = " Their offline data on it is kept." if keep_data else ""
        output.confirm(
            f"Delete connector '{name}' and the feature groups that use it?{kept}",
            action=f"Delete connector '{name}'",
        )

    from hopsworks_common import events
    from hopsworks_common.core import rest

    path = ["featurestores", getattr(fs, "id", None), "storageconnectors", name]
    if keep_data:
        # A path of its own, so that a backend without this option answers 404 instead of deleting the data.
        path.append("keepdata")
    try:
        with events.tracked("datasource", "delete", name=name):
            rest._send_request(
                "DELETE",
                rest._project_path(*path),
                query_params={"expectedId": connector_id},
            )
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not delete data source '{name}': {exc}"
        ) from exc
    if output.JSON_MODE:
        output.print_json({"id": connector_id, "name": name, "featureGroups": groups})
        return
    output.success("✓ Deleted connector %s", name)


@datasource_group.command("databases")
@click.argument("name")
@click.pass_context
def connector_databases(ctx: click.Context, name: str) -> None:
    """List databases visible through a connector.

    \f
    Args:
        ctx: Click context.
        name: Connector name.
    """
    ds = _data_source(ctx, name)
    try:
        databases = ds.get_databases()
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not list databases: {exc}") from exc
    if output.JSON_MODE:
        output.print_json(databases)
        return
    output.print_table(["DATABASE"], [[db] for db in databases or []])


@datasource_group.command("sync")
@click.argument("name")
@click.option(
    "--feature-group",
    help="Feature group to upsert into; defaults to one named after the mailbox, "
    "e.g. jane_doe_gmails for jane.doe@gmail.com or jane_doe_outlooks for jane.doe@outlook.com, "
    "or <data source>_pages for Confluence.",
)
@click.option(
    "--attachments-path",
    help="Directory inside a dataset for attachment files; defaults to Resources/gmail/<feature group>, "
    "Resources/outlook/<feature group> or Resources/confluence/<feature group>.",
)
@click.option(
    "--query", help="Gmail search query, as typed in the Gmail search box; Gmail only."
)
@click.option(
    "--label",
    "labels",
    multiple=True,
    help="Gmail label id, e.g. INBOX, or Outlook folder id; repeatable. A message in any of them is copied; "
    "'hops datasource labels' lists them.",
)
@click.option(
    "--strategy",
    type=click.Choice(["INCREMENTAL_TIMESTAMP", "FULL_LOAD"], case_sensitive=False),
    default="INCREMENTAL_TIMESTAMP",
    show_default=True,
    help="Gmail and Outlook: INCREMENTAL_TIMESTAMP adds new messages; FULL_LOAD copies them all again and removes the rest.",
)
@click.option("--start-date", help="Earliest receive time to copy, e.g. 2026-01-01.")
@click.option(
    "--space",
    "spaces",
    multiple=True,
    help="Confluence space key to mirror, e.g. ENG; repeatable, up to 50. "
    "'hops datasource spaces' lists them.",
)
@click.option(
    "--no-blog-posts", is_flag=True, help="Confluence: copy pages only, not blog posts."
)
@click.option(
    "--no-attachments", is_flag=True, help="Confluence: do not write attachment files."
)
@click.option(
    "--full-load",
    is_flag=True,
    help="Confluence: fetch every page on every run instead of the changed ones.",
)
@click.option(
    "--full-refresh-days",
    type=click.IntRange(1, 90),
    help="Confluence: days after which an incremental run fetches every page again; 7 by default.",
)
@click.option(
    "--schedule",
    type=click.Choice(["hourly", "daily"], case_sensitive=False),
    help="Run at the top of every hour, or daily at 00:00 UTC.",
)
@click.option(
    "--job-name",
    help="Job name; defaults to <data source>_gmail_sync, _outlook_sync or _confluence_sync.",
)
@click.option("--env", "environment", help="Python environment for the job.")
@click.option(
    "--start/--no-start", default=True, show_default=True, help="Start a run now."
)
@click.pass_context
def connector_sync(
    ctx: click.Context,
    name: str,
    feature_group: str | None,
    attachments_path: str | None,
    query: str | None,
    labels: tuple[str, ...],
    strategy: str,
    start_date: str | None,
    spaces: tuple[str, ...],
    no_blog_posts: bool,
    no_attachments: bool,
    full_load: bool,
    full_refresh_days: int | None,
    schedule: str | None,
    job_name: str | None,
    environment: str | None,
    start: bool,
) -> None:
    """Sync mail or Confluence into a feature group.

    Sync a Gmail, Outlook or Confluence source into a feature group.

    Creates or updates a job that copies the data source into a Delta feature group.

    \f
    Args:
        ctx: Click context.
        name: Gmail, Outlook or Confluence data source name.
        feature_group: Feature group name.
        attachments_path: Directory for attachment files.
        query: Gmail search query.
        labels: Gmail label ids or Outlook folder ids; a message in any of them is copied.
        strategy: INCREMENTAL_TIMESTAMP or FULL_LOAD, for Gmail and Outlook.
        start_date: Earliest receive time to copy.
        spaces: Confluence space keys.
        no_blog_posts: Leave Confluence blog posts out.
        no_attachments: Write no Confluence attachment files.
        full_load: Fetch every Confluence page on every run.
        full_refresh_days: Days after which an incremental Confluence run fetches every page again.
        schedule: hourly or daily.
        job_name: Job name.
        environment: Python environment for the job.
        start: Start a run now when True.
    """
    from hsfs.storage_connector import ConfluenceConnector, OutlookConnector

    confluence_flags = {
        "--space": bool(spaces),
        "--no-blog-posts": no_blog_posts,
        "--no-attachments": no_attachments,
        "--full-load": full_load,
        "--full-refresh-days": full_refresh_days is not None,
    }
    mail_flags = {
        "--query": bool(query),
        "--label": bool(labels),
        "--start-date": bool(start_date),
        "--strategy": ctx.get_parameter_source("strategy")
        is not ParameterSource.DEFAULT,
    }
    data_source = _data_source(ctx, name)
    try:
        connector = data_source.storage_connector
        is_confluence = isinstance(connector, ConfluenceConnector)
        refused = [
            flag
            for flag, given in (
                mail_flags if is_confluence else confluence_flags
            ).items()
            if given
        ]
        if refused:
            kind = "Gmail and Outlook" if is_confluence else "Confluence"
            raise click.ClickException(
                f"{', '.join(refused)} only applies to {kind} data sources"
            )
        if is_confluence:
            if not spaces:
                raise click.ClickException(
                    "Choose the spaces to mirror with --space; 'hops datasource spaces' lists them"
                )
            selection = {
                "spaces": list(spaces),
                "include_blog_posts": not no_blog_posts,
                "include_attachments": not no_attachments,
                "sync_mode": "FULL_LOAD" if full_load else "INCREMENTAL",
                "full_refresh_days": full_refresh_days or 7,
            }
        elif isinstance(connector, OutlookConnector):
            if query:
                raise click.ClickException(
                    "Option --query is Gmail only; select Outlook messages with --label folder ids."
                )
            selection = {
                "folders": list(labels),
                "loading_strategy": strategy.upper(),
                "initial_value": start_date,
            }
        else:
            selection = {
                "query": query,
                "labels": list(labels),
                "loading_strategy": strategy.upper(),
                "initial_value": start_date,
            }
        job = data_source.sync(
            feature_group_name=feature_group,
            attachments_path=attachments_path,
            **selection,
            schedule=schedule,
            job_name=job_name,
            environment=environment,
            start=start,
        )
    except click.ClickException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not set up the sync job: {exc}") from exc
    if output.JSON_MODE:
        output.print_json({"job": job.name, "started": start, "schedule": schedule})
        return
    output.success(
        f"Sync job {job.name} saved"
        + (" and running" if start else "")
        + (f", scheduled {schedule}" if schedule else "")
    )


@datasource_group.command("spaces")
@click.argument("name")
@click.option("--key", help="A space key, to check that the token can read that space.")
@click.pass_context
def connector_spaces(ctx: click.Context, name: str, key: str | None) -> None:
    """List the Confluence spaces a sync can select.

    These are the spaces the data source's token can read.

    \f
    Args:
        ctx: Click context.
        name: Confluence data source name.
        key: Space key to look up.
    """
    from hsfs.storage_connector import ConfluenceConnector

    sc = _data_source(ctx, name).storage_connector
    if not isinstance(sc, ConfluenceConnector):
        raise click.ClickException(f"{name} is not a Confluence data source")
    try:
        spaces = sc.get_spaces(key=key)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not list spaces: {exc}") from exc
    if output.JSON_MODE:
        output.print_json(spaces)
        return
    output.print_table(
        ["KEY", "NAME", "TYPE"],
        [[s.get("key"), s.get("name"), s.get("type")] for s in spaces],
    )


@datasource_group.command("labels")
@click.argument("name")
@click.pass_context
def connector_labels(ctx: click.Context, name: str) -> None:
    """List Gmail labels or Outlook folders.

    List Gmail labels or Outlook folders of a data source.

    These are the labels or folders of the mailbox that a sync can select.

    \f
    Args:
        ctx: Click context.
        name: Gmail or Outlook data source name.
    """
    sc = _data_source(ctx, name).storage_connector
    try:
        lister = getattr(sc, "get_labels", None) or sc.get_folders
        labels = lister()
    except AttributeError as exc:
        raise click.ClickException(
            f"{name} is not a Gmail or Outlook data source"
        ) from exc
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not list labels: {exc}") from exc
    if output.JSON_MODE:
        output.print_json(labels)
        return
    output.print_table(["ID", "NAME"], [[i, n] for i, n in labels.items()])


@datasource_group.command("sync-jobs")
@click.argument("name")
@click.pass_context
def connector_sync_jobs(ctx: click.Context, name: str) -> None:
    """List the sync jobs of a mail or Confluence source.

    List the sync jobs of a Gmail, Outlook or Confluence data source.

    \f
    Args:
        ctx: Click context.
        name: Gmail, Outlook or Confluence data source name.
    """
    sc = _data_source(ctx, name).storage_connector
    try:
        jobs = sc.list_sync_jobs()
    except AttributeError as exc:
        raise click.ClickException(
            f"{name} is not a Gmail, Outlook or Confluence data source"
        ) from exc
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not list sync jobs: {exc}") from exc
    if output.JSON_MODE:
        output.print_json(
            [
                {
                    "job": j.job_name,
                    "featureGroup": j.feature_group_name,
                    "attachments": j.path,
                    "strategy": _sync_strategy(j),
                }
                for j in jobs
            ]
        )
        return
    output.print_table(
        ["JOB", "FEATURE GROUP", "ATTACHMENTS", "STRATEGY"],
        [[j.job_name, j.feature_group_name, j.path, _sync_strategy(j)] for j in jobs],
    )


def _sync_strategy(job: Any) -> str | None:
    """A mail sync job's loading strategy, or a Confluence sync job's mode."""
    return getattr(job, "loading_strategy", None) or getattr(job, "sync_mode", None)


@datasource_group.command("tables")
@click.argument("name")
@click.option("--database", help="Database to list tables from.")
@click.pass_context
def connector_tables(ctx: click.Context, name: str, database: str | None) -> None:
    """List the tables of a database behind a connector.

    List tables in a database reachable through a connector.

    \f
    Args:
        ctx: Click context.
        name: Connector name.
        database: Database name.
    """
    ds = _data_source(ctx, name)
    group = _synced_group(getattr(ds, "storage_connector", ds))
    if group:
        raise click.ClickException(
            _synced_tables_message(session.get_feature_store(ctx), group, name)
        )
    try:
        tables = ds.get_tables(database=database)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not list tables: {exc}") from exc

    tables = list(tables or [])
    rows = [
        [
            getattr(t, "table", None) or "?",
            getattr(t, "database", None) or database or "-",
            getattr(t, "group", None) or "-",
        ]
        for t in tables
    ]
    # File sources (S3, ADLS, GCS) list one entry per file with its path; SQL sources have none.
    if any(getattr(t, "path", None) for t in tables):
        for row, t in zip(rows, tables):
            row.append(getattr(t, "path", None) or "-")
        output.print_table(["TABLE", "DATABASE", "SCHEMA", "PATH"], rows)
        return
    output.print_table(["TABLE", "DATABASE", "SCHEMA"], rows)


def _listed_tables(ds, database: str | None) -> list:
    """The source's table listing, or none for a source that cannot list (REST, CRM)."""
    try:
        return ds.get_tables(database=database) or []
    except Exception:  # noqa: BLE001
        return []


def _resolve_table(ds, table: str, database: str | None, listed: list | None = None):
    """Return the data source of ``table`` as the source lists it.

    The listing carries the schema a bare table name lacks, so a read by name
    alone is looked up there first; ``schema.table`` picks one schema's table.
    A bare name listed in several schemas is refused rather than guessed. A
    source that cannot list tables (REST, CRM) or does not list this name is
    read with the name as given.
    """
    if listed is None:
        listed = _listed_tables(ds, database)
    schema, _, bare = table.rpartition(".")
    found = [
        entry
        for entry in listed or []
        if getattr(entry, "table", None) == bare
        and (not schema or getattr(entry, "group", None) == schema)
    ]
    if len(found) > 1:
        names = ", ".join(sorted(f"{getattr(e, 'group', None)}.{bare}" for e in found))
        raise click.ClickException(
            f"Table '{table}' is in several schemas: {names}. Name one as schema.table."
        )
    if found:
        return found[0]
    # A file source (S3, GCS, ADLS) lists each file as a table named without
    # its extension and with no schema: a file name, with or without its
    # folders, is that table.
    stem = posixpath.splitext(posixpath.basename(table))[0]
    by_file = [
        entry
        for entry in listed or []
        if getattr(entry, "table", None) == stem and not getattr(entry, "group", None)
    ]
    if stem != table and len(by_file) == 1:
        return by_file[0]
    ds.table = table
    return ds


def _unlisted_hint(reads: list, listed: list) -> str:
    """Name the listed tables when a read asked for one the source does not list.

    A read that failed on a name the listing lacks is most often a misspelt
    table: the names the source does list say what to pass.
    """
    names = sorted(
        {
            f"{entry.group}.{entry.table}"
            if getattr(entry, "group", None)
            else entry.table
            for entry in listed or ()
            if getattr(entry, "table", None)
        }
    )
    asked = [table for table, read in reads if not any(read is e for e in listed or ())]
    if not names or not asked:
        return ""
    shown = ", ".join(names[:20]) + (", ..." if len(names) > 20 else "")
    return (
        f" It lists no table {', '.join(repr(t) for t in asked)}; its tables: {shown}."
    )


def _preview_rows(preview) -> list[dict]:
    """Flatten the backend's preview into one ``{column: value}`` dict per row.

    The backend nests the rows as ``{"preview": [{"values": [{"value0": column,
    "value1": value}, ...]}, ...]}``; a null cell has no ``value1``. A column is
    keyed by its feature name (lower case, spaces as underscores), as the
    features beside the preview are named: a CRM answers ``Id``, its feature is ``id``.
    """
    if isinstance(preview, dict):
        preview = preview.get("preview")
    return [
        {
            util._autofix_feature_name(cell["value0"]): cell.get("value1")
            for cell in row.get("values", [])
        }
        for row in preview or []
        if isinstance(row, dict)
    ]


# Sources whose listing is not authoritative: a REST endpoint or CRM object it does not list is still read by its name.
_READ_AS_GIVEN = ("REST", "CRM")


def _preview_table(
    ds: Any,
    name: str,
    table: str,
    database: str | None,
    schema: str | None,
    listed: list | None = None,
) -> Any:
    """The data source of the table a preview reads.

    A REST or CRM source reads a table it does not list by the name given; `listed` is its listing, read once for several tables.
    Any other source resolves it through `_table`, which refuses a table it does not list; there `schema.table` without --schema names the schema too, and a file is found by its name without its folders.
    """
    if getattr(ds.storage_connector, "type", None) in _READ_AS_GIVEN:
        return _resolve_table(
            ds, f"{schema}.{table}" if schema else table, database, listed
        )
    try:
        return _table(ds, name, table, database, schema)
    except click.ClickException:
        group, _, bare = table.rpartition(".")
        if schema is not None or not group:
            raise
        # A file source (S3, GCS, ADLS) lists each file as a table named without its extension and with no schema.
        stem = posixpath.splitext(posixpath.basename(table))[0]
        for named, in_schema in ((bare, group), (stem, None)):
            try:
                found = _table(ds, name, named, database, in_schema)
            except click.ClickException:
                continue
            path = getattr(found, "path", None)
            if in_schema or (
                not getattr(found, "group", None)
                and (not path or f"/{path}".endswith(f"/{table}"))
            ):
                return found
        raise


def _read_target(table: str | None, ds: Any, name: str) -> str:
    """What a preview read, for its hops line: the table, path or query, else the source's name."""
    return (
        table
        or getattr(ds, "table", None)
        or getattr(ds, "path", None)
        or getattr(ds, "query", None)
        or name
    )


@datasource_group.command("preview")
@click.argument("name")
@click.argument("table_arg", metavar="[TABLE]", required=False)
@click.option(
    "--table",
    "tables",
    multiple=True,
    help=(
        "Table, sheet or collection to preview, as schema.table when the name "
        "is in several schemas, or the path of a file in an object store; the "
        "TABLE argument is the same. Required for every connector type unless the "
        "data source already names one; list them with `hops datasource tables`. "
        "Repeat it to preview several tables in one call: a CRM (but Google "
        "Analytics), Google Sheets or REST source fetches them with one job; "
        "any other source reads each on its own, and a table that fails shows "
        "its error while the rest are still read."
    ),
)
@click.option(
    "--database",
    help="Database the table lives in (connector-dependent, e.g. SQL, Snowflake).",
)
@click.option(
    "--schema",
    help="Schema (on BigQuery, dataset) of the table, when several hold one by its name.",
)
@click.option(
    "--limit",
    "-n",
    "limit",
    type=click.IntRange(min=1),
    default=10,
    show_default=True,
    help="Number of rows to print.",
)
@rest_endpoint.options
@click.pass_context
def connector_preview(
    ctx: click.Context,
    name: str,
    table_arg: str | None,
    tables: tuple[str, ...],
    database: str | None,
    schema: str | None,
    limit: int,
    endpoint: str | None,
    params: tuple[str, ...],
    pagination: str | None,
    pagination_options: tuple[str, ...],
) -> None:
    """Preview a few rows of a data source's tables.

    Reads the source's saved table when none is named.

    With --json, one table prints {"features": [{"name", "type"}], "preview":
    [{column: value}]}; several tables print that same object under each
    table's name: {"<table>": {"features": [...], "preview": [...]}}. A
    table that failed holds {"error": ..., "cause": ...} instead, the other
    tables are still read, and the exit code is 1. A failure of the whole
    command prints that error object alone.

    \f
    Args:
        ctx: Click context.
        name: Data source name.
        table_arg: A table, given as the TABLE argument.
        tables: Tables to preview, as `hops datasource tables` lists them, or paths of files in an object store.
        database: Database that contains the tables.
        schema: Schema that contains the tables.
        limit: Rows to print per table; the backend sends its own sample (about 50 rows).
        endpoint: A REST source's endpoint, relative to its base URL.
        params: The endpoint's query parameters, KEY=VALUE.
        pagination: The endpoint's pagination type.
        pagination_options: Settings of the pagination type, KEY=VALUE.
    """
    if table_arg is not None and tables and tables != (table_arg,):
        raise click.UsageError(
            f"Two tables given, '{table_arg}' and --table '{', '.join(tables)}': pass one, "
            "or each with --table."
        )
    tables = tables or ((table_arg,) if table_arg is not None else ())
    if not tables and schema:
        raise click.UsageError("--schema requires a table name.")
    source = _data_source(ctx, name)
    if endpoint is not None:
        if len(tables) > 1:
            raise click.UsageError(
                "--endpoint reads one endpoint: pass one table or none."
            )
        tables = (tables[0] if tables else rest_endpoint.endpoint_table(endpoint),)
        source = rest_endpoint.with_endpoint(
            copy.copy(source), endpoint, params, pagination, pagination_options
        )
    else:
        rest_endpoint.with_endpoint(
            source, None, params, pagination, pagination_options
        )
    if tables:
        listed = (
            _listed_tables(source, database)
            if getattr(source.storage_connector, "type", None) in _READ_AS_GIVEN
            else None
        )

        def resolve(table: str) -> Any:
            return _preview_table(
                copy.copy(source), name, table, database, schema, listed
            )

        if len(tables) > 1 and not _batch_fetches(source):
            _preview_each(name, tables, resolve, listed, limit)
            return
        try:
            reads = [(table, resolve(table)) for table in tables]
        except click.ClickException as exc:
            if output.JSON_MODE:
                output.print_json(_error_entry(exc.message))
            raise
    else:
        name_one = (
            "pass --table (and --database where the type needs it). "
            f"List them with `hops datasource tables {name}`."
        )
        if database is not None:
            source.database = database
        # Any other type reads the selection saved on its connector, which `source` does not show.
        if not source.table and getattr(source.storage_connector, "type", None) in (
            *_READ_AS_GIVEN,
            "GOOGLE_SHEETS",
        ):
            raise click.UsageError(
                f"Connector '{name}' needs a table to preview: {name_one}"
            )
        reads = [(None, source)]
    try:
        datas = _read_previews(source, [read for _, read in reads])
    except Exception as exc:  # noqa: BLE001
        hint = (
            _unlisted_hint(reads, listed)
            if tables
            else f" To preview one table, {name_one}"
        )
        message = f"Could not preview data source '{name}': {_reason(exc, hint)}"
        if output.JSON_MODE:
            output.print_json(_error_entry(message))
        raise click.ClickException(message) from exc
    try:
        shown = [
            _show_preview(name, table, read, data, limit, len(reads) > 1)
            for (table, read), data in zip(reads, datas, strict=True)
        ]
    except click.ClickException as exc:
        if output.JSON_MODE:
            output.print_json(_error_entry(exc.message))
        raise
    if output.JSON_MODE:
        output.print_json(
            shown[0]
            if len(reads) == 1
            else {
                _read_target(table, read, name): one
                for (table, read), one in zip(reads, shown, strict=True)
            }
        )


def _batch_fetches(ds: Any) -> bool:
    """Whether the source reads several tables with one schema-fetch job.

    The backend's batch endpoint takes CRM, Google Sheets and REST sources, but
    refuses Google Analytics with more than one resource.
    """
    from hsfs.storage_connector import CRMSource, StorageConnector

    connector = getattr(ds, "storage_connector", None)
    kind = getattr(connector, "type", None)
    if kind in (StorageConnector.GOOGLE_SHEETS, StorageConnector.REST):
        return True
    crm = getattr(connector, "crm_type", None)
    return kind == StorageConnector.CRM and getattr(crm, "value", crm) != (
        CRMSource.GOOGLE_ANALYTICS.value
    )


def _reason(exc: BaseException, hint: str) -> str:
    """A read's failure text, with the listed-tables hint after it."""
    reason = str(exc).rstrip()
    if hint and not reason.endswith("."):
        reason += "."
    return reason + hint


def _error_entry(message: str) -> dict:
    """The JSON of a failed read: its text and the Cause line's text, if any."""
    return {"error": message, "cause": causes.cause(message)}


def _preview_each(
    name: str,
    tables: tuple[str, ...],
    resolve: Callable[[str], Any],
    listed: list | None,
    limit: int,
) -> None:
    """Preview several tables of a source that reads them one by one.

    A failed table gets its error and Cause in place of rows, and the other
    tables are still read: one `resolve` refuses, one whose read fails, or one
    whose rows JSON cannot hold. The second table to fail with the same text
    stops the reads: the rest get that text too, unread (a refused login or an
    unreachable host fails every table alike). Exits non-zero when any failed.
    """
    shown: dict[str, dict] = {}
    failed: list[str] = []
    seen: dict[str, int] = {}
    stopped: str | None = None
    for table in tables:
        if stopped is not None:
            entry = _error_entry(stopped)
            entry["error"] = f"Not read: two tables before it failed with: {stopped}"
        else:
            try:
                read = resolve(table)
                try:
                    data = read.get_data()
                except Exception as exc:  # noqa: BLE001
                    raise click.ClickException(
                        _reason(exc, _unlisted_hint([(table, read)], listed))
                    ) from exc
                shown[table] = _show_preview(name, table, read, data, limit, True)
                continue
            except click.ClickException as exc:
                reason = exc.message
                entry = _error_entry(reason)
                seen[reason] = seen.get(reason, 0) + 1
                if seen[reason] >= 2:
                    stopped = reason
        shown[table] = entry
        failed.append(table)
        if not output.JSON_MODE:
            click.echo(f"\n{table}")
            click.echo(f"Error: {entry['error']}")
            if entry["cause"]:
                click.echo(f"Cause: {entry['cause']}")
    if output.JSON_MODE:
        output.print_json(shown)
    if failed:
        raise click.ClickException(
            f"{len(failed)} of {len(tables)} tables of '{name}' failed: "
            + ", ".join(failed)
        )


def _read_previews(ds: Any, reads: list[Any]) -> list[Any]:
    """The data of each read, in order: one batch call where the source takes it."""
    if len(reads) > 1 and _batch_fetches(ds):
        by_name = ds.storage_connector.get_data_batch(reads)
        return [by_name[read.table] for read in reads]
    return [read.get_data() for read in reads]


def _show_preview(
    name: str, table: str | None, ds: Any, data: Any, limit: int, titled: bool
) -> dict:
    """Print one read's rows, relay them to the host, and return its JSON.

    In JSON mode, rows whose columns share one JSON key are refused, since the JSON would keep only one of them.
    """
    from hopsworks_common import events, util

    features = (data.features if data else None) or []
    # Each row holds its cells as {"value0": column, "value1": value}; a null cell has no value1.
    rows = [row.get("values") or [] for row in _preview_value_rows(data)][:limit]
    clashes = "; ".join(
        " and ".join(repr(n) for n in names) for names in _same_json_keys(rows)
    )
    target = _read_target(table, ds, name)
    if output.JSON_MODE and clashes:
        raise click.ClickException(
            f"Columns {clashes} have the same name in JSON rows; "
            "preview without --json to see each."
        )
    if not output.JSON_MODE and clashes:
        output.warn(
            f"Columns {clashes} have one feature name; a row that holds only some of them shows none."
        )
    columns = [f.name for f in features]
    printed = [
        [fg_cmd._truncate_cell(v) for v in line] for line in _text_rows(features, rows)
    ]
    if not output.JSON_MODE:
        if titled:
            click.echo(f"\n{target}")
        output.print_table(columns, printed)
    # The host shows what the agent read without reading the source again (a null stays null).
    names = [util._autofix_feature_name(f.name) for f in features]
    events.source_preview(
        name,
        target,
        columns,
        [
            [
                None if value is None else cell
                for value, cell in zip(_row_values(row, names), line, strict=True)
            ]
            for row, line in zip(rows, printed, strict=True)
        ],
    )
    return {
        "features": [{"name": f.name, "type": f.type} for f in features],
        "preview": [
            {
                util._autofix_feature_name(cell["value0"]): cell.get("value1")
                for cell in row
            }
            for row in rows
        ],
    }


def _same_json_keys(rows: list[list[dict]]) -> list[list[str]]:
    """The names of the columns that the rows would write under one JSON key.

    The backend lowercases a column's name in the rows only, and the SDK also turns its spaces into underscores.
    So columns such as `ID` and `id` are two cells of one name in a row.
    A document store's rows each hold their own fields, so two rows can also each hold one of two such names.
    """
    from hopsworks_common import util

    # Per key, the names of all rows, and the most names one row holds, repeats included.
    distinct: dict[str, list[str]] = {}
    widest: dict[str, list[str]] = {}
    for row in rows:
        in_row: dict[str, list[str]] = {}
        for cell in row:
            name = cell["value0"]
            in_row.setdefault(util._autofix_feature_name(name), []).append(name)
        for key, names in in_row.items():
            known = distinct.setdefault(key, [])
            known.extend(name for name in names if name not in known)
            if len(names) > len(widest.get(key, [])):
                widest[key] = names
    clashes = [max(names, widest[key], key=len) for key, names in distinct.items()]
    return [names for names in clashes if len(names) > 1]


def _text_rows(features: list, rows: list[list[dict]]) -> list[list]:
    """The rows' values under the features: by column name, since a document store's row lists only its own fields, in its own order."""
    from hopsworks_common import util

    names = [util._autofix_feature_name(f.name) for f in features]
    return [
        ["" if value is None else value for value in _row_values(row, names)]
        for row in rows
    ]


# The inference endpoint's DataSourceInferenceController.formatPreview reads fewer rows for wider schemas.
# truncateValue folds ASCII whitespace, trims U+0000 through U+0020 and clips at 120 UTF-16 code units.
_INFERENCE_VALUE_CHARS = 120
_INFERENCE_WHITESPACE = re.compile(r"\s+", re.ASCII)
_INFERENCE_TRIM = "".join(map(chr, range(33)))


def _preview_value_rows(data: Any) -> list:
    """The preview rows of `data`, which the backend nests in an object of their own, {"preview": [rows]}."""
    preview = data.preview if data else None
    if isinstance(preview, dict):
        preview = preview.get("preview")
    return preview if isinstance(preview, list) else []


def _cells(row: Any) -> list[dict]:
    """The column and value pairs of a preview row."""
    cells = row.get("values") if isinstance(row, dict) else None
    if not isinstance(cells, list):
        return []
    return [cell if isinstance(cell, dict) else {} for cell in cells]


def _row_values(cells: list[dict], names: list[str]) -> list:
    """The value of each feature named in `names` in one row, None where the row has none.

    Feature names are autofixed, as the cells' column names are not, so columns such as `customer id` and `customer_id` have one feature name.
    Features that share a name take the cells of that name in order when the row holds one for each.
    In a row that holds fewer, which feature a cell is of is unknown, and none of them takes it.
    """
    from collections import Counter

    from hopsworks_common import util

    by_name: dict[str, list] = {}
    for cell in cells:
        name = util._autofix_feature_name(str(cell.get("value0")))
        by_name.setdefault(name, []).append(cell.get("value1"))
    wanted = Counter(names)
    known = {
        name: iter(values)
        for name, values in by_name.items()
        if len(values) == wanted[name]
    }
    return [next(known[name]) if name in known else None for name in names]


def _inference_value(value: Any) -> Any:
    """Keep enough of a long cell for the server to produce the same prompt."""
    if not isinstance(value, str) or len(value) <= _INFERENCE_VALUE_CHARS:
        return value
    # Trimming the prefix also removes an incomplete whitespace run at its end.
    # Once more than 120 characters remain, no suffix can change the first 120.
    end = _INFERENCE_VALUE_CHARS * 2
    while True:
        normalized = _INFERENCE_WHITESPACE.sub(" ", value[:end]).strip(_INFERENCE_TRIM)
        if len(normalized) > _INFERENCE_VALUE_CHARS:
            # This many code points retain at least the 120 UTF-16 units the server uses.
            return normalized[:_INFERENCE_VALUE_CHARS] + "…"
        if end >= len(value):
            return normalized
        end *= 2


def _inference_preview(data: Any) -> Any:
    """The preview to infer metadata from: the rows the inference endpoint reads, each with a cell per feature, in the order of the features.

    The SDK takes the i-th cell of a row as the i-th feature's sample.
    A document store's row holds only its own document's fields, in its own order, so the cells are matched to the features by name.
    """
    from hsfs.core.data_source_data import DataSourceData

    features = data.features or []
    names = [feature.name for feature in features]
    row_limit = max(3, int(100 * 1.1 ** -len(features)))
    rows = [
        {
            "values": [
                {"value0": feature.column_name, "value1": _inference_value(value)}
                for feature, value in zip(
                    features, _row_values(_cells(row), names), strict=True
                )
            ]
        }
        for row in _preview_value_rows(data)[:row_limit]
    ]
    return DataSourceData(features=features, preview=rows)


@datasource_group.command("infer-metadata")
@click.argument("name")
@click.argument("table")
@click.option("--database", help="Database the table lives in (connector-dependent).")
@click.option(
    "--schema",
    help="Schema (on BigQuery, dataset) of the table, when several hold one by its name.",
)
@click.pass_context
def connector_infer_metadata(
    ctx: click.Context,
    name: str,
    table: str,
    database: str | None,
    schema: str | None,
) -> None:
    """Infer feature metadata for a table.

    Calls the same LLM-backed endpoint as the "Infer metadata" button in the
    UI: suggests a renamed feature name, Hopsworks type, and description per
    column, plus a primary key and event time. Use this before mounting an
    external table as an external feature group, or before creating a new
    feature group from it.

    \f
    Args:
        ctx: Click context.
        name: Connector name.
        table: Table name to infer metadata for, or the path of a file in an object store.
        database: Database that contains the table.
        schema: Schema that contains the table.
    """
    from hopsworks_common.client.exceptions import PlatformIntelligenceException

    match = _table(_data_source(ctx, name), name, table, database, schema)
    try:
        data = match.get_data()
        # With no data, the SDK fetches the preview again and says there is nothing to infer from.
        inferred = match.infer_metadata(
            preview_data=_inference_preview(data) if data is not None else None
        )
    except PlatformIntelligenceException as exc:
        raise click.ClickException(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not infer metadata of table '{table}': {exc}"
        ) from exc

    if output.JSON_MODE:
        output.print_json(inferred.to_dict())
        return

    rows = [
        [f.original_name, f.new_name, f.type, output.first_line(f.description)]
        for f in inferred.features
    ]
    output.print_table(["ORIGINAL", "NEW", "TYPE", "DESCRIPTION"], rows)
    if inferred.suggested_primary_key:
        click.echo(
            f"Suggested primary key: {', '.join(inferred.suggested_primary_key)}"
        )
    if inferred.suggested_event_time:
        click.echo(f"Suggested event time: {inferred.suggested_event_time}")
    if inferred.suggested_description:
        click.echo(f"Suggested description: {inferred.suggested_description}")


@datasource_group.command("platform-intelligence")
@click.pass_context
def connector_platform_intelligence(ctx: click.Context) -> None:
    """Say whether platform intelligence is on.

    Say whether platform intelligence is switched on in this cluster.

    Prints `enabled` or `disabled` and calls no model.
    `infer-metadata` needs it enabled.

    \f
    Args:
        ctx: Click context.
    """
    from hopsworks_common.core.variable_api import VariableApi

    session.get_project(ctx)
    try:
        answer = VariableApi()._get_variable("platformIntelligenceEnabled")
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not read the platform intelligence setting: {exc}"
        ) from exc
    enabled = str(answer).strip().lower() == "true"
    if output.JSON_MODE:
        output.print_json({"enabled": enabled})
        return
    click.echo("enabled" if enabled else "disabled")


# region SharePoint
#
# A SharePoint data source is not read as tables: its syncs copy library folders
# into datasets, so it gets its own command group.


_FILES_SOURCE_TYPES = ("S3", "GCS", "ADLS", "SFTP", "GOOGLE_DRIVE")


def _files_source(ctx: click.Context, name: str) -> Any:
    sc = _data_source(ctx, name).storage_connector
    if getattr(sc, "type", None) not in _FILES_SOURCE_TYPES:
        raise click.ClickException(
            f"Data source '{name}' is {getattr(sc, 'type', None)}, not S3, GCS, "
            "ADLS, SFTP or Google Drive."
        )
    return sc


def _files_job_dict(job: Any, execution_id: Any = None) -> dict[str, Any]:
    result = {
        "job": job.name,
        "dataset": job.dataset_name,
        "prefix": job.prefix,
        "include": job.include,
        "exclude": job.exclude,
        "mirrorDeletions": job.mirror_deletions,
        "indexFeatureGroup": job.index_feature_group,
        "maxFileSizeMb": job.max_file_size_mb,
        "copyWorkers": job.copy_workers,
        "transformScript": job.transform_script,
        "keepOriginal": job.keep_original,
        "schedule": job.schedule,
    }
    if execution_id is not None:
        result["executionId"] = execution_id
    return result


_FILES_JOB_HEADERS = ["JOB", "DATASET", "PREFIX", "SCHEDULE", "MIRROR", "INDEX"]


def _files_job_rows(jobs: list[Any]) -> list[list[Any]]:
    return [
        [
            j.name,
            j.dataset_name,
            j.prefix or "/",
            j.schedule or "once",
            "yes" if j.mirror_deletions else "no",
            j.index_feature_group or "-",
        ]
        for j in jobs
    ]


@datasource_group.command("ingest-files")
@click.argument("name")
@click.option(
    "--dataset", required=True, help="Dataset the files are copied into (owned or new)."
)
@click.option(
    "--prefix",
    default="",
    help="Prefix inside the bucket, container, SFTP root path or Drive folder, relative to it; everything when unset.",
)
@click.option(
    "--include", multiple=True, help="Glob of files to copy. Repeat for several."
)
@click.option(
    "--exclude", multiple=True, help="Glob of files to skip. Repeat for several."
)
@click.option(
    "--mirror-deletions",
    is_flag=True,
    help="Delete files from the dataset that are gone from the source.",
)
@click.option(
    "--index",
    "index_files",
    is_flag=True,
    help="Keep an index feature group files_<dataset>, one row per file.",
)
@click.option("--index-name", help="Name of the index feature group. Implies --index.")
@click.option(
    "--max-file-size-mb", type=int, help="Skip larger files; unset or 0 for no limit."
)
@click.option(
    "--copy-workers",
    type=click.IntRange(1, 16),
    default=4,
    show_default=True,
    help="Files downloaded at the same time; 1 copies one file at a time.",
)
@click.option(
    "--transform-script",
    help="Path in the project of a .py file whose HopsFileTransformer runs on every file before it is stored, e.g. Resources/transform.py.",
)
@click.option(
    "--keep-original",
    is_flag=True,
    help="With --transform-script: also store each file as it is in the source; outputs go under _transformed/.",
)
@click.option(
    "--cron",
    help="Schedule, a Quartz cron expression in UTC, seconds first, e.g. '0 0 2 ? * *' for daily at 02:00.",
)
@click.option(
    "--name", "job_name", help="Job name; <source>_<dataset>_files when unset."
)
@click.option("--no-run", is_flag=True, help="Create the job without running it.")
@click.pass_context
def connector_ingest_files(
    ctx: click.Context,
    name: str,
    dataset: str,
    prefix: str,
    include: tuple[str, ...],
    exclude: tuple[str, ...],
    mirror_deletions: bool,
    index_files: bool,
    index_name: str | None,
    max_file_size_mb: int | None,
    copy_workers: int,
    transform_script: str | None,
    keep_original: bool,
    cron: str | None,
    job_name: str | None,
    no_run: bool,
) -> None:
    """Copy files from a data source into a dataset.

    The files are those under a prefix of an S3, GCS, ADLS, SFTP or Google Drive data source. Creates a files ingestion job and, unless --no-run, starts its first run.

    \f
    Args:
        ctx: Click context.
        name: Data source name.
        dataset: Dataset to copy into.
        prefix: Prefix inside the bucket or container.
        include: Include globs.
        exclude: Exclude globs.
        mirror_deletions: Whether deletions are mirrored.
        index_files: Whether to keep an index feature group.
        index_name: Name of the index feature group.
        max_file_size_mb: File size cap in MB.
        copy_workers: Number of files downloaded at the same time.
        transform_script: Project path of the script that transforms every file.
        keep_original: Whether the files are also stored as they are in the source.
        cron: Cron expression of the schedule.
        job_name: Name of the job.
        no_run: Whether to skip the first run.
    """
    if keep_original and not transform_script:
        raise click.ClickException("Option --keep-original needs --transform-script.")
    if index_name is not None and not index_name.strip():
        raise click.ClickException("Option --index-name must not be empty.")
    if max_file_size_mb is not None and max_file_size_mb < 0:
        raise click.ClickException("Option --max-file-size-mb must be 0 or more.")
    index: bool | str = index_name if index_name else index_files
    sc = _files_source(ctx, name)
    job = _call(
        "create the files job",
        lambda: sc.ingest_files(
            dataset=dataset,
            prefix=prefix,
            include=list(include),
            exclude=list(exclude),
            mirror_deletions=mirror_deletions,
            index=index,
            max_file_size_mb=max_file_size_mb,
            copy_workers=copy_workers,
            transform_script=transform_script,
            keep_original=keep_original,
            schedule=cron,
            name=job_name,
        ),
    )
    execution_id = None
    if not no_run:
        execution = _call("run the files job", lambda: job.run(await_termination=False))
        execution_id = getattr(execution, "id", None)
    if output.JSON_MODE:
        output.print_json(_files_job_dict(job, execution_id))
        return
    output.print_table(_FILES_JOB_HEADERS, _files_job_rows([job]))
    if execution_id is None:
        output.success("✓ Created job %s into dataset %s", job.name, job.dataset_name)
    else:
        output.success(
            "✓ Created job %s into dataset %s, execution %s started",
            job.name,
            job.dataset_name,
            execution_id,
        )


@datasource_group.command("files-jobs")
@click.argument("name")
@click.pass_context
def connector_files_jobs(ctx: click.Context, name: str) -> None:
    """List the files ingestion jobs of a data source.

    The data source is an S3, GCS, ADLS, SFTP or Google Drive one.

    \f
    Args:
        ctx: Click context.
        name: Data source name.
    """
    sc = _files_source(ctx, name)
    jobs = _call("list the files jobs", sc.get_files_ingestion_jobs)
    if output.JSON_MODE:
        output.print_json([_files_job_dict(j) for j in jobs])
        return
    output.print_table(_FILES_JOB_HEADERS, _files_job_rows(jobs))


def _sharepoint(ctx: click.Context, name: str) -> Any:
    sc = _data_source(ctx, name).storage_connector
    if getattr(sc, "type", None) != "SHAREPOINT":
        raise click.ClickException(
            f"Data source '{name}' is {getattr(sc, 'type', None)}, not SHAREPOINT."
        )
    return sc


def _sync(ctx: click.Context, name: str, sync_id: int) -> Any:
    sc = _sharepoint(ctx, name)
    try:
        return sc.get_sync(sync_id)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Sync {sync_id} of '{name}': {exc}") from exc


def _sync_rows(syncs: list[Any]) -> list[list[Any]]:
    return [
        [
            s.id,
            s.dataset_name,
            f"{s.drive_name or s.drive_id}/{s.folder_path or ''}",
            (s.cron_expression or "once") + (" (paused)" if s.paused else ""),
            s.state,
            output.format_ts(s.last_run_finished),
            s.files_total,
            s.bytes_total,
            s.index_feature_group or "-",
        ]
        for s in syncs
    ]


_SYNC_HEADERS = [
    "ID",
    "DATASET",
    "SOURCE",
    "SCHEDULE",
    "STATE",
    "LAST RUN",
    "FILES",
    "BYTES",
    "INDEX",
]


def _print_sync(sync: Any) -> None:
    if output.JSON_MODE:
        output.print_json(sync.to_dict())
        return
    output.print_table(_SYNC_HEADERS, _sync_rows([sync]))


def _call(what: str, fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except click.ClickException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not {what}: {exc}") from exc


@datasource_group.group("sharepoint")
def sharepoint_group() -> None:
    """Browse, copy and sync SharePoint folders.

    Browse, copy and sync SharePoint folders into datasets.
    """


@sharepoint_group.command("drives")
@click.argument("name")
@click.pass_context
def sharepoint_drives(ctx: click.Context, name: str) -> None:
    """List the document libraries of the site.

    \f
    Args:
        ctx: Click context.
        name: Data source name.
    """
    sc = _sharepoint(ctx, name)
    drives = _call("list libraries", sc.list_drives)
    output.print_table(
        ["ID", "NAME", "WEB URL"],
        [[d.get("id"), d.get("name"), d.get("web_url", "-")] for d in drives],
    )


@sharepoint_group.command("folders")
@click.argument("name")
@click.option("--drive", "drive_id", required=True, help="Library id, from `drives`.")
@click.option(
    "--path", default="", help="Folder inside the library; the root when unset."
)
@click.pass_context
def sharepoint_folders(ctx: click.Context, name: str, drive_id: str, path: str) -> None:
    """List the child folders of a folder in a document library.

    \f
    Args:
        ctx: Click context.
        name: Data source name.
        drive_id: Library id.
        path: Folder path inside the library.
    """
    sc = _sharepoint(ctx, name)
    folders = _call("list folders", lambda: sc.list_folders(drive_id, path))
    output.print_table(["ID", "NAME"], [[f.get("id"), f.get("name")] for f in folders])


@sharepoint_group.command("copy")
@click.argument("name")
@click.option("--drive", "drive_id", required=True, help="Library id, from `drives`.")
@click.option(
    "--folder", default="", help="Folder inside the library; the root when unset."
)
@click.option(
    "--dataset", default="sharepoint", show_default=True, help="Dataset to create."
)
@click.option("--alert-receiver", help="Alert receiver notified when the copy fails.")
@click.option(
    "--index-files",
    is_flag=True,
    help="Index the files in a Delta feature group, one row per file, partitioned by first ingestion date.",
)
@click.pass_context
def sharepoint_copy(
    ctx: click.Context,
    name: str,
    drive_id: str,
    folder: str,
    dataset: str,
    alert_receiver: str | None,
    index_files: bool,
) -> None:
    """Copy a library folder into a new dataset, once.

    The copy runs now, without a schedule.

    \f
    Args:
        ctx: Click context.
        name: Data source name.
        drive_id: Library id.
        folder: Folder path inside the library.
        dataset: Dataset to create.
        alert_receiver: Alert receiver for failed runs.
        index_files: Whether to index the files in a feature group.
    """
    sc = _sharepoint(ctx, name)
    sync = _call(
        "copy the folder",
        lambda: sc.copy_folder(
            drive_id=drive_id,
            folder_path=folder,
            dataset_name=dataset,
            alert_receiver=alert_receiver,
            index_files=index_files,
        ),
    )
    _print_sync(sync)
    output.success("✓ Copying into dataset %s (sync %s)", sync.dataset_name, sync.id)


@sharepoint_group.command("reset-script")
@click.argument("name")
@click.option("--yes", is_flag=True, help="Skip confirmation.")
@click.pass_context
def sharepoint_reset_script(ctx: click.Context, name: str, yes: bool) -> None:
    """Reset the sync script to the platform template.

    Overwrites the data source's sync script.

    \f
    Args:
        ctx: Click context.
        name: Data source name.
        yes: Skip confirmation when True.
    """
    sc = _sharepoint(ctx, name)
    if not yes:
        script = sc.script_path or "the sync script"
        output.confirm(
            f"Overwrite {script}, discarding its edits?", f"Overwrite {script}"
        )
    _call("reset the sync script", sc.reset_script)
    output.success("✓ Reset %s", sc.script_path or "the sync script")


@sharepoint_group.group("sync")
def sharepoint_sync_group() -> None:
    """Syncs of a library folder into a dataset."""


@sharepoint_sync_group.command("create")
@click.argument("name")
@click.option("--drive", "drive_id", required=True, help="Library id, from `drives`.")
@click.option(
    "--folder", default="", help="Folder inside the library; the root when unset."
)
@click.option(
    "--dataset", default="sharepoint", show_default=True, help="Dataset to create."
)
@click.option(
    "--cron",
    default="0 0 * ? * *",
    show_default=True,
    help="Schedule, a Quartz cron expression in UTC, seconds first, e.g. '0 0 2 ? * *' for daily at 02:00.",
)
@click.option(
    "--include",
    multiple=True,
    help="rclone pattern of files to copy. Repeat for several.",
)
@click.option(
    "--exclude",
    multiple=True,
    help="rclone pattern of files to skip. Repeat for several.",
)
@click.option(
    "--max-file-size-mb",
    type=int,
    default=1024,
    show_default=True,
    help="Skip larger files; 0 for no limit.",
)
@click.option(
    "--mirror-deletions/--no-mirror-deletions",
    default=True,
    show_default=True,
    help="Delete files from the dataset that are not in the folder.",
)
@click.option("--alert-receiver", help="Alert receiver notified when a run fails.")
@click.option(
    "--run-now/--no-run-now",
    default=True,
    show_default=True,
    help="Start the first run now.",
)
@click.option(
    "--index-files",
    is_flag=True,
    help="Index the files in a Delta feature group, one row per file, partitioned by first ingestion date.",
)
@click.option(
    "--index-feature-group",
    help="Name of the index feature group; sharepoint_<dataset> when unset. Implies --index-files.",
)
@click.pass_context
def sharepoint_sync_create(
    ctx: click.Context,
    name: str,
    drive_id: str,
    folder: str,
    dataset: str,
    cron: str,
    include: tuple[str, ...],
    exclude: tuple[str, ...],
    max_file_size_mb: int,
    mirror_deletions: bool,
    alert_receiver: str | None,
    run_now: bool,
    index_files: bool,
    index_feature_group: str | None,
) -> None:
    """Create a scheduled sync of a library folder.

    The folder is copied into a new dataset.

    \f
    Args:
        ctx: Click context.
        name: Data source name.
        drive_id: Library id.
        folder: Folder path inside the library.
        dataset: Dataset to create.
        cron: Cron expression of the schedule.
        include: Include patterns.
        exclude: Exclude patterns.
        max_file_size_mb: File size cap in MB.
        mirror_deletions: Whether deletions are mirrored.
        alert_receiver: Alert receiver for failed runs.
        run_now: Whether to start the first run now.
        index_files: Whether to index the files in a feature group.
        index_feature_group: Name of the index feature group.
    """
    sc = _sharepoint(ctx, name)
    sync = _call(
        "create the sync",
        lambda: sc.create_sync(
            drive_id=drive_id,
            folder_path=folder,
            dataset_name=dataset,
            schedule=cron,
            include=list(include),
            exclude=list(exclude),
            max_file_size_mb=max_file_size_mb,
            mirror_deletions=mirror_deletions,
            alert_receiver=alert_receiver,
            run_now=run_now,
            index_files=index_files,
            index_feature_group=index_feature_group,
        ),
    )
    _print_sync(sync)
    output.success("✓ Created sync %s into dataset %s", sync.id, sync.dataset_name)


@sharepoint_sync_group.command("list")
@click.argument("name")
@click.pass_context
def sharepoint_sync_list(ctx: click.Context, name: str) -> None:
    """List the syncs of a SharePoint data source.

    \f
    Args:
        ctx: Click context.
        name: Data source name.
    """
    sc = _sharepoint(ctx, name)
    syncs = _call("list syncs", sc.get_syncs)
    if output.JSON_MODE:
        output.print_json([s.to_dict() for s in syncs])
        return
    output.print_table(_SYNC_HEADERS, _sync_rows(syncs))


@sharepoint_sync_group.command("status")
@click.argument("name")
@click.argument("sync_id", type=int)
@click.pass_context
def sharepoint_sync_status(ctx: click.Context, name: str, sync_id: int) -> None:
    """Show the run state and counters of a sync.

    \f
    Args:
        ctx: Click context.
        name: Data source name.
        sync_id: Sync id.
    """
    sync = _sync(ctx, name, sync_id)
    status = _call("get the sync status", sync.status)
    if output.JSON_MODE:
        output.print_json(status)
        return
    output.print_table(
        ["FIELD", "VALUE"],
        [[k, "-" if v is None else v] for k, v in status.items()]
        + [["audit_path", sync.audit_path or "-"]]
        + [["index_feature_group", sync.index_feature_group or "-"]],
    )


def _sync_action(command: str, help: str, act: Callable[[Any], Any], done: str) -> None:
    @sharepoint_sync_group.command(command, help=help)
    @click.argument("name")
    @click.argument("sync_id", type=int)
    @click.pass_context
    def run(ctx: click.Context, name: str, sync_id: int) -> None:
        sync = _sync(ctx, name, sync_id)
        result = _call(f"{command} the sync", lambda: act(sync))
        if output.JSON_MODE:
            output.print_json(_action_json(result))
            return
        output.success(done, sync_id)


def _action_json(result: Any) -> Any:
    to_dict = getattr(result, "to_dict", None)
    if callable(to_dict):
        return to_dict()
    if result is None or isinstance(result, dict):
        return result
    return job_cmd._execution_to_dict(result)


_sync_action(
    "run",
    "Start a run of the sync now, also while paused or unscheduled.",
    lambda s: s.run(),
    "✓ Started sync %s",
)
_sync_action(
    "pause", "Disable the sync's schedule.", lambda s: s.pause(), "✓ Paused sync %s"
)
_sync_action(
    "resume",
    "Re-enable the sync's schedule.",
    lambda s: s.resume(),
    "✓ Resumed sync %s",
)
_sync_action(
    "resync",
    "Run the sync now comparing file contents by checksum.",
    lambda s: s.force_full_resync(),
    "✓ Started a full resync of sync %s",
)


@sharepoint_sync_group.command("schedule")
@click.argument("name")
@click.argument("sync_id", type=int)
@click.option(
    "--cron",
    help="New schedule, a Quartz cron expression in UTC, seconds first, e.g. '0 0 2 ? * *' for daily at 02:00.",
)
@click.option(
    "--none",
    "remove",
    is_flag=True,
    help="Remove the schedule; the sync then runs only when started.",
)
@click.pass_context
def sharepoint_sync_schedule(
    ctx: click.Context, name: str, sync_id: int, cron: str | None, remove: bool
) -> None:
    """Set or remove the schedule of a sync.

    \f
    Args:
        ctx: Click context.
        name: Data source name.
        sync_id: Sync id.
        cron: New cron expression.
        remove: Remove the schedule.
    """
    if bool(cron) == remove:
        raise click.UsageError("Pass exactly one of --cron and --none.", ctx)
    sync = _sync(ctx, name, sync_id)
    _call("set the sync schedule", lambda: sync.set_schedule(None if remove else cron))
    _print_sync(sync)


@sharepoint_sync_group.command("set-folder")
@click.argument("name")
@click.argument("sync_id", type=int)
@click.option(
    "--folder", required=True, help='Folder inside the same library; "" for the root.'
)
@click.pass_context
def sharepoint_sync_set_folder(
    ctx: click.Context, name: str, sync_id: int, folder: str
) -> None:
    """Point a sync at another folder of its library.

    The next run reconciles the dataset.

    \f
    Args:
        ctx: Click context.
        name: Data source name.
        sync_id: Sync id.
        folder: New folder path.
    """
    sync = _sync(ctx, name, sync_id)
    _call("set the sync folder", lambda: sync.set_folder(folder))
    _print_sync(sync)


@sharepoint_sync_group.command("index")
@click.argument("name")
@click.argument("sync_id", type=int)
@click.option(
    "--on/--off",
    "enabled",
    required=True,
    help="Start or stop indexing; --off keeps the feature group.",
)
@click.option(
    "--feature-group",
    help="Name of the index feature group; sharepoint_<dataset> when unset.",
)
@click.pass_context
def sharepoint_sync_index(
    ctx: click.Context,
    name: str,
    sync_id: int,
    enabled: bool,
    feature_group: str | None,
) -> None:
    """Turn indexing of a sync's files on or off.

    The files are indexed in a feature group; the next run brings it up to date.

    \f
    Args:
        ctx: Click context.
        name: Data source name.
        sync_id: Sync id.
        enabled: Whether to index.
        feature_group: Name of the index feature group.
    """
    sync = _sync(ctx, name, sync_id)
    fields: dict[str, Any] = {"index_files": enabled}
    if enabled and feature_group:
        fields["index_feature_group"] = feature_group
    _call("index the sync", lambda: sync.update(**fields))
    _print_sync(sync)


@sharepoint_sync_group.command("delete")
@click.argument("name")
@click.argument("sync_id", type=int)
@click.option(
    "--keep-files",
    is_flag=True,
    help="Keep the dataset, audit log and index feature group.",
)
@click.option(
    "--force", is_flag=True, help="Stop a run in progress instead of refusing."
)
@click.option("--yes", is_flag=True, help="Skip confirmation.")
@click.pass_context
def sharepoint_sync_delete(
    ctx: click.Context,
    name: str,
    sync_id: int,
    keep_files: bool,
    force: bool,
    yes: bool,
) -> None:
    """Delete a sync, its job and its dataset.

    The dataset stays with --keep-files.

    \f
    Args:
        ctx: Click context.
        name: Data source name.
        sync_id: Sync id.
        keep_files: Keep the dataset.
        force: Stop a run in progress.
        yes: Skip confirmation when True.
    """
    sync = _sync(ctx, name, sync_id)
    if not yes:
        what = "keeping" if keep_files else "and DELETE"
        index = (
            f" and index feature group '{sync.index_feature_group}'"
            if sync.index_feature_group
            else ""
        )
        output.confirm(
            f"Delete sync {sync_id} {what} dataset '{sync.dataset_name}'{index}?"
        )
    deleted = _call(
        "delete the sync", lambda: sync.delete(keep_files=keep_files, force=force)
    )
    if output.JSON_MODE:
        output.print_json({"id": sync_id, "deleted": deleted})
        return
    if deleted:
        output.success("✓ Deleted sync %s", sync_id)
        return
    output.warn(
        "Sync %s is still DELETING: its run did not stop in time.\n"
        "Run the delete again to finish it: hops datasource sharepoint sync delete %s %s%s --force --yes",
        sync_id,
        name,
        sync_id,
        " --keep-files" if keep_files else "",
    )


@sharepoint_sync_group.command("audit")
@click.argument("name")
@click.argument("sync_id", type=int)
@click.option("--day", help="Day in UTC as YYYY-MM-DD; today when unset.")
@click.pass_context
def sharepoint_sync_audit(
    ctx: click.Context, name: str, sync_id: int, day: str | None
) -> None:
    """Show the paths a sync's runs changed on one day.

    \f
    Args:
        ctx: Click context.
        name: Data source name.
        sync_id: Sync id.
        day: Day in UTC.
    """
    sync = _sync(ctx, name, sync_id)
    rows = _call("get the sync audit", lambda: sync.get_audit(day=day))
    output.print_table(
        ["DATE", "EXECUTION", "OP", "KIND", "PATH", "SRC_PATH"],
        [
            [
                r.get("date"),
                r.get("execution_id"),
                r.get("op"),
                r.get("kind"),
                r.get("path"),
                r.get("src_path") or "",
            ]
            for r in rows
        ],
    )


# endregion


def _warn_closed_port(fs: Any, body: dict[str, Any]) -> None:
    """Warn when the source's port is not open under the project's egress policy."""
    port = body.get("port") or body.get("databasePort")
    if port is None:
        return
    from hopsworks.cli import egress

    egress.warn_if_closed(getattr(fs, "project_name", None), port)


def _test_connector(ctx: click.Context, body: dict[str, Any]) -> None:
    fs = session.get_feature_store(ctx)
    _warn_closed_port(fs, body)
    from hopsworks_common.core import rest

    try:
        result = rest._send_request(
            "POST",
            rest._project_path(
                "featurestores",
                getattr(fs, "id", None),
                "storageconnectors",
                "testConnection",
            ),
            json_body=body,
        )
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not connect to data source '{body.get('name', '?')}': {exc}"
        ) from exc
    result = result if isinstance(result, dict) else {}
    message = (result.get("connectionOutput") or "").strip()
    # The checkers report success as exit code 0, or 200 for HTTP sources.
    if result.get("statusCode") not in (0, 200):
        raise click.ClickException(
            f"Could not connect to data source '{body.get('name', '?')}': {message or 'no output'}"
        )
    # An agent read a passing test as the create and previewed a source that did not exist yet.
    output.success(
        "✓ Connection to %s works%s. Nothing was created: run the same command without --test to create it.",
        body["name"],
        f": {message}" if message else "",
    )


def _create_connector(ctx: click.Context, body: dict[str, Any]) -> dict[str, Any]:
    fs = session.get_feature_store(ctx)
    _warn_closed_port(fs, body)
    from hopsworks_common import events
    from hopsworks_common.core import rest

    try:
        with events.tracked("datasource", "create", name=body.get("name")):
            stored = rest._send_request(
                "POST",
                rest._project_path(
                    "featurestores", getattr(fs, "id", None), "storageconnectors"
                ),
                json_body=body,
            )
    except Exception as exc:  # noqa: BLE001
        if "privateKey" in body and body.get("storageConnectorType") == "SNOWFLAKE":
            # A server error may echo the submitted PEM or passphrase.
            raise click.ClickException(
                "Could not create the Snowflake connector. Check the connection and key-pair settings."
            ) from None
        raise click.ClickException(
            f"Could not create data source '{body.get('name', '?')}': {exc}"
        ) from exc
    # A cluster that predates S3-compatible storage drops the endpoint and creates an AWS data source.
    if body.get("endpoint") and not (stored or {}).get("endpoint"):
        raise click.ClickException(
            f"Connector {body['name']} was created without its endpoint, so it targets AWS S3: "
            "the Hopsworks cluster predates S3-compatible storage. "
            "Upgrade Hopsworks to 5.3 or later before using --endpoint."
        )
    output.success("✓ Created connector %s", body["name"])
    return stored or {}


# region Google Drive and Google Analytics
#
# Hopsworks reads these two itself on the account's Google grant and copies them into
# datasets through its syncs (.../storageconnectors/<name>/<segment>/syncs, the same REST
# for both). Hopsable's connect card makes the source and its sync: Drive files come only
# from Google's Picker and a GA sync is made at the link, so there is no create here.

_GOOGLE = {
    "google-drive": ("google_drive", "Google Drive"),
    "google-analytics": ("google_analytics", "Google Analytics"),
}


def _synced_group(sc: Any) -> str | None:
    """The command group of a source read through syncs, or None."""
    kind = getattr(sc, "type", None)
    if kind == "SHAREPOINT":
        return "sharepoint"
    if kind == "GOOGLE_DRIVE":
        return "google-drive"
    crm = getattr(sc, "crm_type", None)
    if (
        kind == "CRM"
        and str(getattr(crm, "value", crm) or "").upper() == "GOOGLE_ANALYTICS"
    ):
        return "google-analytics"
    return None


def _synced_tables_message(fs: Any, group: str, name: str) -> str:
    """What `tables` answers for a source read through syncs: where its files are."""
    said = f"{name} is not read as tables: its syncs copy it into datasets"
    if group not in _GOOGLE:
        return f"{said} (hops datasource {group} sync list {name}). Build from the files there."
    items = (_google_send("GET", _google_syncs_path(fs, group, name)) or {}).get(
        "items"
    ) or []
    if not items:
        return (
            f"{name} has no sync yet, so nothing was copied. "
            f"The {_GOOGLE[group][1]} files are picked in Hopsable's Connect card."
        )
    datasets = ", ".join(sorted({str(i.get("datasetName")) for i in items}))
    return (
        f"{said}: {datasets} (hops datasource {group} sync list {name}). "
        "Build from the files there (skill hops-data-sources)."
    )


def _google_source(ctx: click.Context, group: str, name: str) -> tuple[Any, Any]:
    fs = session.get_feature_store(ctx)
    try:
        sc = fs.get_data_source(name).storage_connector
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"No data source '{name}': {exc}") from exc
    found = _synced_group(sc)
    if found != group:
        hint = f" Use: hops datasource {found} sync list {name}" if found else ""
        raise click.ClickException(
            f"Data source '{name}' is not a {_GOOGLE[group][1]} source.{hint}"
        )
    return fs, sc


def _google_syncs_path(fs: Any, group: str, name: str, *tail: Any) -> list[Any]:
    from hopsworks_common.core import rest

    return rest._project_path(
        "featurestores",
        fs.id,
        "storageconnectors",
        name,
        _GOOGLE[group][0],
        "syncs",
        *tail,
    )


def _google_send(
    method: str,
    path: list[Any],
    query: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
) -> Any:
    from hopsworks_common.core import rest

    return _google_call(
        method.upper(), lambda: rest._send_request(method, path, query, body)
    )


_GOOGLE_HEADERS = [
    "ID",
    "DATASET",
    "STATE",
    "LAST RUN",
    "LAST SUCCESS",
    "FILES",
    "BYTES",
    "LAST ERROR",
]


def _google_rows(syncs: list[dict[str, Any]]) -> list[list[Any]]:
    return [
        [
            s.get("id"),
            s.get("datasetName"),
            s.get("state"),
            output.format_ts(s.get("lastRunFinished")),
            output.format_ts(s.get("lastSuccess")),
            s.get("filesTotal"),
            s.get("bytesTotal"),
            output.first_line(s.get("lastError") or "") or "-",
        ]
        for s in syncs
    ]


def _google_group(group: str) -> None:
    label = _GOOGLE[group][1]

    @datasource_group.group(
        group,
        short_help=f"The syncs of a {label} data source.",
        help=f"Check and rerun the syncs Hopsworks runs for a {label} data source.",
    )
    def g() -> None:
        pass

    @g.group("sync", help=f"Syncs that copy a {label} source into a dataset.")
    def sync() -> None:
        pass

    @sync.command("list", help=f"List the syncs of a {label} data source.")
    @click.argument("name")
    @click.pass_context
    def sync_list(ctx: click.Context, name: str) -> None:
        fs, _ = _google_source(ctx, group, name)
        items = (_google_send("GET", _google_syncs_path(fs, group, name)) or {}).get(
            "items"
        ) or []
        if output.JSON_MODE:
            output.print_json(items)
            return
        output.print_table(_GOOGLE_HEADERS, _google_rows(items))

    @sync.command("status", help="Show a sync's state, counters and last error.")
    @click.argument("name")
    @click.argument("sync_id", type=int)
    @click.pass_context
    def sync_status(ctx: click.Context, name: str, sync_id: int) -> None:
        fs, _ = _google_source(ctx, group, name)
        s = _google_send("GET", _google_syncs_path(fs, group, name, sync_id)) or {}
        if output.JSON_MODE:
            output.print_json(s)
            return
        rows = [
            [k, "-" if s.get(k) is None else s.get(k)]
            for k in (
                "id",
                "datasetName",
                "state",
                "cronExpression",
                "nextRunAt",
                "lastRunStarted",
                "lastRunFinished",
                "lastSuccess",
                "lastError",
                "filesTotal",
                "filesSkipped",
                "bytesTotal",
                "folderIds",
                "fileIds",
                "includePatterns",
                "excludePatterns",
                "maxFileSizeMb",
                "mirrorDeletions",
                "paused",
                "retryable",
            )
        ]
        rows += [
            [
                f"report {r.get('name')}",
                f"loaded up to {r.get('lastLoadedDate') or '-'}",
            ]
            for r in s.get("reports") or []
        ]
        output.print_table(["FIELD", "VALUE"], rows)

    def action(command: str, help: str, done: str) -> None:
        @sync.command(command, help=help)
        @click.argument("name")
        @click.argument("sync_id", type=int)
        @click.pass_context
        def act(ctx: click.Context, name: str, sync_id: int) -> None:
            fs, _ = _google_source(ctx, group, name)
            s = _google_send(
                "POST", _google_syncs_path(fs, group, name, sync_id, command)
            )
            if output.JSON_MODE:
                output.print_json(s)
                return
            output.success(done, sync_id, (s or {}).get("state", "unchanged"))

    action("run", "Start a run of the sync now.", "✓ Sync %s: %s")
    action("retry", "Retry a sync whose create failed half way.", "✓ Sync %s: %s")

    if group == "google-drive":
        _google_drive_settings(sync, group)

    @sync.command("delete", help="Delete a sync, and its dataset unless --keep-files.")
    @click.argument("name")
    @click.argument("sync_id", type=int)
    @click.option("--keep-files", is_flag=True, help="Keep the dataset and its files.")
    @click.option(
        "--force", is_flag=True, help="Stop a run in progress instead of refusing."
    )
    @click.option("--yes", is_flag=True, help="Skip confirmation.")
    @click.pass_context
    def sync_delete(
        ctx: click.Context,
        name: str,
        sync_id: int,
        keep_files: bool,
        force: bool,
        yes: bool,
    ) -> None:
        fs, _ = _google_source(ctx, group, name)
        path = _google_syncs_path(fs, group, name, sync_id)
        if not yes:
            dataset = (_google_send("GET", path) or {}).get("datasetName")
            what = "keeping" if keep_files else "and DELETE"
            output.confirm(f"Delete sync {sync_id} {what} dataset '{dataset}'?")
        _google_send(
            "DELETE",
            path,
            {"keepFiles": str(keep_files).lower(), "force": str(force).lower()},
        )
        if output.JSON_MODE:
            output.print_json({"id": sync_id, "deleted": True})
            return
        output.success("✓ Deleted sync %s", sync_id)


def _google_drive_settings(sync: click.Group, group: str) -> None:
    # What a Drive sync reads (its files and folders) changes only through a new pick in Hopsable's Connect card, by
    # the person who connected the source; these change how it runs.
    def put(ctx: click.Context, name: str, sync_id: int, body: dict[str, Any]) -> None:
        fs, _ = _google_source(ctx, group, name)
        s = _google_send("PUT", _google_syncs_path(fs, group, name, sync_id), body=body)
        if output.JSON_MODE:
            output.print_json(s)
            return
        output.success("✓ Sync %s updated", sync_id)

    @sync.command(
        "schedule",
        short_help="Set the sync's Quartz cron in UTC, or none.",
        help="Set the sync's Quartz cron in UTC, seconds first ('0 0 * ? * *' is hourly), or 'none' to copy only on run.",
    )
    @click.argument("name")
    @click.argument("sync_id", type=int)
    @click.argument("cron")
    @click.pass_context
    def schedule(ctx: click.Context, name: str, sync_id: int, cron: str) -> None:
        put(
            ctx,
            name,
            sync_id,
            {"cronExpression": None if cron.lower() == "none" else cron},
        )

    @sync.command("pause", help="Stop scheduled runs until resume.")
    @click.argument("name")
    @click.argument("sync_id", type=int)
    @click.pass_context
    def pause(ctx: click.Context, name: str, sync_id: int) -> None:
        put(ctx, name, sync_id, {"paused": True})

    @sync.command("resume", help="Start scheduled runs again.")
    @click.argument("name")
    @click.argument("sync_id", type=int)
    @click.pass_context
    def resume(ctx: click.Context, name: str, sync_id: int) -> None:
        put(ctx, name, sync_id, {"paused": False})

    @sync.command(
        "filter",
        short_help="Copy only the files that match --include and not --exclude.",
        help="Copy only files whose path under the dataset matches --include and not --exclude (globs, e.g. 'Reports/**/*.csv'), up to --max-size-mb.",
    )
    @click.argument("name")
    @click.argument("sync_id", type=int)
    @click.option("--include", "include", multiple=True, help="Glob to copy; repeat.")
    @click.option("--exclude", "exclude", multiple=True, help="Glob to skip; repeat.")
    @click.option(
        "--max-size-mb",
        type=click.IntRange(min=1),
        help="Skip files larger than this many MB (at least 1).",
    )
    @click.pass_context
    def filter_(
        ctx: click.Context,
        name: str,
        sync_id: int,
        include: tuple[str, ...],
        exclude: tuple[str, ...],
        max_size_mb: int | None,
    ) -> None:
        body: dict[str, Any] = {
            "includePatterns": list(include),
            "excludePatterns": list(exclude),
        }
        if max_size_mb is not None:
            body["maxFileSizeMb"] = max_size_mb
        put(ctx, name, sync_id, body)

    @sync.command(
        "mirror",
        short_help="Remove from the dataset the files removed in Drive.",
        help="With --on (the default for a new sync), a file removed in Drive is removed from the dataset at the next run.",
    )
    @click.argument("name")
    @click.argument("sync_id", type=int)
    @click.option("--on/--off", "on", required=True)
    @click.pass_context
    def mirror(ctx: click.Context, name: str, sync_id: int, on: bool) -> None:
        put(ctx, name, sync_id, {"mirrorDeletions": on})


for _group in _GOOGLE:
    _google_group(_group)


def _google_call(what: str, fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except click.ClickException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not complete the {what} request: {exc}"
        ) from exc
