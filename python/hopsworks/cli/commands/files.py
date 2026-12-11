"""``hops files`` — list, mkdir, upload/download, share, and remove in HopsFS.

All operations are backed by the SDK's ``DatasetApi`` (the REST resource
this wraps is still called ``/dataset/...`` for backwards compatibility,
but at the user-facing CLI level these are file-system commands; named
``files`` rather than ``fs`` so it doesn't collide with the standard
"feature store" abbreviation in Hopsworks docs). Output is a plain
``NAME/KIND/SIZE`` table for ``list`` and free-form success messages
for the rest.
"""

from __future__ import annotations

import os
from typing import Any

import click
from hopsworks.cli import output, session
from hopsworks_common.client.exceptions import RestAPIError


# How many entries one listing request asks for.
_PAGE_SIZE = 1000


@click.group("files")
def files_group() -> None:
    """Files and datasets on HopsFS.

    File-system commands on HopsFS (list, mkdir, upload, download, share, remove).
    """


@files_group.command("list")
@click.argument("path", required=False, default="")
@click.pass_context
def dataset_list(ctx: click.Context, path: str) -> None:
    """List files under PATH.

    An empty path lists the project root.
    The SDK takes a slash for that listing, and a dataset path for the entries inside a dataset.

    \f
    Args:
        ctx: Click context.
        path: HopsFS path relative to the project root.
    """
    from hopsworks_common.core.inode import Inode  # noqa: PLC0415

    project = session.get_project(ctx)
    api = project.get_dataset_api()
    # A Hopsworks path is POSIX, which a Windows user may write with backslashes.
    remote = path.replace("\\", "/") if os.name == "nt" else path
    try:
        entries = []
        while True:
            page = api._list_entries(
                remote or "/", offset=len(entries), limit=_PAGE_SIZE
            )
            entries.extend(page)
            if len(page) < _PAGE_SIZE:
                break
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not list '{path}': {exc}") from exc

    rows = []
    for entry in entries:
        name = _project_relative(entry.path, project.backing_name)
        # The project root lists datasets, which are directories.
        if isinstance(entry, Inode) and not entry.dir:
            rows.append([name, "file", entry._size])
        else:
            rows.append([name, "dir", "-"])
    output.print_table(["NAME", "KIND", "SIZE"], rows)


def _project_relative(path: str, project_name: str) -> str:
    """`path` relative to the project, or whole when it is outside it, such as a dataset shared from another project."""
    prefix = f"/Projects/{project_name}"
    if path == prefix or path.startswith(prefix + "/"):
        return path[len(prefix) :]
    return path


# `hops files ls` is what agents type first; it answers as `list`, with the same options.
files_group.add_command(
    click.Command(
        "ls",
        params=list(dataset_list.params),
        callback=dataset_list.callback,
        help=dataset_list.help,
        hidden=True,
    )
)


def makedirs(dataset_api: Any, path: str) -> bool:
    """Create `path` and its missing parents, like `mkdir -p`.

    Hopsworks creates one level per request and refuses a missing parent
    (HTTP 422), so the walk goes up to the first existing ancestor and
    creates the rest top-down. A level another caller creates between the
    walk and its create (two deployments created at once both make
    `Resources/deployments`) answers 400; it is there, so the walk goes on.

    Args:
        dataset_api: The project's `DatasetApi`.
        path: HopsFS path, relative to the project or absolute.

    Returns:
        `True` if a directory was created, `False` if `path` already existed.
    """
    missing = []
    current = path.rstrip("/")
    while current not in ("", ".") and not dataset_api.exists(current):
        missing.append(current)
        current = current.rpartition("/")[0]
    for directory in reversed(missing):
        try:
            dataset_api.mkdir(directory)
        except RestAPIError:
            if not dataset_api.exists(directory):
                raise
    return bool(missing)


@files_group.command("mkdir")
@click.argument("path")
@click.pass_context
def dataset_mkdir(ctx: click.Context, path: str) -> None:
    """Create a directory in HopsFS, with its missing parents.

    An existing directory is not an error.

    \f
    Args:
        ctx: Click context.
        path: HopsFS path to create.
    """
    project = session.get_project(ctx)
    try:
        created = makedirs(project.get_dataset_api(), path)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not create directory '{path}': {exc}"
        ) from exc
    if created:
        output.success("✓ Created %s", path)
    else:
        output.success("✓ %s already exists", path)


# Hopsworks answers a missing path with 400: 110018 (path) or 110011 (dataset).
PATH_NOT_FOUND = (110018, 110011)


@files_group.command("upload")
@click.argument("local_path", type=click.Path(exists=True))
@click.argument("remote_path")
@click.option("--overwrite", is_flag=True, help="Overwrite an existing remote file.")
@click.pass_context
def dataset_upload(
    ctx: click.Context, local_path: str, remote_path: str, overwrite: bool
) -> None:
    """Upload a local file or directory to HopsFS.

    `REMOTE_PATH` is the destination path, as with `cp`. It names the
    uploaded file or directory itself when its last part equals the local
    name, when it is an existing file, or when it does not exist, does not
    end in `/` and names a file with an extension (`a.json` to
    `Resources/new/b.json` writes `Resources/new/b.json`). Otherwise it is
    a directory and the upload lands at `REMOTE_PATH/<local name>`.
    Missing remote parent directories are created.

    \f
    Args:
        ctx: Click context.
        local_path: Local source file.
        remote_path: HopsFS destination path.
        overwrite: Pass-through to the SDK's upload call.
    """
    import os

    into_folder = remote_path.endswith("/")
    remote_path = remote_path.rstrip("/") or remote_path
    name = os.path.basename(remote_path)

    project = session.get_project(ctx)
    dataset_api = project.get_dataset_api()
    try:
        if name == os.path.basename(local_path):
            as_name = True
        elif into_folder:
            as_name = False
        else:
            try:
                as_name = not dataset_api._get(remote_path)["attributes"]["dir"]
            except RestAPIError as exc:
                if exc.error_code not in PATH_NOT_FOUND:
                    raise
                as_name = os.path.isfile(local_path) and bool(os.path.splitext(name)[1])
        upload_path = (os.path.dirname(remote_path) or ".") if as_name else remote_path
        makedirs(dataset_api, upload_path)
        uploaded = dataset_api.upload(
            local_path=local_path,
            upload_path=upload_path,
            overwrite=overwrite,
            file_name=name if as_name else None,
        )
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not upload '{local_path}': {exc}") from exc
    output.success("✓ Uploaded to %s", uploaded or remote_path)


@files_group.command("download")
@click.argument("remote_path")
@click.argument("destination", required=False, type=click.Path())
@click.option(
    "--output",
    "local_path",
    type=click.Path(),
    help="Local destination, the same as DESTINATION; defaults to the current directory.",
)
@click.option("--overwrite", is_flag=True, help="Overwrite an existing local file.")
@click.pass_context
def dataset_download(
    ctx: click.Context,
    remote_path: str,
    destination: str | None,
    local_path: str | None,
    overwrite: bool,
) -> None:
    """Download a file from HopsFS to the local filesystem.

    \f
    Args:
        ctx: Click context.
        remote_path: HopsFS source path.
        destination: Local destination, as `upload` takes it.
        local_path: Local destination, from --output.
        overwrite: Pass-through to the SDK.
    """
    if destination and local_path and destination != local_path:
        raise click.UsageError("Give the destination once: DESTINATION or --output.")
    local_path = destination or local_path
    project = session.get_project(ctx)
    try:
        path = project.get_dataset_api().download(
            path=remote_path, local_path=local_path, overwrite=overwrite
        )
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(
            f"Could not download '{remote_path}': {exc}"
        ) from exc
    output.success("✓ Downloaded to %s", path)


CAT_HEAD_DEFAULT = 200
CAT_MAX_CHARS = 30_000
CAT_MAX_BYTES = 50 * 1024 * 1024


@files_group.command("cat")
@click.argument("remote_path")
@click.option(
    "--head",
    "head",
    type=click.IntRange(min=1),
    default=CAT_HEAD_DEFAULT,
    show_default=True,
    help="Lines to print, from the top.",
)
@click.pass_context
def dataset_cat(ctx: click.Context, remote_path: str, head: int) -> None:
    """Print the first lines of a text file on HopsFS.

    Output stops at --head lines or 30,000 characters, whichever comes first: a tool
    result is clipped near that size, so more would be lost anyway. A binary file
    (a NUL byte, or bytes that are not UTF-8) and a file over 50 MB are refused;
    `hops files download` copies those.

    \f
    Args:
        ctx: Click context.
        remote_path: HopsFS file path.
        head: Number of lines to print.
    """
    import tempfile  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    api = session.get_project(ctx).get_dataset_api()
    try:
        size = int(api.get(remote_path)["attributes"]["size"])
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not read '{remote_path}': {exc}") from exc
    if size > CAT_MAX_BYTES:
        raise click.ClickException(
            f"File '{remote_path}' is {size:,} bytes, over the {CAT_MAX_BYTES:,} limit of `cat`. "
            "Copy it with `hops files download`."
        )
    with tempfile.TemporaryDirectory() as tmp:
        try:
            local = api.download(path=remote_path, local_path=tmp, overwrite=True)
        except Exception as exc:  # noqa: BLE001
            raise click.ClickException(
                f"Could not read '{remote_path}': {exc}"
            ) from exc
        raw = Path(local).read_bytes()
    # The whole file is checked, within the 50 MB bound: a NUL or a bad byte past the head is binary too.
    try:
        if b"\0" in raw:
            raise UnicodeDecodeError("utf-8", b"", 0, 1, "NUL byte")
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise click.ClickException(
            f"File '{remote_path}' is not a text file. Copy it with `hops files download`."
        ) from exc
    lines = text.splitlines(keepends=True)
    shown = "".join(lines[:head])[:CAT_MAX_CHARS]
    click.echo(shown, nl=False)
    if shown and not shown.endswith("\n"):
        click.echo()
    if len(shown) < len(text):
        output.warn(
            "Showing the first %d lines of %s; `hops files download` copies the whole file.",
            shown.count("\n") + (0 if shown.endswith("\n") else 1),
            remote_path,
        )


def _target_project(target: str) -> str | int:
    """A numeric ``--target`` is a project id, the way to pick one of several projects that share a name.

    It is sent as is: the target need not be a project the caller is a member of.
    """
    return int(target) if target.isdigit() else target


@files_group.command("share")
@click.argument("path")
@click.option(
    "--target",
    "target_project",
    required=True,
    help="Project name or id to share the dataset with.",
)
@click.option(
    "--permission",
    type=click.Choice(["READ_ONLY", "EDITABLE", "EDITABLE_BY_OWNERS"]),
    default="READ_ONLY",
    show_default=True,
    help="Permission for the target project. Feature-store datasets must be READ_ONLY.",
)
@click.pass_context
def dataset_share(
    ctx: click.Context, path: str, target_project: str, permission: str
) -> None:
    """Share a dataset with another project.

    Requires the **Data Owner** role in the active (source) project; the
    backend rejects the share otherwise.

    \f
    Args:
        ctx: Click context.
        path: HopsFS path of the dataset to share (e.g. `Resources/my_dir`).
        target_project: Name of the project to share with.
        permission: One of `READ_ONLY`, `EDITABLE`, `EDITABLE_BY_OWNERS`.
    """
    project = session.get_project(ctx)
    try:
        project.get_dataset_api().share(
            path, target_project=_target_project(target_project), permission=permission
        )
    except PermissionError as exc:
        raise click.ClickException(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not share '{path}': {exc}") from exc
    output.success(
        "✓ Shared %s with project '%s' (%s)", path, target_project, permission
    )


@files_group.command("unshare")
@click.argument("path")
@click.option(
    "--target",
    "target_project",
    required=True,
    help="Project name or id to revoke the share from.",
)
@click.pass_context
def dataset_unshare(ctx: click.Context, path: str, target_project: str) -> None:
    """Revoke a dataset share with another project.

    Requires the **Data Owner** role in the active (source) project.

    \f
    Args:
        ctx: Click context.
        path: HopsFS path of the dataset.
        target_project: Name of the project to revoke the share from.
    """
    project = session.get_project(ctx)
    try:
        project.get_dataset_api().unshare(
            path, target_project=_target_project(target_project)
        )
    except PermissionError as exc:
        raise click.ClickException(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not unshare '{path}': {exc}") from exc
    output.success("✓ Unshared %s from project '%s'", path, target_project)


@files_group.command("delete")
@click.argument("path")
@click.option("--yes", is_flag=True, help="Skip confirmation prompt.")
@click.pass_context
def dataset_remove(ctx: click.Context, path: str, yes: bool) -> None:
    """Remove a file or directory from HopsFS.

    \f
    Args:
        ctx: Click context.
        path: HopsFS path.
        yes: Skip confirmation when True.
    """
    if not yes:
        output.confirm(f"Remove '{path}' from HopsFS?")
    project = session.get_project(ctx)
    try:
        project.get_dataset_api().remove(path)
    except Exception as exc:  # noqa: BLE001
        raise click.ClickException(f"Could not delete '{path}': {exc}") from exc
    output.success("✓ Removed %s", path)
