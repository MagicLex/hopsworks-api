"""A user's saved skills: Agent Skills folders in their home directory of the project.

A saved skill is ``<home>/.claude/skills/<name>/SKILL.md`` plus the files beside
it, in the user's private home (``Project.home_path``), where only that member
reads and writes. ``index.json`` beside the folders holds each skill's name,
description and save time, so a reader lists every skill with one file read;
``add`` and ``remove`` keep it current. A folder made another way (an agent in a
Hopsworks terminal writing ``.claude/skills`` directly) is still listed, from
its own ``SKILL.md``.
"""

from __future__ import annotations

import datetime
import json
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

import click
from hopsworks._skill_catalogue import _parse_frontmatter


SAVED_DIR = ".claude/skills"
INDEX = "index.json"
# The Agent Skills limits: Claude Code and the Agent SDK load a skill only within them.
NAME = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
MAX_DESCRIPTION = 1024
MAX_BODY_LINES = 500
MAX_FILES = 20
MAX_FILE_BYTES = 256 * 1024


# Hopsworks answers a read of a missing file with HTTP 400 and this code, not 404.
PATH_NOT_FOUND = 110018


def _content(api: Any, path: str) -> bytes | None:
    """Read a file's bytes, or ``None`` when the file does not exist.

    Args:
        api: The project's ``DatasetApi``.
        path: The file's HopsFS path.

    Returns:
        The bytes, or ``None``.
    """
    from hopsworks_common.client.exceptions import RestAPIError

    try:
        found = api.read_content(path)
    except RestAPIError as exc:
        if exc.error_code == PATH_NOT_FOUND:
            return None
        raise
    return None if found is None else found.content


def root(project: Any) -> str:
    """Return the HopsFS folder that holds the user's saved skills.

    Args:
        project: The logged-in SDK project.

    Returns:
        The absolute HopsFS path.
    """
    return f"{project.home_path}/{SAVED_DIR}"


def check(folder: Path, shipped: set[str]) -> dict[str, str]:
    """Check a local skill folder before it is saved.

    Args:
        folder: The folder holding ``SKILL.md`` and its files.
        shipped: The names of the skills this installation ships.

    Returns:
        The skill's ``name`` and ``description``.

    Raises:
        ClickException: The folder breaks a rule, with the rule named.
    """
    skill_md = folder / "SKILL.md"
    if not skill_md.is_file():
        raise click.ClickException(f"No SKILL.md in {folder}.")
    front = _parse_frontmatter(skill_md)
    name, description = front["name"], front["description"]
    if not NAME.match(name):
        raise click.ClickException(
            f"SKILL.md needs a frontmatter name of lowercase letters, digits and hyphens, at most 64 characters; it has {name!r}."
        )
    if name in shipped:
        raise click.ClickException(
            f"`{name}` is a skill Hopsworks ships: pick another name."
        )
    if not description:
        raise click.ClickException(
            "SKILL.md needs a frontmatter description: what the skill covers and when to use it."
        )
    if len(description) > MAX_DESCRIPTION:
        raise click.ClickException(
            f"The description has {len(description)} characters; at most {MAX_DESCRIPTION}."
        )
    lines = len(skill_md.read_text(encoding="utf-8").splitlines())
    if lines > MAX_BODY_LINES:
        raise click.ClickException(
            f"SKILL.md has {lines} lines; at most {MAX_BODY_LINES}: move detail into files beside it."
        )
    files = [p for p in folder.rglob("*") if p.is_file()]
    if len(files) > MAX_FILES:
        raise click.ClickException(
            f"The folder has {len(files)} files; at most {MAX_FILES}."
        )
    for path in files:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise click.ClickException(
                f"{path.relative_to(folder)} is over {MAX_FILE_BYTES // 1024} KiB."
            )
        try:
            path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise click.ClickException(
                f"{path.relative_to(folder)} is not UTF-8 text: a skill holds text only."
            ) from exc
    return {"name": name, "description": description}


def read_index(api: Any, base: str) -> list[dict[str, str]]:
    """Read ``index.json``, or an empty list when there is none.

    Args:
        api: The project's ``DatasetApi``.
        base: The saved skills folder.

    Returns:
        The index entries.
    """
    found = _content(api, f"{base}/{INDEX}")
    if found is None:
        return []
    try:
        entries = json.loads(found)
    except (TypeError, ValueError):
        return []
    return (
        [e for e in entries if isinstance(e, dict) and e.get("name")]
        if isinstance(entries, list)
        else []
    )


def write_index(api: Any, base: str, entries: list[dict[str, str]]) -> None:
    """Replace ``index.json`` with ``entries``, sorted by name.

    Args:
        api: The project's ``DatasetApi``.
        base: The saved skills folder.
        entries: The index entries.
    """
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / INDEX
        path.write_text(
            json.dumps(sorted(entries, key=lambda e: e["name"]), indent=2) + "\n",
            encoding="utf-8",
        )
        api.upload(str(path), base, overwrite=True)


def listing(api: Any, base: str) -> list[dict[str, str]]:
    """List the saved skills: the index, plus any folder it does not name.

    Args:
        api: The project's ``DatasetApi``.
        base: The saved skills folder.

    Returns:
        Records with ``name``, ``description`` and ``saved`` (empty for a folder made without ``add``).
    """
    if not api.exists(base):
        return []
    folders = {
        p.rstrip("/").rsplit("/", 1)[-1]
        for p in api.list(base)
        if not p.endswith(INDEX)
    }
    indexed = {e["name"]: e for e in read_index(api, base) if e["name"] in folders}
    for name in sorted(folders - set(indexed)):
        head = read_file(api, base, name, "SKILL.md")
        if head is None:
            continue
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "SKILL.md"
            path.write_text(head, encoding="utf-8")
            front = _parse_frontmatter(path)
        indexed[name] = {"name": name, "description": front["description"], "saved": ""}
    return [indexed[n] for n in sorted(indexed)]


def read_file(api: Any, base: str, name: str, file: str) -> str | None:
    """Read one file of a saved skill.

    Args:
        api: The project's ``DatasetApi``.
        base: The saved skills folder.
        name: The skill's name.
        file: A path relative to the skill's folder.

    Returns:
        The text, or ``None`` when the file does not exist.

    Raises:
        ClickException: The path leaves the skill's folder.
    """
    parts = Path(file).parts
    if Path(file).is_absolute() or ".." in parts:
        raise click.ClickException(f"{file!r} is outside the skill's folder.")
    found = _content(api, f"{base}/{name}/{Path(file).as_posix()}")
    return None if found is None else found.decode("utf-8")


def save(api: Any, base: str, folder: Path, skill: dict[str, str]) -> str:
    """Upload a checked folder as the saved skill ``skill['name']``, replacing its files.

    Args:
        api: The project's ``DatasetApi``.
        base: The saved skills folder.
        folder: The checked local folder.
        skill: Its ``name`` and ``description``.

    Returns:
        The HopsFS path of the saved skill.
    """
    from hopsworks.cli.commands.files import makedirs

    makedirs(api, base)
    name = skill["name"]
    with tempfile.TemporaryDirectory() as tmp:
        # Uploaded under the skill's name, whatever the local folder is called.
        staged = Path(tmp) / name
        shutil.copytree(folder, staged)
        api.upload(str(staged), base, overwrite=True)
    saved = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    entries = [e for e in read_index(api, base) if e["name"] != name]
    write_index(
        api,
        base,
        [*entries, {"name": name, "description": skill["description"], "saved": saved}],
    )
    return f"{base}/{name}"


def drop(api: Any, base: str, name: str) -> bool:
    """Remove a saved skill's folder and its index entry.

    Args:
        api: The project's ``DatasetApi``.
        base: The saved skills folder.
        name: The skill's name.

    Returns:
        ``True`` if a folder or an index entry was removed.
    """
    path = f"{base}/{name}"
    removed = False
    if api.exists(path):
        api.remove(path)
        removed = True
    entries = read_index(api, base)
    kept = [e for e in entries if e["name"] != name]
    if len(kept) != len(entries):
        write_index(api, base, kept)
        removed = True
    return removed


def files(api: Any, base: str, name: str) -> dict[str, str]:
    """Read every file of a saved skill.

    Args:
        api: The project's ``DatasetApi``.
        base: The saved skills folder.
        name: The skill's name.

    Returns:
        Mapping of the path relative to the skill's folder to its text.
    """
    from hopsworks_common.core import inode

    found: dict[str, str] = {}
    pending = [""]
    while pending and len(found) < MAX_FILES:
        rel = pending.pop()
        _, entries = api._list_dataset_path(
            f"{base}/{name}/{rel}".rstrip("/"), inode.Inode
        )
        for e in entries:
            child = f"{rel}/{e.name}".lstrip("/")
            if e.dir:
                pending.append(child)
            else:
                body = read_file(api, base, name, child)
                if body is not None:
                    found[child] = body
    return found
