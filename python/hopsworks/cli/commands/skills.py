"""``hops skills`` — discover the Hopsworks skills available to agents.

Skills are Markdown playbooks (``SKILL.md``) shipped in the repository and
grouped into bucket folders (``ml``, ``data``, ``dashboards``, ``agents``, ...).
This command discovers them dynamically from the skills directory, so the
listing can never drift from what actually ships — unlike a hand-maintained
table. ``hops context`` renders the same catalogue for LLM ingestion.
"""

from __future__ import annotations

import json
import os
import shlex
import time
from pathlib import Path

import click
from hopsworks._skill_catalogue import _collect_skills, _packaged_skills_dir
from hopsworks.cli import output, saved_skills, scaffold, session


def _skills_dir() -> Path | None:
    """Resolve the directory that holds the skill buckets.

    Resolution order: the ``HOPS_SKILLS_DIR`` override, then the source tree
    cloned into the terminal images, then the copy shipped inside this package.
    Inside a Hopsworks terminal the override points at the directory that merges
    the platform skills with the user's own, so the listing matches what the
    agents there actually load.
    The packaged copy is what an external ``pip install`` resolves to, and is
    the same tree a source checkout sees through the repo-root ``skills``
    symlink.

    Returns:
        The skills directory, or ``None`` when none can be found.
    """
    env = os.environ.get("HOPS_SKILLS_DIR")
    if env:
        candidate = Path(env).expanduser()
        return candidate if candidate.is_dir() else None

    checkout = Path("/opt/hopsworks-api/python/hopsworks/skills")
    return checkout if checkout.is_dir() else _packaged_skills_dir()


@click.group("skills")
def skills_group() -> None:
    """Hopsworks skills (Markdown playbooks) for agents."""


@skills_group.command("list")
@click.option("--bucket", default=None, help="Only show skills in this bucket.")
@click.pass_context
def skills_list(ctx: click.Context, bucket: str | None) -> None:
    """List the available skills, then your saved ones (bucket `saved`).

    \f
    Args:
        ctx: Click context.
        bucket: When given, restrict the listing to this bucket folder.
    """
    skills_dir = _skills_dir()
    if skills_dir is None:
        raise click.ClickException(
            "No skills directory found; set HOPS_SKILLS_DIR to override."
        )

    skills = _collect_skills(skills_dir)
    skills += _saved_records(ctx, {s["name"] for s in skills})
    if bucket:
        skills = [s for s in skills if s["bucket"] == bucket]

    if output.JSON_MODE:
        output.print_json(skills)
        return

    output.print_table(
        ["BUCKET", "SKILL", "DESCRIPTION"],
        [(s["bucket"], s["name"], output.first_line(s["description"])) for s in skills],
    )


@skills_group.command("info")
@click.argument("name")
@click.argument("file", required=False)
@click.pass_context
def skills_show(ctx: click.Context, name: str, file: str | None) -> None:
    """Print a skill's SKILL.md, or one of its files.

    FILE is relative to the skill's directory, such as references/data.md.
    A shipped skill wins over a saved one of the same name.

    \f
    Args:
        ctx: Click context.
        name: Skill name (frontmatter `name`) or folder name.
        file: A file inside the skill's directory, relative to it (references/data.md).
    """
    skills_dir = _skills_dir()
    if skills_dir is None:
        raise click.ClickException(
            "No skills directory found; set HOPS_SKILLS_DIR to override."
        )

    match = next(
        (
            s
            for s in _collect_skills(skills_dir)
            if name in (s["name"], s["frontmatter_name"])
        ),
        None,
    )
    if match is None:
        _show_saved(ctx, name, file)
        return

    path = Path(match["path"])
    if file:
        root = path.parent.resolve()
        path = (root / file).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            files = sorted(
                p.relative_to(root).as_posix()
                for p in root.rglob("*.md")
                if p.name != "SKILL.md"
            )
            raise click.ClickException(
                f"No file {file!r} in skill '{match['name']}'"
                + (f"; it has {', '.join(files)}." if files else ".")
            )

    if output.JSON_MODE:
        output.print_json({**match, "path": str(path), "body": path.read_text("utf-8")})
        return

    # On stdout: a pipe reads the skill's path from the second line.
    click.echo(f"# {match['name']}  ({match['bucket']})\n# {path}\n")
    click.echo(path.read_text("utf-8"))


def _saved_records(ctx: click.Context, shipped: set[str]) -> list[dict[str, str]]:
    """Return the saved skills as listing records, or none when not logged in.

    Args:
        ctx: Click context.
        shipped: The names of the shipped skills, which win over a saved one.

    Returns:
        Records in the shape of `_collect_skills`, bucket `saved`.
    """
    if not session.get_config(ctx).is_authenticated():
        return []
    try:
        project = session.get_project(ctx)
        saved = saved_skills.listing(
            project.get_dataset_api(), saved_skills.root(project)
        )
    except Exception as exc:  # noqa: BLE001 - the shipped listing stands without them
        output.info(
            "Your saved skills are not listed: %s", getattr(exc, "message", None) or exc
        )
        return []
    records = []
    for s in saved:
        shadowed = s["name"] in shipped
        records.append(
            {
                "bucket": "saved",
                "name": s["name"],
                "frontmatter_name": "",
                "description": (
                    f"(shadowed by the shipped skill {s['name']}: rename it) "
                    if shadowed
                    else ""
                )
                + s["description"],
                "path": f"{saved_skills.root(project)}/{s['name']}/SKILL.md",
                "saved": s["saved"],
            }
        )
    return records


def _show_saved(ctx: click.Context, name: str, file: str | None) -> None:
    """Print a saved skill's SKILL.md or one of its files.

    Args:
        ctx: Click context.
        name: The saved skill's name.
        file: A file of the skill, relative to its folder.

    Raises:
        ClickException: No shipped or saved skill has that name, or it has no such file.
    """
    if not session.get_config(ctx).is_authenticated():
        raise click.ClickException(f"Skill '{name}' not found; run `hops skills list`.")
    project = session.get_project(ctx)
    base = saved_skills.root(project)
    body = saved_skills.read_file(
        project.get_dataset_api(), base, name, file or "SKILL.md"
    )
    if body is None:
        raise click.ClickException(
            f"Skill '{name}' not found; run `hops skills list`."
            if not file
            else f"No file {file!r} in the saved skill '{name}'."
        )
    path = f"{base}/{name}/{file or 'SKILL.md'}"
    if output.JSON_MODE:
        output.print_json({"bucket": "saved", "name": name, "path": path, "body": body})
        return
    click.echo(f"# {name}  (saved)\n# {path}\n")
    click.echo(body)


@skills_group.command("add")
@click.argument("folder", type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.pass_context
def skills_add(ctx: click.Context, folder: Path) -> None:
    """Save a skill folder to your home, replacing one of that name.

    FOLDER holds SKILL.md (frontmatter name and description) and any files it
    links to. The skill lands in Users/<you>/.claude/skills/<name>, which only
    you read and write; `hops skills list` and `info` serve it, and Claude Code
    in your Hopsworks terminals loads it.

    \f
    Args:
        ctx: Click context.
        folder: The local skill folder.
    """
    skills_dir = _skills_dir()
    shipped = {s["name"] for s in _collect_skills(skills_dir)} if skills_dir else set()
    skill = saved_skills.check(folder, shipped)
    project = session.get_project(ctx)
    path = saved_skills.save(
        project.get_dataset_api(), saved_skills.root(project), folder, skill
    )
    if output.JSON_MODE:
        output.print_json({"name": skill["name"], "path": path})
        return
    output.success("✓ Saved the skill %s in %s", skill["name"], path)


@skills_group.command("remove")
@click.argument("name")
@click.pass_context
def skills_remove(ctx: click.Context, name: str) -> None:
    """Remove one of your saved skills.

    \f
    Args:
        ctx: Click context.
        name: The saved skill's name.

    Raises:
        ClickException: No saved skill has that name.
    """
    project = session.get_project(ctx)
    if not saved_skills.drop(
        project.get_dataset_api(), saved_skills.root(project), name
    ):
        raise click.ClickException(
            f"No saved skill '{name}'; run `hops skills list --bucket saved`."
        )
    if output.JSON_MODE:
        output.print_json({"name": name, "removed": True})
        return
    output.success("✓ Removed the saved skill %s", name)


# region install

# Inside a Hopsworks terminal the skills are served from the image and symlinked
# into every agent's skills directory. An external ``pip install hopsworks`` has
# no such wiring, so `hops skills install` copies the skills the package ships
# into the directory the chosen agent already looks in, under the repository
# being worked on. Skills rather than a table of contents in AGENTS.md: an agent
# loads a skill's name and description at startup and its body only when the
# task calls for it, whereas anything in AGENTS.md is loaded in full, every time.

# Where each agent looks for project-local skills. The directory-based ones
# mirror what the terminal images link in the user's home; copilot, pi and
# Hermes share the cross-agent .agents/skills, so one copy serves all three.
# opencode reads a config array instead of a conventional directory, so it gets
# a directory of its own plus a pointer to it in the project's opencode.json.
AGENT_SKILL_DIRS = {
    "claude": ".claude/skills",
    "codex": ".codex/skills",
    "copilot": ".agents/skills",
    "hermes": ".agents/skills",
    "opencode": ".opencode/skills",
    "pi": ".agents/skills",
}
OPENCODE_CONFIG = "opencode.json"

# Per-agent so that removing one agent's directory takes its bookkeeping with
# it, and so `hops setup`'s manifest never sees these paths as files it has
# stopped shipping.
SKILLS_MANIFEST = ".hops-skills.json"
# Seconds the saved skills' login and read may take: they are extras, and the shipped skills install without them.
SAVED_SKILLS_READ_SECONDS = 5


@skills_group.command("install")
@click.option(
    "--agent",
    "agents",
    type=click.Choice(sorted(AGENT_SKILL_DIRS)),
    multiple=True,
    default=("claude",),
    show_default=True,
    help="Coding agent to materialize skills for. Repeat for several.",
)
@click.option(
    "--dir",
    "target_dir",
    type=click.Path(file_okay=False),
    default=".",
    show_default=True,
    help="Repository root to materialize into.",
)
@click.option(
    "--force",
    is_flag=True,
    help="Overwrite skills you have edited.",
)
@click.pass_context
def skills_install(
    ctx: click.Context, agents: tuple[str, ...], target_dir: str, force: bool
) -> None:
    """Copy the Hopsworks skills and your saved ones into this repo.

    Your saved skills come along when you are logged in.

    Re-running updates a skill you have not edited, leaves one you have, and
    removes one this release no longer ships.

    \f
    Args:
        ctx: Click context.
        agents: Agents to materialize for.
        target_dir: Repository root to write into.
        force: Replace skills that differ from the shipped copy.

    Raises:
        ClickException: The target does not exist, or no skills are installed.
    """
    root = Path(target_dir).resolve()
    if not root.is_dir():
        raise click.ClickException(f"Target directory does not exist: {root}")

    # Deliberately the packaged copy, not `_skills_dir()`: inside a Hopsworks
    # terminal that resolves to the merged platform-and-user directory the
    # agents read, which is both flat and not ours to copy back out.
    source = _packaged_skills_dir()
    if source is None:
        raise click.ClickException(
            "This installation ships no skills. Reinstall with "
            "`uv pip install --upgrade hopsworks`."
        )

    payload = _read_skills(source)
    if not payload:
        raise click.ClickException(f"No skills found under {source}.")
    payload |= _read_saved(ctx, {rel.split("/", 1)[0] for rel in payload})

    results = {}
    by_dir: dict[str, scaffold.ScaffoldResult] = {}
    for agent in dict.fromkeys(agents):
        base = AGENT_SKILL_DIRS[agent]
        if base not in by_dir:
            by_dir[base] = scaffold.scaffold(
                root,
                {f"{base}/{rel}": body for rel, body in payload.items()},
                manifest=f"{base}/{SKILLS_MANIFEST}",
                force=force,
            )
        results[agent] = by_dir[base]
        if agent == "opencode":
            _register_opencode_path(root, base)

    for base, result in by_dir.items():
        _report([a for a in results if AGENT_SKILL_DIRS[a] == base], result)
    if "hermes" in results:
        # Hermes loads a repository's skills only once the repository is trusted.
        output.info(
            "Run `hermes skills trust %s` so Hermes loads them.", shlex.quote(str(root))
        )

    if output.JSON_MODE:
        output.print_json(
            {
                agent: {
                    "written": r.written,
                    "refreshed": r.refreshed,
                    "kept": r.kept,
                    "removed": r.removed,
                    "orphaned": r.orphaned,
                }
                for agent, r in results.items()
            }
        )


def _read_skills(source: Path) -> dict[str, str]:
    """Collect every shipped skill as agent-relative path to content.

    The bucket level is dropped: agents discover ``<skills>/<name>/SKILL.md``,
    so a directory of bucket directories finds nothing.
    Both the bucketed layout the package ships and a flat one are accepted,
    matching what ``hops skills list`` already tolerates.
    Each skill's ``references/`` and ``scripts/`` come along, since a SKILL.md
    links to them by relative path.

    Args:
        source: Directory holding the shipped skills.

    Returns:
        Mapping of ``<name>/<relative path>`` to file content.
    """
    payload: dict[str, str] = {}
    found = list(source.glob("*/*/SKILL.md")) + list(source.glob("*/SKILL.md"))
    for skill_md in sorted(found):
        skill_root = skill_md.parent
        for path in sorted(skill_root.rglob("*")):
            if not path.is_file():
                continue
            try:
                # Explicit, because the platform default is not UTF-8 everywhere:
                # on Windows it silently dropped every skill with a non-ASCII
                # character, which is most of them.
                body = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                # Skills are Markdown and Python; anything else is not ours to
                # copy blindly into someone's repository.
                continue
            rel = path.relative_to(skill_root).as_posix()
            payload[f"{skill_root.name}/{rel}"] = body
    return payload


def _read_saved(ctx: click.Context, shipped: set[str]) -> dict[str, str]:
    """Collect the user's saved skills as agent-relative path to content.

    Args:
        ctx: Click context.
        shipped: The shipped skill names, which win over a saved one.

    Returns:
        Mapping of ``<name>/<relative path>`` to content; empty when not logged in.
    """
    if not session.get_config(ctx).is_authenticated():
        return {}
    from hopsworks_common.client.base import request_deadline  # noqa: PLC0415

    payload: dict[str, str] = {}
    try:
        # Without a deadline an unreachable host holds the install for the client's whole retry window.
        with request_deadline(time.monotonic() + SAVED_SKILLS_READ_SECONDS):
            project = session.get_project(ctx)
            api, base = project.get_dataset_api(), saved_skills.root(project)
            for skill in saved_skills.listing(api, base):
                if skill["name"] in shipped:
                    continue
                for rel, body in saved_skills.files(api, base, skill["name"]).items():
                    payload[f"{skill['name']}/{rel}"] = body
    except Exception as exc:  # noqa: BLE001 - the shipped skills install without them
        output.info(
            "Your saved skills are not installed: %s",
            getattr(exc, "message", None) or exc,
        )
        return {}
    return payload


def _register_opencode_path(root: Path, skills_dir: str) -> bool:
    """Add ``skills_dir`` to ``skills.paths`` in the project's opencode.json.

    opencode takes skill locations from a config array rather than a
    conventional directory, so materializing the files is not enough on its
    own. Other keys in the file are preserved.

    Args:
        root: Repository root.
        skills_dir: Root-relative directory the skills were written to.

    Returns:
        True when the file was modified.

    Raises:
        ClickException: The file exists but is not a JSON object.
    """
    config_path = root / OPENCODE_CONFIG
    data: dict = {}
    if config_path.exists():
        try:
            data = json.loads(config_path.read_text(encoding="utf-8") or "{}")
        except json.JSONDecodeError as exc:
            raise click.ClickException(
                f"Could not parse {OPENCODE_CONFIG}: {exc}. Fix or delete it and retry."
            ) from exc
    if not isinstance(data, dict):
        raise click.ClickException(f"{OPENCODE_CONFIG} must be a JSON object.")

    skills = data.setdefault("skills", {})
    paths = skills.setdefault("paths", [])
    if skills_dir in paths:
        return False
    paths.append(skills_dir)
    config_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    output.success("✓ Registered %s in %s", skills_dir, OPENCODE_CONFIG)
    return True


def _report(agents: list[str], result: scaffold.ScaffoldResult) -> None:
    """Print one line per skills directory, naming only the counts that are non-zero."""
    parts = []
    for label, paths in (
        ("added", result.written),
        ("updated", result.refreshed),
        ("removed", result.removed),
        ("kept yours", result.kept + result.orphaned),
    ):
        if paths:
            parts.append(f"{len(paths)} {label}")
    names = ", ".join(agents)
    target = AGENT_SKILL_DIRS[agents[0]]
    if parts:
        output.success("✓ %s: %s in %s/", names, ", ".join(parts), target)
    else:
        output.info("= %s: already up to date in %s/", names, target)


# endregion
