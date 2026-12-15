"""Top-level Click application for the ``hops`` CLI.

This module wires global flags, loads config once per invocation, and
registers every subcommand group. Subcommand modules are imported on first
use via :class:`LazyGroup` so ``hops --help`` (and any direct subcommand
invocation) only pays the import cost of the modules it actually touches.
Loading every command's SDK transitively at startup made cold-path commands
like ``--help`` measurably slow (~2 s+); deferring keeps them snappy.
"""

from __future__ import annotations

import importlib
import json
import logging
import os
import re
import sys
import urllib.parse
from typing import TYPE_CHECKING, Any

import click
from hopsworks.cli import auth, causes, config, deprecations, output, scaffold


if TYPE_CHECKING:
    from collections.abc import Iterable


# Map ``<command-name> -> "<module>:<attribute>"``. The attribute is the
# already-decorated ``click.Command`` / ``click.Group`` exported by that
# module. The module itself is only imported when the user actually invokes
# the command (or asks for its --help).
_LAZY_SUBCOMMANDS: dict[str, str] = {
    "setup": "hopsworks.cli.commands.setup:setup_cmd",
    "admin": "hopsworks.cli.commands.admin:admin_group",
    "able": "hopsworks.cli.commands.able:able_group",
    "logout": "hopsworks.cli.commands.logout:logout_cmd",
    "login": "hopsworks.cli.commands.login:login_cmd",
    "project": "hopsworks.cli.commands.project:project_group",
    "files": "hopsworks.cli.commands.files:files_group",
    "fg": "hopsworks.cli.commands.fg:fg_group",
    "fv": "hopsworks.cli.commands.fv:fv_group",
    "datasource": "hopsworks.cli.commands.datasource:datasource_group",
    "td": "hopsworks.cli.commands.td:td_group",
    "model": "hopsworks.cli.commands.model:model_group",
    "deployment": "hopsworks.cli.commands.deployment:deployment_group",
    "env": "hopsworks.cli.commands.env:env_group",
    "secrets": "hopsworks.cli.commands.secrets:secrets_group",
    "job": "hopsworks.cli.commands.job:job_group",
    "alert": "hopsworks.cli.commands.alert:alert_group",
    "app": "hopsworks.cli.commands.app:app_group",
    "notebook": "hopsworks.cli.commands.notebook:notebook_group",
    "workload": "hopsworks.cli.commands.workload:workload_group",
    "agent": "hopsworks.cli.commands.agent:agent_group",
    "transformation": "hopsworks.cli.commands.transformation:transformation_group",
    "superset": "hopsworks.cli.commands.superset:superset_group",
    "search": "hopsworks.cli.commands.search:search_cmd",
    "semantic": "hopsworks.cli.commands.semantic:semantic_group",
    "score": "hopsworks.cli.commands.score:score_cmd",
    "trino": "hopsworks.cli.commands.trino:trino_group",
    "sql": "hopsworks.cli.commands.trino:trino_query",  # top-level alias of `trino query`
    "context": "hopsworks.cli.commands.context:context_cmd",
    "session": "hopsworks.cli.commands.session:session_group",
    "git": "hopsworks.cli.commands.git:git_group",
    "skills": "hopsworks.cli.commands.skills:skills_group",
    "init": "hopsworks.cli.commands.init:init_cmd",
    "factory": "hopsworks.cli.commands.factory:factory_group",
    "ontology": "hopsworks.cli.commands.ontology:ontology_group",
    "update": "hopsworks.cli.commands.update:update_cmd",
    "llm": "hopsworks.cli.commands.llm:llm_group",
    "prune": "hopsworks.cli.commands.prune:prune_cmd",
}


_HELP_OPTION_NAMES = ["-h", "--help"]
_JSON_HELP = "Output as JSON."
_VERIFY_HELP = (
    "Verify the TLS hostname; --no-verify for self-signed certificates. "
    "Overrides HOPSWORKS_HOSTNAME_VERIFICATION."
)

# RESTCodes.SchematizedTagErrorCode: the tag's schema is not defined on the cluster.
_TAG_SCHEMA_NOT_DEFINED = 370000
# RESTCodes.ProjectErrorCode: the caller's project role does not allow the action.
_PROJECT_ROLE_FORBIDDEN = 150068
# Quota refusals (HTTP 412): the limit that was reached. The server's message
# follows, with the value and the cluster's ask text.
_QUOTA_LIMITS = {
    150002: "You reached the limit on the number of projects you can own.",
    190004: "This project reached its Kafka topic limit.",
    270369: "This project reached its online table limit.",
    130087: "This project reached its compute quota.",
    540016: "This project reached its Trino catalog limit.",
    110059: "This project reached its storage quota.",
}
_QUOTA_TEXT_FROM_SERVER = {110059}


def _model_server_detail(body: dict) -> dict | None:
    """The structured error a deployment's model server answers with, also when the inference proxy wraps it in its message."""
    detail = body.get("detail")
    if detail is None and isinstance(body.get("usrMsg"), str):
        try:
            detail = json.loads(body["usrMsg"]).get("detail")
        except (ValueError, AttributeError):
            return None
    if isinstance(detail, dict) and detail.get("code"):
        return detail
    return None


def _model_server_text(detail: dict) -> str:
    """A model server's error message, followed by what it found wrong in each row."""
    errors = detail.get("errors")
    reasons = [_located_reason(e) for e in errors] if isinstance(errors, list) else []
    return "; ".join([str(detail.get("message") or detail["code"]), *reasons])


def _located_reason(error: object) -> str:
    """One `{"row", "field", "reason"}` error as `row 0, x: reason`, leaving out what it does not name; any other error as its text."""
    if not isinstance(error, dict):
        return str(error)
    where = []
    if error.get("row") is not None:
        where.append(f"row {error['row']}")
    if error.get("field"):
        where.append(str(error["field"]))
    reason = str(error.get("reason"))
    return f"{', '.join(where)}: {reason}" if where else reason


def _text(value: object) -> str | None:
    """`value` when it is a message, as a model server's plain `error` or `detail` is."""
    return value if isinstance(value, str) else None


def _project_owner(ctx: click.Context) -> str | None:
    """The project owner's full name, else their email; None when the project cannot be read.

    The owner is an email in the project info; its member list carries the names.
    """
    from hopsworks.cli import session  # noqa: PLC0415 - loaded once a call was refused

    try:
        project = session.get_project(ctx)
        email = project.owner
        for member in project.project_team or []:
            user = member.get("user") or {}
            if user.get("email") == email:
                name = f"{user.get('fname') or ''} {user.get('lname') or ''}".strip()
                return name or email
        return email or None
    except Exception:  # noqa: BLE001 - the refusal is reported either way
        return None


def _sdk_key_cache(cfg: config.HopsConfig) -> str | None:
    """The SDK's cached key file when ``hopsworks.login()`` read it, else None.

    With no key from the CLI, the SDK falls back to that cache, for the SaaS host only.
    """
    import hopsworks  # noqa: PLC0415 - loaded once a call was refused
    from hopsworks_common import constants  # noqa: PLC0415

    if cfg.api_key or not cfg.host:
        return None
    hostname = urllib.parse.urlparse(auth.normalize_host(cfg.host)).netloc
    if hostname.split(":")[0] != constants.HOSTS.SAAS_HOST:
        return None
    path = hopsworks._get_cached_api_key_path()
    return path if os.path.exists(path) else None


def _refused_key_hint(cfg: config.HopsConfig | None) -> str:
    """Name where the refused API key came from and how to replace it."""
    source = cfg.api_key_source if cfg is not None else None
    if source:
        return f" The key came from {source}: {auth.refused_key_fix(source)}."
    if cfg is not None and cfg.internal:
        return ""
    cache = _sdk_key_cache(cfg) if cfg is not None else None
    if cache:
        return (
            f" The key came from the SDK's key cache {cache}: delete it, or run "
            "`hops setup --force` to create a new one."
        )
    return (
        f" Check the key in {config.CONFIG_PATH}, or run `hops setup --force` "
        "to create a new one."
    )


def _explain_rest_error(
    exc: BaseException | None, ctx: click.Context | None = None
) -> str | None:
    """Reduce a REST failure to the one line a user can act on.

    Returns None for anything that is neither the SDK's ``RestAPIError`` nor a
    ``SemanticLayerException`` or ``OnlineIngestionException``, so callers can re-raise unrelated exceptions
    untouched. A semantic layer or online ingestion error already reads as that one line. A missing
    API key scope names the scope the endpoint wanted and how to grant it; a
    project role refusal names the project owner to ask, read from ``ctx``'s
    project; every other REST error keeps the status, the error code and the
    server's own user message and drops the URL and raw body that ``str(exc)``
    carries.
    A model server's error keeps its code, its message and the reason for each row, and a plain one its message.
    """
    from hopsworks_common.client import (
        exceptions,  # noqa: PLC0415 - loaded once the SDK has raised
    )

    if isinstance(
        exc, (exceptions.SemanticLayerException, exceptions.OnlineIngestionException)
    ):
        return str(exc)
    # The SDK wraps some refusals in its own exception, e.g. ProjectException
    # ("Could not find project") around a key without the PROJECT scope.
    if not isinstance(exc, exceptions.RestAPIError) and isinstance(
        getattr(exc, "__cause__", None), exceptions.RestAPIError
    ):
        exc = exc.__cause__
    if not isinstance(exc, exceptions.RestAPIError):
        return None
    response = exc.response
    try:
        body = response.json()
    except Exception:  # noqa: BLE001 - HTML error pages from a proxy
        body = {}
    if not isinstance(body, dict):
        body = {}
    code = body.get("errorCode")
    detail = (
        body.get("usrMsg")
        or body.get("errorMsg")
        or _text(body.get("error"))
        or _text(body.get("detail"))
        or getattr(response, "reason", "")
        or ""
    )
    served = _model_server_detail(body)
    if served is not None:
        code = served["code"]
        detail = _model_server_text(served)
    if code == auth.NO_VALID_SCOPE:
        wanted = re.search(r"\[([^\]]+)\]", detail)
        scopes = [s.strip() for s in wanted.group(1).split(",")] if wanted else []
        if len(scopes) == 1:
            need = f"the {scopes[0]} scope, and yours does not have it"
        elif scopes:
            need = f"one of the scopes {', '.join(scopes)}, and yours has none of them"
        else:
            need = "a scope that yours does not have"
        return (
            f"This command needs an API key with {need}. Add it under Account "
            "Settings > API keys, or run `hops setup --force` to create a key "
            "with every scope the CLI uses."
        )
    if code == _PROJECT_ROLE_FORBIDDEN:
        owner = _project_owner(ctx) if ctx is not None else None
        return "Only the project's Data owner can do this: ask " + (
            owner or "the project's Data owner"
        )
    if code in _QUOTA_LIMITS:
        server_text = body.get("usrMsg") or ""
        if code in _QUOTA_TEXT_FROM_SERVER and server_text:
            # Hopsworks' own text already names the project, the quota and the ask link.
            return (
                server_text
                if server_text.endswith((".", "!", "?"))
                else server_text + "."
            )
        return f"{_QUOTA_LIMITS[code]} {detail}".rstrip() + (
            "" if not detail or detail.endswith((".", "!", "?")) else "."
        )
    status = getattr(response, "status_code", None)
    where = f"HTTP {status}" + (f", error {code}" if code else "")
    hint = ""
    if status == 401:
        cfg = (ctx.obj or {}).get("config") if ctx is not None else None
        hint = _refused_key_hint(cfg)
    elif code == _TAG_SCHEMA_NOT_DEFINED:
        hint = (
            " This cluster has no such tag schema, and only a Hopsworks admin can "
            "define one; nothing was tagged."
        )
    if hint and not detail.endswith("."):
        detail += "."
    return f"Hopsworks refused the request ({where}): {detail}{hint}"


try:
    from hopsworks_common.version import __version__ as _VERSION
except Exception:  # noqa: BLE001 - version file may be absent during bootstrap
    _VERSION = "0.0.0+unknown"


def _json_eager_callback(
    _ctx: click.Context, _param: click.Parameter, value: bool
) -> bool:
    """Toggle JSON mode whenever ``--json`` is parsed, at any command level."""
    if value:
        output.set_json_mode(True)
    return value


def _verify_eager_callback(
    ctx: click.Context, _param: click.Parameter, value: bool | None
) -> bool | None:
    """Apply a ``--verify/--no-verify`` flag parsed at any command level.

    The root command resolves the config before subcommands parse, so a flag
    written after the subcommand (``hops sql ... --no-verify``) cannot reach
    :func:`config.load`. Instead it is applied here by overriding the
    already-resolved config that :mod:`hopsworks.cli.session` reads at login.
    ``None`` means neither flag was passed, so the resolved value stands.
    """
    if value is not None:
        cfg = ctx.ensure_object(dict).get("config")
        if cfg is not None:
            cfg.hostname_verification = value
            cfg.hostname_verification_explicit = True
    return value


def _inject_global_options(cmd: click.Command) -> None:
    """Recursively add the global ``--json`` and ``--verify/--no-verify`` flags.

    Click only honours a flag at the level it was declared on. The root ``cli``
    group already has both (so ``hops --json fg list`` works), but callers —
    especially LLM-driven tools that compose commands left-to-right — naturally
    write ``hops fg list --json`` or ``hops sql ... --no-verify``. Walking the
    loaded command's subtree on first dispatch and appending the flags to every
    node that does not already declare them makes both forms work without
    touching every command file. ``expose_value=False`` keeps the existing leaf
    callbacks (which take neither kwarg) source-compatible; the eager callbacks
    run before the leaf, flipping JSON mode and the resolved hostname-verification
    setting respectively.
    """
    # Click caches each command's help option the first time a context asks for
    # it, so a command invoked without the root's context would lose -h for good.
    cmd.context_settings.setdefault("help_option_names", _HELP_OPTION_NAMES)
    if not any("--json" in (getattr(p, "opts", None) or []) for p in cmd.params):
        cmd.params.append(
            click.Option(
                ["--json"],
                is_flag=True,
                expose_value=False,
                is_eager=True,
                callback=_json_eager_callback,
                help=_JSON_HELP,
            )
        )
    if not any("--verify" in (getattr(p, "opts", None) or []) for p in cmd.params):
        cmd.params.append(
            click.Option(
                ["--verify/--no-verify"],
                default=None,
                expose_value=False,
                is_eager=True,
                callback=_verify_eager_callback,
                help=_VERIFY_HELP,
            )
        )
    # ``LazyGroup`` does its own injection on demand — recursing into it would
    # force-load every subcommand and defeat the lazy import. Recurse only for
    # already-loaded ordinary groups.
    if isinstance(cmd, click.Group) and not isinstance(cmd, LazyGroup):
        for sub in cmd.commands.values():
            _inject_global_options(sub)


class LazyGroup(click.Group):
    """A Click ``Group`` that imports its subcommand modules on first use.

    Each entry in ``lazy_subcommands`` maps a name to ``"module.path:attr"``.
    The module is imported only when the user asks for that command (or its
    --help), keeping cold paths (``hops --help``, ``hops setup``) free of
    SDK / pandas / pyarrow import cost.

    Loaded commands have :func:`_inject_global_options` applied to them so the
    ``--json`` and ``--verify/--no-verify`` flags work at every nesting level —
    exactly the behaviour the eager pre-load used to provide.
    """

    def __init__(
        self,
        *args,
        lazy_subcommands: dict[str, str] | None = None,
        **kwargs,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.lazy_subcommands: dict[str, str] = dict(lazy_subcommands or {})

    def invoke(self, ctx: click.Context) -> Any:
        """Run the command tree, rewriting a REST failure into its reason.

        The SDK raises ``RestAPIError`` with the URL and raw body in its text.
        Left alone, click shows it as a traceback; embedded by a command into a
        ``ClickException`` message, the raw text is what the user reads. Both
        forms are rewritten so the output is the reason (most often a missing
        key scope) and the fix. Unrelated exceptions pass through untouched.

        Args:
            ctx: Click context for the root command.

        Returns:
            Whatever the invoked command returns.
        """
        try:
            return super().invoke(ctx)
        except click.ClickException as exc:
            # ``raise ... from None`` marks a cause the message already explains.
            cause = exc.__cause__
            if cause is None and not exc.__suppress_context__:
                cause = exc.__context__
            friendly = _explain_rest_error(cause, ctx)
            if friendly:
                raw = str(cause)
                exc.message = (
                    exc.message.replace(raw, friendly)
                    if raw in exc.message
                    else f"{exc.message} {friendly}"
                )
            exc.message = causes.with_cause(exc.message)
            raise
        except Exception as exc:  # noqa: BLE001 - narrowed by _explain_rest_error
            friendly = _explain_rest_error(exc, ctx)
            if friendly is None:
                raise
            raise click.ClickException(causes.with_cause(friendly)) from exc

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        """Rewrite deprecated command names before parsing, at the root only.

        Args:
            ctx: Click context.
            args: Arguments after the program name.

        Returns:
            The arguments Click still has to parse.
        """
        if ctx.parent is None:

            def subcommands(path: tuple[str, ...]) -> set[str]:
                group: Any = self
                for name in path:
                    group = group.get_command(ctx, name)
                return set(group.commands)

            args = deprecations.rewrite(args, subcommands)
        return super().parse_args(ctx, args)

    def resolve_command(
        self, ctx: click.Context, args: list[str]
    ) -> tuple[str | None, click.Command | None, list[str]]:
        """Name every top-level command when the first word is not one.

        A guessed name (`hops fs list`) then costs one call: the error line holds
        the right one. Click alone suggests only a close spelling.

        Args:
            ctx: Click context.
            args: The command name and its arguments.

        Returns:
            The command's name, the command and its arguments.

        Raises:
            click.UsageError: The name is no command; the message lists them.
        """
        try:
            return super().resolve_command(ctx, args)
        except click.UsageError as exc:
            if ctx.parent is None and args and self.get_command(ctx, args[0]) is None:
                names = [
                    n
                    for n in self.list_commands(ctx)
                    if not getattr(self.get_command(ctx, n), "hidden", True)
                ]
                exc.message = f"{exc.message} Commands: {', '.join(names)}."
            raise

    def list_commands(self, ctx: click.Context) -> Iterable[str]:
        return sorted({*self.commands.keys(), *self.lazy_subcommands.keys()})

    def get_command(self, ctx: click.Context, name: str) -> click.Command | None:
        if name in self.commands:
            return self.commands[name]
        target = self.lazy_subcommands.get(name)
        if target is None:
            return None
        module_path, _, attr = target.partition(":")
        module = importlib.import_module(module_path)
        cmd = getattr(module, attr)
        _inject_global_options(cmd)
        # Cache the loaded command so subsequent lookups (and Click's own
        # bookkeeping) reuse the same instance.
        self.commands[name] = cmd
        return cmd


@click.group(
    name="hops",
    cls=LazyGroup,
    lazy_subcommands=_LAZY_SUBCOMMANDS,
    help=(
        "Hopsworks CLI for humans and agents.\n\n"
        "Run `hops setup` to authenticate on a new machine.\n\n"
        "Run `hops COMMAND -h` for the commands and options of a group.\n\n"
        f"Docs: {scaffold.DOCS_URL}, also served to agents by the MCP "
        f"server {scaffold.DOCS_MCP_URL}."
    ),
    context_settings={"help_option_names": _HELP_OPTION_NAMES},
)
@click.version_option(_VERSION, "-v", "--version", prog_name="hops")
@click.option(
    "--host",
    "host_flag",
    type=auth.normalize_host,
    metavar="HOST",
    help="Hopsworks host URL (overrides config).",
)
@click.option(
    "--api-key",
    "api_key_flag",
    help="API key (overrides config); visible in shell history, prefer "
    "HOPSWORKS_API_KEY or --api-key-stdin.",
)
@click.option(
    "--api-key-stdin",
    "api_key_stdin",
    is_flag=True,
    help="Read the API key from the first line of stdin.",
)
@click.option("--project", "project_flag", help="Project name (overrides config).")
@click.option(
    "--verify/--no-verify",
    "verify_flag",
    default=None,
    help=_VERIFY_HELP,
)
@click.option("--json", "json_flag", is_flag=True, help=_JSON_HELP)
@click.pass_context
def cli(
    ctx: click.Context,
    host_flag: str | None,
    api_key_flag: str | None,
    api_key_stdin: bool,
    project_flag: str | None,
    verify_flag: bool | None,
    json_flag: bool,
) -> None:
    """Root `hops` command; child commands pull the resolved config via `ctx.obj`.

    \f
    Args:
        ctx: Click context; we stash the resolved `HopsConfig` on `ctx.obj`.
        host_flag: Value of `--host` if provided.
        api_key_flag: Value of `--api-key` if provided.
        api_key_stdin: When True, read the API key from stdin.
        project_flag: Value of `--project` if provided.
        verify_flag: True for `--verify`, False for `--no-verify`, None if neither was passed.
        json_flag: When True, every output helper switches to JSON mode.
    """
    # The SDK's package import already ran logging.basicConfig(level=INFO), so
    # its client/engine chatter ("Initializing external client", "Connection
    # closed") would print on every command; a CLI reports through output.*.
    logging.getLogger().setLevel(logging.WARNING)
    output.set_json_mode(json_flag)
    # A subcommand's own --json turns JSON mode on later, so this checks the mode per print.
    ctx.with_resource(output.sdk_prints_to_stderr())
    if api_key_stdin:
        if api_key_flag:
            raise click.UsageError("Pass --api-key or --api-key-stdin, not both.")
        api_key_flag = sys.stdin.readline().strip() or None
    ctx.ensure_object(dict)
    ctx.obj["config"] = config.load(
        flag_host=host_flag,
        flag_api_key=api_key_flag,
        flag_project=project_flag,
        flag_hostname_verification=verify_flag,
    )
    if api_key_stdin and api_key_flag:
        ctx.obj["config"].api_key_source = "--api-key-stdin"


def main() -> None:
    """Console-script entry point referenced by ``pyproject.toml``."""
    output.use_utf8_streams()
    # Off a terminal, a progress bar redraw is one more line in a log or an agent's context.
    if not sys.stdout.isatty():
        os.environ.setdefault("TQDM_DISABLE", "1")
    cli.main(prog_name="hops")


if __name__ == "__main__":  # pragma: no cover
    main()
