"""``hops app`` — Python app lifecycle.

Wraps the SDK's ``project.get_app_api()``: list, info, create, deploy, start, redeploy,
stop, delete, plus a convenience ``url`` that prints the public serving URL.
App scripts can either live in HopsFS or in a Git repository. File-backed
Streamlit apps use ``--path``; git-backed Streamlit apps use ``--git-url`` and
``--entrypoint-script``; custom apps use ``--entrypoint-command``. Use
``--app-base-path`` to mount the app at ``/`` or a subpath like ``/myapp``,
and ``--readiness-probe-path`` to override the readiness probe when needed.
Apps get the project's online feature store database by default (created on
demand at start, ``MYSQL_*`` env vars injected); pass ``--no-db-access`` to opt
out. When Trino is enabled, every app also gets the ``TRINO_*`` env vars for the
offline tables, independently of that flag.
App metadata can also carry monitoring config (``enabled`` plus optional
``routes`` with ``path`` and ``matchType``), and ``hops app info`` prints the
monitoring state and route list when it is present. Legacy apps that still
depend on ``APP_BASE_URL_PATH`` should be migrated to ``Root routing`` in the
app settings UI once the app code no longer needs the legacy prefix behavior.
"""

from __future__ import annotations

import contextlib
import inspect
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import click
from hopsworks.cli import output, session, waits
from hopsworks.cli.commands import env as env_commands
from hopsworks_common.core.app_api import AppApi


if TYPE_CHECKING:
    from collections.abc import Iterator


@click.group("app")
def app_group() -> None:
    """Apps: Python web apps served by the cluster."""


@app_group.command("list")
@click.pass_context
def app_list(ctx: click.Context) -> None:
    """List every app in the active project.

    \f
    Args:
        ctx: Click context.
    """
    apps = _get_app_api(ctx)
    try:
        items = apps.get_apps()
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not list apps: {exc}") from exc

    rows = []
    for a in items or []:
        rows.append(
            [
                a.job_id,
                getattr(a, "name", "?"),
                getattr(a, "state", "-"),
                "yes" if getattr(a, "serving", False) else "no",
                getattr(a, "environment_name", None) or "-",
            ]
        )
    output.print_table(["ID", "NAME", "STATE", "SERVING", "ENVIRONMENT"], rows)


@app_group.command("info")
@click.argument("name")
@click.pass_context
def app_info(ctx: click.Context, name: str) -> None:
    """Show details for a single app.

    \f
    Args:
        ctx: Click context.
        name: App name.
    """
    a = _get_app(ctx, name)
    if output.JSON_MODE:
        output.print_json(_app_to_dict(a))
        return

    rows = [
        ["ID", a.job_id],
        ["Name", getattr(a, "name", "?")],
        ["Type", getattr(a, "app_kind", "-")],
        ["Source", _app_source(a)],
        ["State", getattr(a, "state", "-")],
        ["Serving", "yes" if getattr(a, "serving", False) else "no"],
        ["Environment", getattr(a, "environment_name", None) or "-"],
        ["Memory (MB)", getattr(a, "memory_requested", None) or "-"],
        ["Cores", getattr(a, "cpu_requested", None) or "-"],
        ["Path", getattr(a, "app_path", None) or "-"],
        ["Port", getattr(a, "app_port", None) or "-"],
        ["Git URL", getattr(a, "git_url", None) or "-"],
        ["Git provider", getattr(a, "git_provider", None) or "-"],
        [
            "Git branch",
            getattr(a, "git_branch", None) or getattr(a, "latest_branch", None) or "-",
        ],
        ["Auto-redeploy", _auto_redeploy_text(a)],
        ["Latest commit", getattr(a, "latest_commit", None) or "-"],
        ["Entrypoint script", getattr(a, "entrypoint_script", None) or "-"],
        ["Entrypoint", getattr(a, "entrypoint_command", None) or "-"],
        ["App base path", getattr(a, "app_base_path", None) or "-"],
        ["Routing", _routing_text(a)],
        ["Readiness", getattr(a, "readiness_probe_path", None) or "Default"],
        ["Database access", "Yes" if getattr(a, "db_access", True) else "No"],
        ["Scale to zero when idle", _idle_text(a)],
        ["Monitoring", _monitoring_state_text(a)],
        ["Monitoring routes", _monitoring_routes_text(a)],
        ["Description", getattr(a, "description", None) or "-"],
        ["URL", getattr(a, "app_url", None) or "-"],
        ["Public link", "on" if getattr(a, "public_access", False) else "off"],
        ["Draft", _draft_text(a) or "-"],
    ]
    output.print_table(["FIELD", "VALUE"], rows)


# `hops app status` is what agents type first; it answers as `info`, with the same options.
app_group.add_command(
    click.Command(
        "status",
        params=list(app_info.params),
        callback=app_info.callback,
        help=app_info.help,
        hidden=True,
    )
)


@app_group.command("url")
@click.argument("name")
@click.pass_context
def app_url(ctx: click.Context, name: str) -> None:
    """Print the public serving URL of a running app.

    Exits non-zero with a clear message when the app is not serving yet,
    so this composes cleanly in shell pipelines.

    \f
    Args:
        ctx: Click context.
        name: App name.
    """
    a = _get_app(ctx, name)
    url = getattr(a, "app_url", None)
    if not url:
        raise click.ClickException(
            f"App '{name}' has no URL yet (state={getattr(a, 'state', '-')}, "
            f"serving={getattr(a, 'serving', False)})."
        )
    if output.JSON_MODE:
        output.print_json({"url": url})
    else:
        click.echo(url)


@app_group.command("logs")
@click.argument("name")
@click.option(
    "--stream",
    type=click.Choice(["stdout", "stderr", "both"]),
    default="both",
    show_default=True,
    help="Which stream to print.",
)
@click.pass_context
def app_logs(ctx: click.Context, name: str, stream: str) -> None:
    """Print stdout/stderr logs for the app's latest execution.

    Reads the execution's log file, which the backend writes only when the
    execution stops. While the app is still running that file does not exist,
    and the backend rejects the request. A long-running Streamlit app is the
    case where you most want logs, so this points at the live logs in the
    Hopsworks UI instead of failing with an opaque error.

    \f
    Args:
        ctx: Click context.
        name: App name.
        stream: Which stream(s) to print: `stdout`, `stderr`, or `both`.
    """
    a = _get_app(ctx, name)

    if _app_is_running(a):
        _report_running(name, a)
        return

    try:
        logs = a.get_logs()
    except Exception as exc:  # noqa: BLE001
        # Race: the app was running when the backend checked. The log file is
        # written only on stop, so give the live-logs guidance, not a raw 400.
        if _is_still_running_error(exc):
            _report_running(name, a)
            return
        raise click.ClickException(
            f"Could not read logs for app '{name}': {exc}"
        ) from exc

    if output.JSON_MODE:
        output.print_json(logs if stream == "both" else {stream: logs.get(stream, "")})
        return

    if stream in ("stdout", "both"):
        click.echo("=== stdout ===")
        click.echo(logs.get("stdout") or "(empty)")
    if stream in ("stderr", "both"):
        click.echo("=== stderr ===")
        click.echo(logs.get("stderr") or "(empty)")


# Execution states in which the log file is not written yet, so the
# execution-log endpoint returns a "still running" error (RESTCode 130010).
_RUNNING_APP_STATES = frozenset(
    {
        "NEW",
        "NEW_SAVING",
        "SUBMITTED",
        "ACCEPTED",
        "RUNNING",
        "INITIALIZING",
        "STARTING_APP_MASTER",
        "AGGREGATING_LOGS",
        "DEPLOYING",
        # Scaled to zero: the execution goes on with no pod, so the backend refuses a second start.
        "IDLE",
    }
)


def _app_is_running(a: Any) -> bool:
    """Whether the app's execution has not reached a final state."""
    if getattr(a, "serving", False):
        return True
    return (getattr(a, "state", None) or "").upper() in _RUNNING_APP_STATES


def _is_still_running_error(exc: Exception) -> bool:
    """Whether ``exc`` is the backend's "execution still running" rejection."""
    text = str(exc).lower()
    return (
        "130010" in text
        or "still running" in text
        or "execution state is invalid" in text
    )


def _report_running(name: str, a: Any) -> None:
    """Explain that file logs wait for stop, and link the UI live logs."""
    url = a.get_url()
    msg = (
        f"App '{name}' is still running; its execution log file is written "
        f"only after it stops. View live logs in the Hopsworks UI: {url}"
    )
    if output.JSON_MODE:
        output.print_json({"running": True, "message": msg, "url": url})
        return
    click.echo(msg)


@app_group.command("create")
@click.argument("name")
@click.option(
    "--path",
    "app_path",
    help=(
        "HopsFS path to the app file (required for Streamlit apps; optional "
        "for custom apps)."
    ),
)
@click.option(
    "--app-kind",
    type=click.Choice(
        ["STREAMLIT", "FLASK", "GRADIO", "NODEJS", "CUSTOM"], case_sensitive=False
    ),
    default="CUSTOM",
    show_default=True,
    help="App type to create.",
)
@click.option(
    "--entrypoint-command",
    default=None,
    help="Startup command for custom apps.",
)
@click.option(
    "--app-port",
    type=int,
    default=None,
    help="Port the app listens on, for every kind but STREAMLIT.",
)
@click.option(
    "--git-url",
    default=None,
    help="Git repository URL to clone on every app start.",
)
@click.option(
    "--git-provider",
    type=click.Choice(["GitHub", "GitLab", "BitBucket"], case_sensitive=False),
    default=None,
    help="Git provider for git-backed apps.",
)
@click.option(
    "--git-branch",
    default=None,
    help="Optional Git branch to clone.",
)
@click.option(
    "--git-auto-redeploy",
    is_flag=True,
    default=False,
    help="Roll the app to the branch HEAD whenever a new commit is pushed.",
)
@click.option(
    "--entrypoint-script",
    default=None,
    help="App file relative to the repository root, for Git repository apps of every kind but CUSTOM.",
)
@click.option(
    "--app-base-path",
    default=None,
    help="Public mount path for the app, for example / or /myapp.",
)
@click.option(
    "--readiness-probe-path",
    default=None,
    help="Optional readiness probe path override.",
)
@click.option(
    "--db-access/--no-db-access",
    default=True,
    show_default=True,
    help=(
        "Give the app access to the project's online feature store database: "
        "create it on demand at start and inject the MYSQL_* env vars. Trino access "
        "to the offline tables (TRINO_*) does not depend on this flag."
    ),
)
@click.option(
    "--idle-scale-to-zero/--no-idle-scale-to-zero",
    default=None,
    help=(
        "Scale the app to zero when idle: the pod goes away after a quiet period and "
        "comes back on the next request. On by default wherever the cluster has KEDA; "
        "--no-idle-scale-to-zero keeps the app always on."
    ),
)
@click.option(
    "--idle-cooldown-seconds",
    type=int,
    default=None,
    help="Seconds without a request before an idle app scales to zero (cluster default: 21600, six hours). Turns the option on.",
)
@click.option(
    "--cold-start-timeout-seconds",
    type=int,
    default=None,
    help="Seconds the first request waits for an idle app to wake (backend default and ceiling: the cluster's). Turns the option on.",
)
@click.option(
    "--description",
    default=None,
    help="Optional app description.",
)
@click.option(
    "--env",
    "environment",
    default="python-app-pipeline",
    show_default=True,
    help="Python environment name backing the app.",
)
@click.option(
    "--memory",
    type=int,
    default=None,
    help="Memory in MB. Unset means the cluster default.",
)
@click.option(
    "--cores",
    type=float,
    default=None,
    help="CPU cores. Unset means the cluster default.",
)
@click.option(
    "--start",
    is_flag=True,
    help="Start the app immediately after creation (blocks until serving).",
)
@click.pass_context
def app_create(
    ctx: click.Context,
    name: str,
    app_path: str | None,
    app_kind: str,
    entrypoint_command: str | None,
    app_port: int | None,
    git_url: str | None,
    git_provider: str | None,
    git_branch: str | None,
    git_auto_redeploy: bool,
    entrypoint_script: str | None,
    app_base_path: str | None,
    readiness_probe_path: str | None,
    db_access: bool,
    idle_scale_to_zero: bool | None,
    idle_cooldown_seconds: int | None,
    cold_start_timeout_seconds: int | None,
    description: str | None,
    environment: str,
    memory: int | None,
    cores: float | None,
    start: bool,
) -> None:
    """Create a new app.

    Monitoring is enabled by default in the backend. Route filters are optional
    and narrow the traffic counted by Envoy.

    \f
    Args:
        ctx: Click context.
        name: App name.
        app_path: HopsFS path to the app script.
        app_kind: App type.
        entrypoint_command: Startup command for custom apps.
        app_port: Port the app listens on, for every kind but Streamlit.
        git_url: Git repository URL for git-backed apps.
        git_provider: Git provider for git-backed apps.
        git_branch: Optional Git branch.
        git_auto_redeploy: Roll the app to the branch HEAD on new commits.
        entrypoint_script: App file relative to the repository root, for git apps of every kind but custom.
        app_base_path: Public mount path for the app.
        readiness_probe_path: Optional readiness probe path override.
        db_access: Whether the app gets the project's online feature store
            database (MYSQL_*). Trino access (TRINO_*) does not depend on it.
        idle_scale_to_zero: Scale the app to zero when idle and wake it on the next request;
            None leaves the choice to the cluster (on wherever it has KEDA).
        idle_cooldown_seconds: Quiet seconds before an idle app scales to zero.
        cold_start_timeout_seconds: Seconds the first request waits for the app to wake.
        description: Optional app description.
        environment: Python environment name.
        memory: Memory in MB; None leaves the choice to the cluster.
        cores: CPU cores; None leaves the choice to the cluster.
        start: When True, start the app and wait for serving.
    """
    app_kind = app_kind.upper()
    git_repo_app = bool(git_url)
    # Every kind but CUSTOM is launched from its app file with a command the backend generates.
    if app_kind != "CUSTOM":
        label = app_kind.capitalize() if app_kind != "NODEJS" else "Node.js"
        if entrypoint_command:
            raise click.UsageError(f"{label} apps do not accept --entrypoint-command.")
        if git_repo_app:
            if not git_provider:
                raise click.UsageError(
                    f"{label} Git repository apps require --git-provider."
                )
            if not entrypoint_script:
                raise click.UsageError(
                    f"{label} Git repository apps require --entrypoint-script."
                )
        elif not app_path:
            raise click.UsageError(f"{label} apps require --path.")
        elif entrypoint_script:
            raise click.UsageError(
                "--entrypoint-script is only supported for Git repository apps."
            )
    else:
        if not entrypoint_command:
            raise click.UsageError("Custom apps require --entrypoint-command.")
        if git_repo_app and not git_provider:
            raise click.UsageError("Git repository apps require --git-provider.")
        if entrypoint_script:
            raise click.UsageError(
                "--entrypoint-script is only supported for Git repository apps of the other kinds."
            )

    apps = _get_app_api(ctx)
    create_kwargs: dict[str, Any] = {
        "name": name,
        "app_kind": app_kind,
        "environment": environment,
    }
    if memory is not None:
        create_kwargs["memory"] = memory
    if cores is not None:
        create_kwargs["cores"] = cores
    if description is not None:
        create_kwargs["description"] = description
    if app_path is not None:
        create_kwargs["app_path"] = app_path
    if entrypoint_command is not None:
        create_kwargs["entrypoint_command"] = entrypoint_command
    if app_port is not None:
        create_kwargs["app_port"] = app_port
    if git_url is not None:
        create_kwargs["git_url"] = git_url
    if git_provider is not None:
        create_kwargs["git_provider"] = git_provider
    if git_branch is not None:
        create_kwargs["git_branch"] = git_branch
    if git_auto_redeploy:
        create_kwargs["git_auto_redeploy"] = True
    if entrypoint_script is not None:
        create_kwargs["entrypoint_script"] = entrypoint_script
    if app_base_path is not None:
        create_kwargs["app_base_path"] = app_base_path
    if readiness_probe_path is not None:
        create_kwargs["readiness_probe_path"] = readiness_probe_path
    if not db_access:
        create_kwargs["db_access"] = False
    has_idle_timeouts = (
        idle_cooldown_seconds is not None or cold_start_timeout_seconds is not None
    )
    if idle_scale_to_zero is False and has_idle_timeouts:
        raise click.UsageError(
            "--idle-cooldown-seconds and --cold-start-timeout-seconds cannot go with --no-idle-scale-to-zero."
        )
    if idle_scale_to_zero is not None:
        create_kwargs["idle_scale_to_zero"] = idle_scale_to_zero
    if idle_cooldown_seconds is not None:
        create_kwargs["idle_cooldown_seconds"] = idle_cooldown_seconds
    if cold_start_timeout_seconds is not None:
        create_kwargs["cold_start_timeout_seconds"] = cold_start_timeout_seconds
    create_kwargs = _accepted_kwargs(apps.create_app, create_kwargs)
    try:
        a = apps.create_app(**create_kwargs)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not create app: {exc}") from exc

    output.success("✓ Created app %s", getattr(a, "name", name))
    if start:
        _start(a)


@app_group.command("start")
@click.argument("name")
@click.option(
    "--wait/--no-wait",
    default=True,
    show_default=True,
    help="Wait until the app is serving.",
)
@click.pass_context
def app_start(ctx: click.Context, name: str, wait: bool) -> None:
    """Start an app.

    Blocks until the app is `serving` unless `--no-wait` is set.

    \f
    Args:
        ctx: Click context.
        name: App name.
        wait: Whether to wait until the app is serving.
    """
    a = _get_app(ctx, name)
    _start(a, await_serving=wait)


@app_group.command("redeploy")
@click.argument("name")
@click.option(
    "--wait/--no-wait",
    default=True,
    show_default=True,
    help="Wait until the app is serving.",
)
@click.pass_context
def app_redeploy(ctx: click.Context, name: str, wait: bool) -> None:
    """Redeploy a running app.

    Blocks until the app is `serving` unless `--no-wait` is set.

    \f
    Args:
        ctx: Click context.
        name: App name.
        wait: Whether to wait until the app is serving.
    """
    a = _get_app(ctx, name)
    _redeploy(a, await_serving=wait)


_DEPLOY_BASE_ENV = "python-agent-pipeline"
_DEPLOY_REQUIREMENTS = "app-requirements.txt"
# Next to the app's files: the environment the requirements last went into, then their text.
# A dotfile, so the upload of the app's files never overwrites it.
_DEPLOY_INSTALLED = ".app-requirements.installed"
_DEPLOY_PACKAGE = "package.json"
_DEPLOY_LOCKFILE = "package-lock.json"
_DEPLOY_PACKAGE_INSTALLED = ".app-package.installed"
_DEPLOY_PORT = 8080
# The backend marks an app serving on its own monitor pass; a short poll adds little on top.
_POLL_SECONDS = 0.5
# A Hopsable sandbox's HopsFS mount: one copy through it replaces a REST call per file.
_MOUNT_STATUS = "/run/hopsfs/status.json"


@app_group.command("deploy")
@click.argument("name")
@click.argument(
    "local_dir", type=click.Path(exists=True, file_okay=False, dir_okay=True)
)
@click.option(
    "--env",
    "environment",
    default=None,
    help=(
        f"Environment of the app. Default: <name>-app-env cloned from "
        f"{_DEPLOY_BASE_ENV} when LOCAL_DIR has {_DEPLOY_REQUIREMENTS} or "
        f"{_DEPLOY_PACKAGE} dependencies, else {_DEPLOY_BASE_ENV}. Your own copy <name>-app-env-<user> instead "
        f"when only the creator of <name>-app-env or a Data owner can change it."
    ),
)
@click.option(
    "--timeout",
    type=int,
    default=600,
    show_default=True,
    help="Seconds to wait for the app to serve the new files.",
)
@click.option(
    "--check",
    "check_path",
    default=None,
    help="A route to fetch through the Hopsworks proxy once the app serves (api/top); a non-2xx answer, "
    "or an HTML page for an api/ route, fails the deploy. A 502 or 503 is asked again for up to 60 seconds.",
)
@click.option(
    "--description",
    default=None,
    help="App description, set when the app is created; an existing app keeps its own.",
)
@click.option(
    "--replace",
    is_flag=True,
    help="Change an existing app's kind (Python or Node.js), entry file or environment to LOCAL_DIR's "
    "in place: the app, its URL, its tables and its public link stay. Without it such a deploy is refused. "
    "A name with no app is created as without it.",
)
@click.pass_context
def app_deploy(
    ctx: click.Context,
    name: str,
    local_dir: str,
    environment: str | None,
    timeout: int,
    check_path: str | None,
    description: str | None,
    replace: bool,
) -> None:
    """Create or update an app from a local directory.

    Uploads LOCAL_DIR to `Resources/apps/<name>/` (overwriting, skipping
    dotfiles, `__pycache__` and a Node app's `node_modules`), prepares the
    environment, creates the app or redeploys it, and waits until the new
    execution serves. `app.py` runs as a custom app; without one, a
    package.json whose `main` names the server runs as a Node.js app, its
    `dependencies` installed into the environment at package-lock.json's
    versions. Both serve on port 8080, readiness on `/health`. Prints the URL
    on the last line; with `--json`, the app and every file's sha256.

    \f
    Args:
        ctx: Click context.
        name: App name.
        local_dir: Directory holding `app.py`, or a Node app's package.json.
        environment: Environment; derived from LOCAL_DIR when None.
        timeout: Seconds to wait for serving.
        check_path: A route to fetch through the proxy after serving.
        description: App description for a new app.
        replace: Change an existing app's kind, entry file or environment in place.
    """
    import hashlib
    import os
    from pathlib import Path

    from hopsworks.cli.commands.files import makedirs

    if name.isdigit():
        # Hopsworks keeps per-app markers under Resources/apps/<job id>/.
        raise click.ClickException(
            f"App name '{name}' is all digits: pick a name with a letter."
        )
    chat = _chat_folder(local_dir)
    if chat:
        kind, entry = "CUSTOM", _chat_entry(local_dir)
        if environment is not None:
            raise click.UsageError(
                f"{local_dir} is a chat app: it runs on the chat app's own environment, so --env does not apply."
            )
    else:
        kind, entry = _app_entry(local_dir)
    node = chat or kind == "NODEJS"
    files = _deploy_files(local_dir, node)
    wanted = None if chat else _wanted(local_dir, node)
    project = session.get_project(ctx)
    has_requirements = wanted is not None
    if environment is None and has_requirements:
        waited = ctx.with_resource(_env_lock(project.name, name, _PREPARE_WAIT_SECONDS))
        if waited is None:
            raise click.ClickException(
                f"A prepare-env or deploy of app '{name}' still holds its environment "
                f"after {_PREPARE_WAIT_SECONDS} s: run this deploy again."
            )
        if waited >= 1:
            output.info("Waited %d s for the environment of app %s.", waited, name)
    (
        remote_dir,
        app_path,
        env_name,
        own_env,
        copy,
        dataset_api,
        installed,
        apps,
        existing,
    ) = _deploy_target(
        project, name, environment, has_requirements, kind, entry, chat, replace
    )

    mountpoint = _project_mount(project)
    unchanged = 0
    try:
        if mountpoint:
            from hopsworks_common.client.base import _drain_mount

            for relative in sorted({os.path.dirname(f) for f in files}):
                os.makedirs(
                    os.path.join(mountpoint, remote_dir, relative), exist_ok=True
                )
            unchanged = _copy_changed(
                files, local_dir, os.path.join(mountpoint, remote_dir)
            )
            # Create or redeploy must read every file on HopsFS, not still staged in the mount.
            _drain_mount()
        else:
            for relative in sorted({os.path.dirname(f) for f in files}):
                makedirs(dataset_api, f"{remote_dir}/{relative}".rstrip("/"))
            for relative in files:
                parent = f"{remote_dir}/{os.path.dirname(relative)}".rstrip("/")
                dataset_api.upload(
                    local_path=os.path.join(local_dir, relative),
                    upload_path=parent,
                    overwrite=True,
                )
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not upload app '{name}' to {remote_dir}: {exc}"
        ) from exc
    if unchanged:
        output.success(
            "✓ Uploaded %d files to %s (%d unchanged)",
            len(files) - unchanged,
            remote_dir,
            unchanged,
        )
    else:
        output.success("✓ Uploaded %d files to %s", len(files), remote_dir)

    if own_env:
        used = _deploy_environment(
            project.get_environment_api(),
            env_name,
            _installer(project, remote_dir, node, wanted),
            installed != (env_name, wanted),
            copy,
            None if node else wanted,
            name,
            _what(node),
        )
        # Always written: it is part of what the app's files hash covers.
        _write_installed(dataset_api, remote_dir, f"{used}\n{wanted}", node)
        if existing is not None and existing.environment_name != used and not replace:
            raise click.ClickException(
                _shared_env_message(name, existing.environment_name, used, node)
            )
        env_name = used

    if (
        existing is not None
        and description
        and description != getattr(existing, "description", None)
    ):
        output.warn(
            "App %s keeps its description; --description applies when the app is created.",
            name,
        )
    contents = _app_contents(
        local_dir, files, node, f"{env_name}\n{wanted}" if own_env else None
    )
    try:
        _prune(dataset_api, remote_dir, set(contents))
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not clear old files from {remote_dir}: {exc}"
        ) from exc
    files_sha256 = _tree_sha256(contents)
    # A chat app with no folder yet runs the image's default app: not a move.
    moving = (
        existing is not None
        and bool(getattr(existing, "app_path", None))
        and not existing.app_path.endswith(f"{remote_dir}/{entry}")
    )
    previous = None
    try:
        if existing is not None:
            replaced = (
                _replaced(existing, kind, env_name) if replace and not chat else {}
            )
            # Another entry file in the same folder is a change of the app, not a move.
            changes = _changes(existing, replaced, env_name) + (
                [f"file {existing.app_path.rsplit('/', 1)[-1]} to {entry}"]
                if replace and moving and f"{remote_dir}/" in existing.app_path
                else []
            )
            try:
                apps._set_app_files(
                    name,
                    app_path,
                    files_sha256,
                    **({"replace": replaced} if replaced else {}),
                )
            except Exception as exc:  # noqa: BLE001
                if not changes:
                    raise
                said = ", ".join(changes)
                # Only an answer from Hopsworks shows the write did not land.
                if getattr(exc, "response", None) is not None:
                    outcome = (
                        f"Hopsworks refused the new settings of app '{name}' ({said}): {exc}. "
                        f"The app keeps its settings, and {remote_dir} now holds the new files: "
                        "deploy the app's earlier folder again to put its files back."
                    )
                else:
                    outcome = (
                        f"The new settings of app '{name}' ({said}) may not have been written: {exc}. "
                        f"`hops app info {name}` shows what it runs, and {remote_dir} now holds "
                        "the new files: run this deploy again, or deploy the app's earlier folder "
                        "to put its files back."
                    )
                raise click.ClickException(outcome) from exc
            if changes:
                output.success(
                    "✓ Changed app %s in place: %s", name, ", ".join(changes)
                )
            elif moving:
                output.success("✓ Moved app %s to %s", name, remote_dir)
        if existing is None:
            a = apps.create_app(
                **_accepted_kwargs(
                    apps.create_app,
                    {
                        "name": name,
                        "app_kind": kind,
                        "app_path": app_path,
                        **({} if node else {"entrypoint_command": "python app.py"}),
                        "app_port": _DEPLOY_PORT,
                        "readiness_probe_path": "/health",
                        "environment": env_name,
                        **({"description": description} if description else {}),
                    },
                )
            )
            apps._set_app_files(name, app_path, files_sha256)
            output.success("✓ Created app %s", name)
            with output.sdk_quiet():
                a.run(await_serving=False)
        elif _app_is_running(existing):
            previous = getattr(existing, "execution_id", None)
            with output.sdk_quiet():
                existing.redeploy(await_serving=False)
        else:
            previous = getattr(existing, "execution_id", None)
            with output.sdk_quiet():
                existing.run(await_serving=False)
    except click.ClickException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not start app '{name}': {exc}") from exc

    a = _await_new_execution(
        name,
        previous,
        timeout,
        "deploy",
        f"Read `hops app logs {name}`, or raise --timeout.",
    )
    url = _url_of(a)
    output.success("✓ App %s serves the new files", name)
    if check_path is not None:
        _check_route(project, name, url, check_path)
    if output.JSON_MODE:
        output.print_json(
            {
                "name": name,
                "url": url,
                "state": a.get("state"),
                "environment": env_name,
                "source": remote_dir,
                "files_sha256": files_sha256,
                "files": [
                    {
                        "path": relative,
                        "sha256": hashlib.sha256(
                            Path(local_dir, relative).read_bytes()
                        ).hexdigest(),
                    }
                    for relative in files
                ],
            }
        )
    else:
        click.echo(url)


@app_group.command("draft")
@click.argument("name")
@click.argument(
    "local_dir",
    required=False,
    type=click.Path(exists=True, file_okay=False, dir_okay=True),
)
@click.option(
    "--env",
    "environment",
    default=None,
    help="The --env the app is deployed with, when it is: the hash then leaves out the app's own environment record.",
)
@click.option(
    "--clear", is_flag=True, help="Clear the app's draft instead of recording one."
)
@click.pass_context
def app_draft(
    ctx: click.Context,
    name: str,
    local_dir: str | None,
    environment: str | None,
    clear: bool,
) -> None:
    """Record unpublished changes to an app from its folder.

    Sends the hash `hops app deploy` would record for LOCAL_DIR. Until a deploy
    of the same files, `hops app info` shows "Changes not published". Prints
    "<name> is up to date" when the folder equals the deployed files. Only the
    app's creator or a Data owner can record a draft.

    \f
    Args:
        ctx: Click context.
        name: App name.
        local_dir: The app's folder as edited; not with --clear.
        environment: The app's --env at deploy, if any.
        clear: Clear the draft.
    """
    if clear == (local_dir is not None):
        raise click.UsageError("Pass LOCAL_DIR, or --clear alone.")
    a = _get_app(ctx, name)
    files_sha256 = None if clear else _folder_sha256(local_dir, a, environment)
    try:
        a = a.set_draft(files_sha256)
    except Exception as exc:  # noqa: BLE001
        if getattr(getattr(exc, "response", None), "status_code", None) == 403:
            raise click.ClickException(
                f"Only the creator of app '{name}' or a Data owner can record its draft."
            ) from exc
        raise click.ClickException(
            f"Could not record the draft of app '{name}': {exc}"
        ) from exc
    up_to_date = files_sha256 is not None and files_sha256 == getattr(
        a, "app_files_sha256", None
    )
    if output.JSON_MODE:
        output.print_json(
            {
                "name": name,
                "files_sha256": files_sha256,
                "app_files_sha256": getattr(a, "app_files_sha256", None),
                "update_available": bool(getattr(a, "update_available", False)),
                "draft_at": _epoch_ms_text(getattr(a, "draft_at", None)),
            }
        )
    elif clear:
        click.echo(f"Draft of {name} cleared")
    elif up_to_date:
        click.echo(f"{name} is up to date")
    else:
        click.echo(f"Draft of {name} recorded: changes not published")


@app_group.command("chat-template")
@click.argument("local_dir", type=click.Path(file_okay=False, dir_okay=True))
def app_chat_template(local_dir: str) -> None:
    """Write a chat app's template into an empty folder.

    LOCAL_DIR is new or empty. The folder is an agent's chat app on `@hopsworks/agent-chat`: `server.mjs`,
    the page in `web/`, and `AGENTS.md` for whoever changes it. The package's
    README and CHANGELOG go in `.hopsworks/agent-chat/` for reference; the deploy
    skips that folder. Change the page, then `hops app deploy <chat app> LOCAL_DIR`.

    \f
    Args:
        local_dir: The folder to write.
    """
    import os
    import shutil

    if os.path.exists(local_dir) and (
        not os.path.isdir(local_dir) or os.listdir(local_dir)
    ):
        raise click.UsageError(f"{local_dir} is not an empty folder.")
    template = _CHAT_REFERENCES / "chat_template"
    for source in sorted(template.rglob("*")):
        if not source.is_file():
            continue
        relative = source.relative_to(template)
        # npm and wheels drop a packed .gitignore, so the template's is "gitignore"
        target = Path(
            local_dir,
            relative.parent,
            ".gitignore" if relative.name == "gitignore" else relative.name,
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    reference = Path(local_dir, ".hopsworks", "agent-chat")
    reference.mkdir(parents=True, exist_ok=True)
    for name in ("README.md", "CHANGELOG.md"):
        shutil.copyfile(_CHAT_REFERENCES / "agent-chat" / name, reference / name)
    output.success("✓ Wrote the chat app template to %s", local_dir)
    click.echo(local_dir)


def _deploy_target(
    project: Any,
    name: str,
    environment: str | None,
    has_requirements: bool,
    kind: str,
    entry: str,
    chat: bool = False,
    replace: bool = False,
) -> tuple[str, str, str, bool, str, Any, tuple[str, str] | None, Any, Any]:
    """Where `hops app deploy` puts the app and the environment it runs in; prepare-env resolves through here too."""
    username = env_commands.current_username()
    # In Resources every member can read the app, so any member can start it; the
    # backend runs only files its creator owns.
    remote_dir = f"Resources/apps/{name}"
    home_dir = f"Users/{username}/apps/{name}"
    app_path = f"/Projects/{project.backing_name}/{remote_dir}/{entry}"
    env_name = environment or (
        f"{name}-app-env" if has_requirements else _DEPLOY_BASE_ENV
    )
    own_env = environment is None and has_requirements
    copy = env_commands.copy_name(env_name, username)
    dataset_api = project.get_dataset_api()
    apps = project.get_app_api()
    try:
        existing = apps.get_app(name)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not find app '{name}': {exc}") from exc
    is_chat_app = bool(getattr(existing, "agent_chat_app", False))
    if chat != is_chat_app:
        if chat:
            raise click.ClickException(
                f"{_DEPLOY_PACKAGE} names a chat app, and '{name}' is not an agent's chat app. "
                "Deploy it with `hops app deploy <chat app> <dir>`, the name `agent.chat_app()` returns, "
                "or create one first with `agent.create_chat_app()`."
            )
        raise click.ClickException(
            f"App '{name}' is an agent's chat app. Start its folder with `hops app chat-template <dir>`, "
            f"then deploy that folder to it."
        )
    if chat:
        # A chat app keeps the kind, entrypoint and environment Hopsworks gave it; the deploy
        # sets only the folder it runs and that folder's hash.
        return (
            remote_dir,
            app_path,
            existing.environment_name,
            False,
            copy,
            dataset_api,
            None,
            apps,
            existing,
        )
    # An app deployed to its creator's home moves to Resources at this deploy;
    # its install record is read where it was.
    moving = existing is not None and (
        getattr(existing, "app_path", None) or ""
    ).endswith(f"{home_dir}/{entry}")
    installed_remote = (
        f"{home_dir if moving else remote_dir}/{_installed_file(kind == 'NODEJS')}"
    )
    installed = None
    if own_env:
        try:
            record = _remote_text(dataset_api, installed_remote)
        except Exception as exc:  # noqa: BLE001
            raise click.ClickException(
                f"Could not read {installed_remote}: {exc}"
            ) from exc
        if record is not None:
            installed_env, _, installed_text = record.partition("\n")
            installed = (installed_env, installed_text)
    # The copy is this user's app environment once the app runs on it or an
    # install into it finished.
    if own_env and copy in (
        getattr(existing, "environment_name", None),
        installed and installed[0],
    ):
        env_name = copy
    if existing is not None:
        # A deploy changes an app's kind, file or environment only when asked to (--replace):
        # without it a mismatch would replace what the name serves.
        existing_kind = (getattr(existing, "app_kind", None) or "CUSTOM").upper()
        label = AppApi.APP_KIND_LABELS.get(existing_kind, existing_kind)
        current_env = getattr(existing, "environment_name", None)
        other_file = (existing_kind == "NODEJS") != (kind == "NODEJS") or not (
            moving
            or (getattr(existing, "app_path", None) or "").endswith(
                f"{remote_dir}/{entry}"
            )
        )
        # An app on the shared environment is told where its requirements went, by the deploy.
        other_env = current_env not in (
            env_name,
            f"{name}-app-env" if own_env else env_name,
        )
        differs = " and ".join(
            (
                [f"is a {label} app running {existing.app_path}, not {app_path}"]
                if other_file
                else []
            )
            + (
                [f"runs in environment '{current_env}', not '{env_name}'"]
                if other_env
                else []
            )
        )
        if other_file and getattr(existing, "git_url", None):
            raise click.ClickException(
                f"App '{name}' {differs}. It runs from a Git repository, which a deploy "
                f"from a folder does not replace: pick another name. {_DELETE_COSTS}"
            )
        # --replace changes every difference named here, so the refusal names them all.
        if other_file and not replace:
            raise click.ClickException(
                f"App '{name}' {differs}. To change it in place, run this deploy again with "
                "--replace (ask the user first): the app, its URL, its tables and its public link stay"
                + (
                    f"; add --env {current_env} to keep its environment"
                    if other_env
                    else ""
                )
                + f". Or pick another name. {_DELETE_COSTS}"
            )
        if other_env and not replace:
            raise click.ClickException(
                f"App '{name}' {differs}. Pass --env {current_env} to keep it, or "
                f"--replace to move the app to '{env_name}' in place (ask the user first). "
                f"{_DELETE_COSTS}"
            )
    return (
        remote_dir,
        app_path,
        env_name,
        own_env,
        copy,
        dataset_api,
        installed,
        apps,
        existing,
    )


# Said wherever a deploy is refused, so a delete is not taken for the way to change an app.
_DELETE_COSTS = "Deleting the app instead stops it, drops the tables it created and turns its public link off."


def _replaced(existing: Any, kind: str, env_name: str) -> dict:
    """The settings `hops app deploy --replace` changes on an existing app beside its file.

    The kind changes only between Node.js and the others, with what the new kind runs on: a Streamlit app deployed from a Python folder stays one, as without the flag.
    """
    changed: dict = {}
    existing_kind = (getattr(existing, "app_kind", None) or "CUSTOM").upper()
    if (existing_kind == "NODEJS") != (kind == "NODEJS"):
        changed.update(
            {
                "appKind": kind,
                "entrypointCommand": None if kind == "NODEJS" else "python app.py",
                "appPort": _DEPLOY_PORT,
                "readinessProbePath": "/health",
            }
        )
    if getattr(existing, "environment_name", None) != env_name:
        changed["environmentName"] = env_name
    return changed


def _changes(existing: Any, replaced: dict, env_name: str) -> list[str]:
    """Each setting in `replaced` as old and new, for the deploy's output."""
    said = []
    if "appKind" in replaced:
        old = (getattr(existing, "app_kind", None) or "CUSTOM").upper()
        labels = AppApi.APP_KIND_LABELS
        said.append(
            f"kind {labels.get(old, old)} to {labels.get(replaced['appKind'], replaced['appKind'])}"
        )
    if "environmentName" in replaced:
        said.append(f"environment {existing.environment_name} to {env_name}")
    return said


# How long a deploy waits for a running `hops app prepare-env` of the same app.
_PREPARE_WAIT_SECONDS = 600


@contextlib.contextmanager
def _env_lock(
    project_name: str, name: str, wait_seconds: float
) -> Iterator[float | None]:
    """Hold the app's environment lock on this machine, shared by deploy and prepare-env.

    Yields the seconds waited, or None when another holder kept it past `wait_seconds`.
    """
    import os
    import tempfile

    try:
        import fcntl
    except ImportError:  # Windows: prepare-env runs only in Hopsable's Linux sandbox.
        yield 0.0
        return
    path = os.path.join(
        tempfile.gettempdir(), f"hops-app-env-{project_name}-{name}.lock"
    )
    with open(path, "a") as f:
        started = time.monotonic()
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() - started >= wait_seconds:
                    yield None
                    return
                time.sleep(1)
        yield time.monotonic() - started


@app_group.command("prepare-env", hidden=True)
@click.argument("name")
@click.argument("local_dir", type=click.Path(file_okay=False, dir_okay=True))
@click.pass_context
def app_prepare_env(ctx: click.Context, name: str, local_dir: str) -> None:
    """Clone and install the environment `hops app deploy NAME LOCAL_DIR` would, ahead of it.

    Hopsable runs it detached at an app's first live run. It only logs and
    always exits 0: on a failure the deploy does the work itself.

    \f
    Args:
        ctx: Click context.
        name: App name.
        local_dir: The app's directory.
    """
    started = time.monotonic()
    try:
        _prepare_env(ctx, name, local_dir)
    except (Exception, SystemExit) as exc:  # noqa: BLE001
        output.warn("Could not prepare the environment of app %s: %s", name, exc)
    output.info("prepare-env %s ended after %.1f s.", name, time.monotonic() - started)


def _prepare_env(ctx: click.Context, name: str, local_dir: str) -> None:
    import os
    import tempfile

    from hopsworks.cli.commands.files import makedirs

    kind, entry = _app_entry(local_dir)
    node = kind == "NODEJS"
    # The text read here is what gets installed and recorded, whatever the folder holds by then.
    wanted = _wanted(local_dir, node)
    if wanted is None:
        output.info("%s has no %s: nothing to prepare.", local_dir, _what(node))
        return
    project = session.get_project(ctx)
    if ctx.with_resource(_env_lock(project.name, name, 0)) is None:
        output.info("Another prepare-env or deploy of %s holds its environment.", name)
        return
    remote_dir, _, env_name, _, copy, dataset_api, installed, _, _ = _deploy_target(
        project, name, None, True, kind, entry
    )
    makedirs(dataset_api, remote_dir)
    if not node:
        with tempfile.TemporaryDirectory() as tmp:
            local = os.path.join(tmp, _DEPLOY_REQUIREMENTS)
            with open(local, "w", encoding="utf-8") as f:
                f.write(wanted)
            dataset_api.upload(local_path=local, upload_path=remote_dir, overwrite=True)
    used = _deploy_environment(
        project.get_environment_api(),
        env_name,
        _installer(project, remote_dir, node, wanted),
        installed != (env_name, wanted),
        copy,
        None if node else wanted,
        name,
        _what(node),
    )
    if (used, wanted) != installed:
        _write_installed(dataset_api, remote_dir, f"{used}\n{wanted}", node)


# A 502 or 503 from a fresh app is usually the model deployment behind it still
# starting: boot time, not a failure. The check asks again for this long.
_CHECK_BOOT_SECONDS = 60
_CHECK_RETRY_SECONDS = 5


def _check_route(project: Any, name: str, url: str | None, path: str) -> None:
    """GET `path` of the deployed app through the proxy, as a browser would.

    The proxy wants a session, not an API key: an app proxy token minted with the
    key stands in for it, as the Hopsworks UI and Hopsable's previews do. A 502
    or 503 is asked again for up to `_CHECK_BOOT_SECONDS`, then fails with the
    last answer. An `api/` route answered with an HTML page fails too: that is
    the proxy or the Hopsworks UI answering, not the app.
    """
    import time

    import requests
    from hopsworks_common import client

    if not url:
        raise click.ClickException(f"Could not check app '{name}': it has no URL.")
    _client = client._get_instance()
    deadline = time.monotonic() + _CHECK_BOOT_SECONDS
    try:
        token = _client._send_request(
            "POST", ["project", project.id, "apps", name, "proxy-token"]
        )["token"]
        while True:
            answer = requests.get(
                url.rstrip("/") + "/" + path.lstrip("/"),
                cookies={"proxy_session": token},
                verify=_client._verify,
                timeout=60,
            )
            if answer.status_code not in (502, 503) or time.monotonic() >= deadline:
                break
            time.sleep(_CHECK_RETRY_SECONDS)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not check app '{name}' at {path}: {exc}"
        ) from exc
    if not answer.ok:
        raise click.ClickException(
            f"Could not check app '{name}': {path} answered {answer.status_code}: "
            f"{answer.text[:300]}. Read `hops app logs {name}`."
        )
    if "api/" in path and answer.headers.get("content-type", "").startswith(
        "text/html"
    ):
        raise click.ClickException(
            f"Could not check app '{name}': {path} answered an HTML page, not the "
            'app\'s data. The page must fetch relative URLs (`fetch("api/top")`), '
            "never `/api/...`."
        )
    output.success("✓ %s answered %s", path, answer.status_code)


def _app_entry(local_dir: str) -> tuple[str, str]:
    """The app's kind and entry file: `app.py` as a custom app, else package.json's `main` as a Node.js app."""
    import json
    import os

    if os.path.isfile(os.path.join(local_dir, "app.py")):
        return "CUSTOM", "app.py"
    package = os.path.join(local_dir, _DEPLOY_PACKAGE)
    if os.path.isfile(package):
        try:
            main = json.loads(_local_text(package)).get("main")
        except (ValueError, AttributeError) as exc:
            raise click.UsageError(f"{package} is not a JSON object: {exc}") from exc
        if isinstance(main, str) and main.lower().endswith(
            AppApi.APP_KIND_EXTENSIONS["NODEJS"]
        ):
            return "NODEJS", os.path.normpath(main).replace(os.sep, "/")
    raise click.UsageError(
        f"{local_dir} has no app.py, nor a {_DEPLOY_PACKAGE} whose main names the server."
    )


# The major of @hopsworks/agent-chat the chat template is made for, as in its package.json.
_CHAT_MAJOR = "2"
_CHAT_ENTRY = "server.mjs"
_CHAT_REFERENCES = (
    Path(__file__).resolve().parents[2]
    / "skills"
    / "agents"
    / "hops-agent-chat"
    / "references"
)


def _chat_package(local_dir: str) -> dict | None:
    """The folder's package.json when it names a chat app (`hopsworks.agentChat`), else None."""
    import json
    import os

    package = os.path.join(local_dir, _DEPLOY_PACKAGE)
    if not os.path.isfile(package):
        return None
    try:
        data = json.loads(_local_text(package))
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    hopsworks = data.get("hopsworks")
    if not isinstance(hopsworks, dict) or "agentChat" not in hopsworks:
        return None
    return data


def _chat_folder(local_dir: str) -> bool:
    return _chat_package(local_dir) is not None


def _chat_entry(local_dir: str) -> str:
    """A chat folder's entry file, once its package.json passes: server.mjs at its root, no dependencies of its own."""
    import os

    data = _chat_package(local_dir) or {}
    if not os.path.isfile(os.path.join(local_dir, _CHAT_ENTRY)):
        raise click.UsageError(
            f"{local_dir} is a chat app and has no {_CHAT_ENTRY} at its root."
        )
    extra = sorted(
        {
            str(dep)
            for field in ("dependencies", "devDependencies", "optionalDependencies")
            for dep in (data.get(field) or {})
        }
    )
    if extra:
        raise click.UsageError(
            f"{local_dir} lists packages in {_DEPLOY_PACKAGE}: {', '.join(extra)}. "
            "A chat app runs on its image's packages only (@hopsworks/agent-chat and what it ships): remove them."
        )
    major = str(data["hopsworks"]["agentChat"]).split(".")[0]
    if major != _CHAT_MAJOR:
        output.warn(
            "%s was made for @hopsworks/agent-chat %s.x, and this CLI's template is %s.x: "
            "see .hopsworks/agent-chat/CHANGELOG.md in a folder from `hops app chat-template`.",
            local_dir,
            major,
            _CHAT_MAJOR,
        )
    return _CHAT_ENTRY


def _wanted(local_dir: str, node: bool) -> str | None:
    """What the app's environment gets installed, as recorded next to its files; None when nothing.

    Python: the text of app-requirements.txt. Node: package.json and
    package-lock.json as one JSON line, when package.json has `dependencies`.
    """
    import json
    import os

    if not node:
        path = os.path.join(local_dir, _DEPLOY_REQUIREMENTS)
        return _local_text(path) if os.path.isfile(path) else None
    package = _local_text(os.path.join(local_dir, _DEPLOY_PACKAGE))
    if not json.loads(package).get("dependencies"):
        return None
    lockfile = os.path.join(local_dir, _DEPLOY_LOCKFILE)
    if not os.path.isfile(lockfile):
        raise click.UsageError(
            f"{local_dir} has {_DEPLOY_PACKAGE} dependencies but no {_DEPLOY_LOCKFILE}: "
            f"run npm install in {local_dir}."
        )
    return json.dumps({"package": package, "lockfile": _local_text(lockfile)})


def _what(node: bool) -> str:
    return f"{_DEPLOY_PACKAGE} dependencies" if node else _DEPLOY_REQUIREMENTS


def _installed_file(node: bool) -> str:
    return _DEPLOY_PACKAGE_INSTALLED if node else _DEPLOY_INSTALLED


def _installer(project: Any, remote_dir: str, node: bool, wanted: str) -> Any:
    """Installs `wanted` into an environment: the uploaded requirements file, or the package's dependencies without devDependencies."""
    import json

    if node:
        texts = json.loads(wanted)
        return lambda env: _install_package(env, texts["package"], texts["lockfile"])
    requirements = (
        f"/Projects/{project.backing_name}/{remote_dir}/{_DEPLOY_REQUIREMENTS}"
    )
    return lambda env: env.install_requirements(requirements, await_installation=True)


def _install_package(env: Any, package: str, lockfile: str) -> None:
    """Install package.json's `dependencies` at the lockfile's versions, only those the environment lacks.

    Hopsworks refuses a library the environment already has (error 100028), so
    one there at another version is uninstalled first. When the install then
    fails, the uninstalled versions go back before the error is raised: a
    running app's next start uses the environment as it is.
    """
    resolved = env.resolve_npm_package_json(
        content=package, lockfile_content=lockfile, lockfile_name=_DEPLOY_LOCKFILE
    )
    entries = [
        p
        for p in resolved.get("packages") or []
        if p.get("dependencyType") != "OPTIONAL_DEPENDENCY"
    ]
    unresolved = [
        f"{p['name']}@{p.get('requested')}: {p.get('reason')}"
        for p in entries
        if p.get("status") == "UNRESOLVED"
    ]
    if unresolved:
        raise click.ClickException("Could not resolve " + "; ".join(unresolved) + ".")
    have = env.library_versions or {}
    missing = {
        p["name"]: p["version"]
        for p in entries
        if p.get("status") == "RESOLVED" and have.get(p["name"]) != p["version"]
    }
    removed = []
    try:
        for name in missing:
            if name in have:
                env.uninstall(name, package_source="NPM")
                removed.append(name)
        if missing:
            env.install_npm(
                [{"name": n, "version": v} for n, v in missing.items()],
                await_installation=True,
            )
    except Exception as exc:
        if not removed:
            raise
        back = ", ".join(f"{n}@{have[n]}" for n in removed)
        try:
            env.install_npm(
                [{"name": n, "version": have[n]} for n in removed],
                await_installation=True,
            )
        except Exception as restore_exc:  # noqa: BLE001
            raise click.ClickException(
                f"Could not install into environment '{env.name}': {exc}. Could not put back "
                f"{back} either ({restore_exc}): the app's next start lacks them."
            ) from exc
        output.warn("Put back %s in %s after the failed install.", back, env.name)
        raise


def _project_mount(project: Any) -> str | None:
    """The project's own mountpoint when the sandbox's HopsFS mount serves it, else None."""
    import json

    try:
        with open(_MOUNT_STATUS, encoding="utf-8") as f:
            status = json.load(f)
    except (OSError, ValueError):
        return None
    mountpoint = f"/Projects/{project.backing_name}"
    if (
        isinstance(status, dict)
        and status.get("state") == "mounted"
        and status.get("mountpoint") == mountpoint
    ):
        return mountpoint
    return None


# The sandbox's mount holds 8 namenode connections, one call at a time each: more threads would only queue there.
MOUNT_COPY_THREADS = 8


def _copy_changed(files: list[str], local_dir: str, target_dir: str) -> int:
    """Copy each of `files` from `local_dir` to `target_dir` unless it holds the same bytes; the number left unchanged.

    A file through the mount costs namenode round trips, not bytes (1 for a new file, about 5 for the
    compare of an unchanged one), so the files go on threads. The first error ends the copy: files not
    yet started are skipped, the ones running finish, and the error is raised.
    """
    import os
    from concurrent.futures import ThreadPoolExecutor

    pool = ThreadPoolExecutor(MOUNT_COPY_THREADS)
    try:
        copies = [
            pool.submit(
                _copy_if_changed,
                os.path.join(local_dir, relative),
                os.path.join(target_dir, relative),
            )
            for relative in files
        ]
        return sum(not copied.result() for copied in copies)
    finally:
        # Also on Ctrl-C: a `with` block would copy the whole queue first.
        pool.shutdown(cancel_futures=True)


def _copy_if_changed(source: str, target: str) -> bool:
    """Copy `source` over `target` unless `target` already holds the same bytes; True when it copied.

    Through the mount a read costs one fetch, while an overwrite costs an open-truncate and an upload
    behind close (prod 2026-12-10: 49 ms against 162 ms a small file, before the upload), and most of an
    app's files are unchanged at a redeploy. The compare reads what HopsFS holds: hopsfs-mount serves
    each open from HopsFS, so a file another writer changed through REST reads back new at once, at the
    same size or not (prod 2026-12-10).
    """
    import os
    import shutil

    try:
        if os.path.getsize(source) == os.path.getsize(target):
            with open(source, "rb") as a, open(target, "rb") as b:
                while True:
                    chunk = a.read(1 << 20)
                    if chunk != b.read(1 << 20):
                        break
                    if not chunk:
                        return False
    except FileNotFoundError:
        pass
    shutil.copyfile(source, target)
    return True


def _deploy_files(local_dir: str, node: bool = False) -> list[str]:
    """Files of `local_dir`, relative and sorted, without dotfiles, `__pycache__` and a Node app's `node_modules`."""
    import os

    skipped = {"__pycache__", "node_modules"} if node else {"__pycache__"}
    found = []
    for root, dirs, names in os.walk(local_dir):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in skipped]
        for file_name in names:
            if not file_name.startswith("."):
                found.append(
                    os.path.relpath(os.path.join(root, file_name), local_dir).replace(
                        os.sep, "/"
                    )
                )
    return sorted(found)


def _app_contents(
    local_dir: str, files: list[str], node: bool, installed: str | None
) -> dict[str, bytes]:
    """What the app's folder holds after a deploy: `files`, plus the install record when the app has its own environment."""
    contents = {relative: Path(local_dir, relative).read_bytes() for relative in files}
    if installed is not None:
        contents[_installed_file(node)] = installed.encode()
    return contents


def _folder_sha256(local_dir: str, a: Any, environment: str | None) -> str:
    """The hash `hops app deploy` would give app `a`'s files for `local_dir`, with the same --env."""
    if _chat_folder(local_dir):
        _chat_entry(local_dir)
        node, wanted = True, None
    else:
        kind, _ = _app_entry(local_dir)
        node = kind == "NODEJS"
        wanted = _wanted(local_dir, node)
    # A deploy on the app's own environment records it beside the files, as its environment's name and what it installed.
    installed = (
        f"{a.environment_name}\n{wanted}"
        if environment is None and wanted is not None
        else None
    )
    return _tree_sha256(
        _app_contents(local_dir, _deploy_files(local_dir, node), node, installed)
    )


def _tree_sha256(files: dict[str, bytes]) -> str:
    """The hash of an app folder, as the app's container computes it over its copy before running it.

    sha256 over `<relative path>\\0<hex sha256 of the file>\\n` for every file, sorted by
    the path's bytes. The job config keeps it, which only the app's creator or a Data
    owner may change, so a file another member writes into the folder fails the start.
    """
    import hashlib

    tree = hashlib.sha256()
    for relative in sorted(files, key=str.encode):
        digest = hashlib.sha256(files[relative]).hexdigest()
        tree.update(f"{relative}\0{digest}\n".encode())
    return tree.hexdigest()


def _prune(dataset_api: Any, remote_dir: str, keep: set[str]) -> None:
    """Remove what `remote_dir` holds beyond `keep` (relative file paths): the folder holds exactly what was hashed."""
    from hopsworks_common.core import inode

    def walk(relative: str) -> None:
        path = f"{remote_dir}/{relative}".rstrip("/")
        items, offset = [], 0
        while True:
            count, page = dataset_api._list_dataset_path(
                path, inode.Inode, offset=offset, limit=1000
            )
            items.extend(page)
            offset += len(page)
            if not page or offset >= count:
                break
        for item in items:
            child = f"{relative}/{item.name}".lstrip("/")
            if item.dir and any(k.startswith(f"{child}/") for k in keep):
                walk(child)
            elif item.dir or child not in keep:
                dataset_api.remove(f"{remote_dir}/{child}")

    walk("")


def _local_text(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def _remote_text(dataset_api: Any, path: str) -> str | None:
    """The text of a HopsFS file, or None when it does not exist."""
    if not dataset_api.exists(path):
        return None
    content = dataset_api.read_content(path)
    return content.content.decode("utf-8") if content is not None else None


def _shared_env_message(name: str, shared: str, copy: str, node: bool = False) -> str:
    return (
        f"App '{name}' runs in environment '{shared}', which only its creator or a "
        f"Data owner can change, so it does not get {_what(node)}; they are "
        f"in your copy '{copy}'. A Data owner installs them into '{shared}', or "
        f"this deploy run again with --replace moves the app to '{copy}' in place. "
        f"Both change what others use: ask before doing either. {_DELETE_COSTS}"
    )


def _write_installed(
    dataset_api: Any, remote_dir: str, record: str, node: bool = False
) -> None:
    """Record the environment and what was installed, once the install finished."""
    import os
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        local = os.path.join(tmp, _installed_file(node))
        with open(local, "w", encoding="utf-8") as f:
            f.write(record)
        try:
            dataset_api.upload(local_path=local, upload_path=remote_dir, overwrite=True)
        except Exception as exc:  # noqa: BLE001
            raise click.ClickException(
                f"Could not write {remote_dir}/{_installed_file(node)}: {exc}"
            ) from exc


def _unsatisfied(env: Any, requirements_text: str, strict: bool) -> list[str] | None:
    """The requirements the environment's libraries do not meet, by name and version; None when it lists none.

    A line that names no package to compare (an option, a path, a URL) counts as unmet when `strict`, and is
    skipped otherwise.
    """
    from packaging.requirements import InvalidRequirement, Requirement
    from packaging.utils import canonicalize_name
    from packaging.version import InvalidVersion, Version

    listed = env.library_versions
    if not listed:
        return None
    have = {canonicalize_name(n): v for n, v in listed.items() if n}
    unmet = []
    for line in requirements_text.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        try:
            req = Requirement(line)
        except InvalidRequirement:
            if strict:
                unmet.append(line)
            continue
        # A marker reads the env's Python, not this one: unmet when strict, else left as it was.
        if req.marker is not None:
            if strict:
                unmet.append(str(req))
            continue
        name = canonicalize_name(req.name)
        if name not in have or req.extras or req.url:
            unmet.append(name)
            continue
        if req.specifier:
            try:
                ok = req.specifier.contains(Version(have[name] or ""), prereleases=True)
            except InvalidVersion:
                ok = False
            if not ok:
                unmet.append(str(req))
    return unmet


def _deploy_environment(
    env_api: Any,
    env_name: str,
    installer: Any,
    install: bool,
    copy: str,
    requirements_text: str | None,
    app_name: str,
    what: str = _DEPLOY_REQUIREMENTS,
) -> str:
    """Clone `env_name` from the base environment once; install what it lacks on a new clone or a new `what`.

    `requirements_text`, for a Python app, is checked against the libraries the
    environment lists, by name and version: a clone or an environment that already
    meets every line installs nothing, and a library gone from it is installed again.

    Returns the environment installed into: `copy`, cloned from `env_name`, when
    Hopsworks refuses to change `env_name` for this user.
    """
    try:
        env = env_api.get_environment(env_name)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not find environment '{env_name}': {exc}"
        ) from exc
    created = env is None
    if created:
        output.info(
            "Cloning %s to %s; this takes a few minutes.", _DEPLOY_BASE_ENV, env_name
        )
        try:
            env = env_api.create_environment(
                env_name,
                base_environment_name=_DEPLOY_BASE_ENV,
                created_for_app=app_name,
                await_creation=True,
            )
            # The create call answers without the clone's libraries: read them to compare.
            env = env_api.get_environment(env_name) or env
        except Exception as exc:  # noqa: BLE001
            raise click.ClickException(
                f"Could not clone environment '{_DEPLOY_BASE_ENV}' to '{env_name}': {exc}"
            ) from exc
    asked = install or created
    unmet = (
        _unsatisfied(env, requirements_text, strict=asked)
        if requirements_text is not None
        else None
    )
    if unmet == [] or (unmet is None and not asked):
        output.info("Environment %s is up to date.", env_name)
        return env_name
    if unmet:
        output.info("Environment %s lacks %s: installing.", env_name, ", ".join(unmet))
    output.info("Installing %s into %s.", what, env_name)
    try:
        installer(env)
    except Exception as exc:  # noqa: BLE001
        if not env_commands.change_forbidden(exc):
            raise click.ClickException(
                f"Could not install into environment '{env_name}': {exc}"
            ) from exc
        env = env_commands.own_copy(env_api, env_name, copy, created_for_app=app_name)
        env_name = copy
        output.info("Installing %s into %s.", what, env_name)
        try:
            installer(env)
        except Exception as copy_exc:  # noqa: BLE001
            raise click.ClickException(
                f"Could not install into environment '{env_name}': {copy_exc}"
            ) from copy_exc
    output.success("✓ Environment %s ready", env_name)
    return env_name


def _app_json(name: str) -> dict:
    """The app as the backend returns it: the SDK's App drops the pod's kubeMonitor."""
    from hopsworks_common import client

    _client = client._get_instance()
    return (
        _client._send_request("GET", ["project", _client._project_id, "apps", name])
        or {}
    )


def _url_of(app: dict) -> str | None:
    """The app's URL on the client's host: the JSON carries it as a path."""
    from hopsworks_common.app import absolute_url

    url = app.get("appUrl")
    return absolute_url(url) if url else None


def _await_new_execution(
    name: str, previous: Any, timeout: float, verb: str, hint: str
) -> dict:
    """Poll until an execution other than `previous` serves, so the old pod never counts.

    Prints each state of the new execution with the reason its pod gives; returns the app's JSON.
    """
    from hopsworks_common.app import _FAILED_STATES

    watch = waits.Watch(f"App {name}", timeout, _POLL_SECONDS)
    # A final execution has no kubeMonitor: its failure keeps the last reason its pod gave.
    reason = None
    while True:
        a = _app_json(name)
        execution = a.get("executionId")
        if execution is None or execution == previous:
            watch.see("waiting for the new execution")
        else:
            state = a.get("state") or "?"
            watch.see(state, waits.kube_reason(a.get("kubeMonitor")))
            reason = watch.reason or reason
            if a.get("serving"):
                return a
            if state in _FAILED_STATES:
                because = f": {reason.rstrip('.')}" if reason else ""
                raise click.ClickException(
                    f"Could not {verb} app '{name}': it stopped in state {state}{because}. "
                    f"Read `hops app logs {name}`."
                )
        if watch.expired():
            watch.fail(hint)
        watch.sleep()


@app_group.command("stop")
@click.argument("name")
@click.pass_context
def app_stop(ctx: click.Context, name: str) -> None:
    """Stop a running app.

    \f
    Args:
        ctx: Click context.
        name: App name.
    """
    a = _get_app(ctx, name)
    try:
        a.stop()
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not stop app '{name}': {exc}") from exc
    output.success("✓ Stopped app %s", name)


@app_group.command("delete")
@click.argument("name")
@click.option("--yes", is_flag=True, help="Skip confirmation prompt.")
# Accepted for old scripts and ignored: the delete stops a running app itself.
@click.option("--force", is_flag=True, hidden=True)
@click.pass_context
def app_delete(ctx: click.Context, name: str, yes: bool, force: bool) -> None:
    """Delete an app. A running app is stopped first.

    \f
    Args:
        ctx: Click context.
        name: App name.
        yes: Skip confirmation when True.
        force: Ignored; kept so old scripts still parse.
    """
    a = _get_app(ctx, name)
    if not yes:
        output.confirm(f"Delete app '{name}'?")
    project = session.get_project(ctx)
    # A running prepare-env may be installing into the copy this delete removes.
    waited = ctx.with_resource(_env_lock(project.name, name, _PREPARE_WAIT_SECONDS))
    if waited is None:
        raise click.ClickException(
            f"A prepare-env or deploy of app '{name}' still holds its environment "
            f"after {_PREPARE_WAIT_SECONDS} s: run this delete again."
        )
    if waited >= 1:
        output.info("Waited %d s for the environment of app %s.", waited, name)
    try:
        a.delete()
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not delete app '{name}': {exc}") from exc
    output.success("✓ Deleted app %s", name)


def _accepted_kwargs(fn: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    """Drop kwargs the callable's signature rejects, warning on each.

    Guards ``hops app create`` against CLI/SDK drift: a deployed SDK older than
    this CLI may not accept newer create_app params (app_kind,
    entrypoint_command, app_port, git_*). A ``**kwargs`` signature accepts
    everything, so nothing is dropped.
    """
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return kwargs
    if any(p.kind == p.VAR_KEYWORD for p in params):
        return kwargs
    accepted = {p.name for p in params}
    dropped = [k for k in kwargs if k not in accepted]
    if dropped:
        output.warn(
            "Installed SDK's create_app does not accept %s; ignoring "
            "(CLI/SDK version drift).",
            ", ".join(dropped),
        )
    return {k: v for k, v in kwargs.items() if k in accepted}


def _get_app_api(ctx: click.Context) -> Any:
    project = session.get_project(ctx)
    return project.get_app_api()


def _get_app(ctx: click.Context, name: str) -> Any:
    apps = _get_app_api(ctx)
    try:
        a = apps.get_app(name)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not find app '{name}': {exc}") from exc
    if a is None:
        raise click.ClickException(f"App '{name}' not found.")
    return a


def _start(a: Any, await_serving: bool = True) -> None:
    _launch(a, a.run, "start", "Started", await_serving)


def _redeploy(a: Any, await_serving: bool = True) -> None:
    _launch(a, a.redeploy, "redeploy", "Redeployed", await_serving)


def _launch(a: Any, action: Any, verb: str, done: str, await_serving: bool) -> None:
    """Start or redeploy the app; with `await_serving`, wait for its new execution to serve."""
    from hopsworks_common.app import SERVING_TIMEOUT

    name = getattr(a, "name", "?")
    previous = getattr(a, "execution_id", None)
    try:
        action(await_serving=False)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not {verb} app '{name}': {exc}") from exc
    if await_serving:
        app = _await_new_execution(
            name, previous, SERVING_TIMEOUT, verb, f"Read `hops app logs {name}`."
        )
        url, state, serving = _url_of(app), app.get("state"), app.get("serving")
    else:
        url = getattr(a, "app_url", None)
        state = getattr(a, "state", "-")
        serving = getattr(a, "serving", False)
    output.success(
        "✓ %s app %s (state=%s, serving=%s)",
        done,
        name,
        state,
        "yes" if serving else "no",
    )
    if output.JSON_MODE:
        output.print_json(
            {"name": name, "state": state, "serving": bool(serving), "url": url}
        )
    elif url:
        click.echo(url)


def _monitoring_config(a: Any) -> Any:
    return getattr(a, "monitoring_config", None) or getattr(a, "monitoringConfig", None)


def _monitoring_enabled(a: Any) -> bool:
    config = _monitoring_config(a)
    if not config:
        return True
    if isinstance(config, dict):
        enabled = config.get("enabled")
    else:
        enabled = getattr(config, "enabled", None)
    return enabled is not False


def _monitoring_routes(a: Any) -> list[dict[str, str | None]]:
    config = _monitoring_config(a)
    if not config:
        return []
    if isinstance(config, dict):
        routes = config.get("routes") or []
    else:
        routes = getattr(config, "routes", None) or []
    normalized: list[dict[str, str | None]] = []
    for route in routes:
        if isinstance(route, dict):
            path = route.get("path") or route.get("route")
            match_type = route.get("matchType") or route.get("match_type")
        else:
            path = getattr(route, "path", None)
            match_type = getattr(route, "matchType", None) or getattr(
                route, "match_type", None
            )
        if not path:
            continue
        normalized.append(
            {"path": str(path), "matchType": str(match_type) if match_type else None}
        )
    return normalized


def _monitoring_state_text(a: Any) -> str:
    if _monitoring_config(a) is None:
        return "enabled"
    return "enabled" if _monitoring_enabled(a) else "disabled"


def _monitoring_routes_text(a: Any) -> str:
    if _monitoring_config(a) is not None and not _monitoring_enabled(a):
        return "-"
    routes = _monitoring_routes(a)
    if not routes:
        return "default ignored paths"
    parts = []
    for route in routes:
        text = route["path"]
        if route["matchType"]:
            text = f"{text} ({route['matchType']})"
        parts.append(text)
    return ", ".join(parts)


def _app_to_dict(a: Any) -> dict[str, Any]:
    source = _app_source(a)
    routes = _monitoring_routes(a)
    return {
        "id": a.job_id,
        "name": getattr(a, "name", None),
        "app_kind": getattr(a, "app_kind", None),
        "source": source,
        "state": getattr(a, "state", None),
        "serving": bool(getattr(a, "serving", False)),
        "environment": getattr(a, "environment_name", None),
        "memory": getattr(a, "memory_requested", None),
        "cores": getattr(a, "cpu_requested", None),
        "app_path": getattr(a, "app_path", None),
        "app_port": getattr(a, "app_port", None),
        "git_url": getattr(a, "git_url", None),
        "git_provider": getattr(a, "git_provider", None),
        "git_branch": getattr(a, "git_branch", None),
        "latest_branch": getattr(a, "latest_branch", None),
        "git_auto_redeploy": bool(getattr(a, "git_auto_redeploy", False)),
        "latest_commit": getattr(a, "latest_commit", None),
        "entrypoint_script": getattr(a, "entrypoint_script", None),
        "app_base_path": getattr(a, "app_base_path", None),
        "proxy_path_mode": getattr(a, "proxy_path_mode", None),
        "readiness_probe_path": getattr(a, "readiness_probe_path", None),
        "db_access": bool(getattr(a, "db_access", True)),
        "idle_scale_to_zero": bool(getattr(a, "idle_scale_to_zero", False)),
        "idle_cooldown_seconds": getattr(a, "idle_cooldown_seconds", None),
        "cold_start_timeout_seconds": getattr(a, "cold_start_timeout_seconds", None),
        "entrypoint_command": getattr(a, "entrypoint_command", None),
        "monitoring": _monitoring_state_text(a),
        "monitoring_config": {
            "enabled": _monitoring_enabled(a),
            "routes": routes,
        },
        "description": getattr(a, "description", None),
        "app_url": getattr(a, "app_url", None),
        "public_access": bool(getattr(a, "public_access", False)),
        "app_files_sha256": getattr(a, "app_files_sha256", None),
        "update_available": bool(getattr(a, "update_available", False)),
        "draft_at": _epoch_ms_text(getattr(a, "draft_at", None)),
        "draft": _draft_text(a),
    }


def _epoch_ms_text(value: Any) -> str | None:
    if not isinstance(value, (int, float)):
        return None
    from datetime import datetime, timezone

    return datetime.fromtimestamp(value / 1000, tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def _draft_text(a: Any) -> str | None:
    """The mark of a draft that differs from the deployed files, else None."""
    if not getattr(a, "update_available", False):
        return None
    return f"Changes not published since {_epoch_ms_text(getattr(a, 'draft_at', None)) or '-'}"


def _routing_text(app: Any) -> str:
    mode = getattr(app, "proxy_path_mode", None)
    if mode == "ROOT":
        return "root (the app serves at its base path)"
    if mode == "PREFIX":
        return "compatibility prefix (the app receives /hopsworks-api/pythonapp/...)"
    return "-"


def _idle_text(a: Any) -> str:
    if not getattr(a, "idle_scale_to_zero", False):
        return "No"
    cooldown = getattr(a, "idle_cooldown_seconds", None)
    cold_start = getattr(a, "cold_start_timeout_seconds", None)
    return (
        f"Yes (after {cooldown if cooldown is not None else 'default'} s idle, "
        f"wakes within {cold_start if cold_start is not None else 'default'} s)"
    )


def _auto_redeploy_text(a: Any) -> str:
    """Auto-redeploy state, or "-" for an app that is not git-backed.

    The backend rejects the flag without a git source, so "Disabled" there would
    imply a setting that could be turned on.
    """
    if not getattr(a, "git_url", None):
        return "-"
    return "Enabled" if getattr(a, "git_auto_redeploy", False) else "Disabled"


def _app_source(a: Any) -> str:
    return "Git repository" if getattr(a, "git_url", None) else "Project file"
