"""Tests for ``hops skills``: skill discovery, and the shipped skills themselves."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from click.testing import CliRunner
from hopsworks.cli.main import cli


SKILLS_ROOT = Path(__file__).resolve().parents[2] / "hopsworks" / "skills"


SKILL = """---
name: hops-demo
description: Demonstrates a thing.
---

Body.
"""


def _write(root, relative, body=SKILL):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def test_list_reads_the_bucketed_layout(tmp_path, monkeypatch):
    _write(tmp_path, "data/hops-demo/SKILL.md")
    monkeypatch.setenv("HOPS_SKILLS_DIR", str(tmp_path))

    result = CliRunner().invoke(cli, ["skills", "list"])

    assert result.exit_code == 0, result.output
    assert "hops-demo" in result.output
    assert "data" in result.output


def test_list_reads_the_flat_layout(tmp_path, monkeypatch):
    # A user's project home holds skills flat, because one level is what a
    # coding agent discovers. Pointed at that directory, the listing has to
    # show what they actually have rather than nothing at all.
    _write(tmp_path, "hops-demo/SKILL.md")
    monkeypatch.setenv("HOPS_SKILLS_DIR", str(tmp_path))

    result = CliRunner().invoke(cli, ["skills", "list", "--json"])

    assert result.exit_code == 0, result.output
    skills = json.loads(result.output)
    assert [s["name"] for s in skills] == ["hops-demo"]
    assert skills[0]["bucket"] == ""


def test_info_prints_a_file_of_the_skill(tmp_path, monkeypatch):
    _write(tmp_path, "data/hops-demo/SKILL.md")
    _write(tmp_path, "data/hops-demo/references/part.md", "The part.\n")
    _write(tmp_path, "data/secret.md", "Outside the skill.\n")
    monkeypatch.setenv("HOPS_SKILLS_DIR", str(tmp_path))

    done = CliRunner().invoke(
        cli, ["skills", "info", "hops-demo", "references/part.md"]
    )
    assert done.exit_code == 0, done.output
    assert "The part." in done.output and "Body." not in done.output

    for wrong in ("references/none.md", "../secret.md"):
        done = CliRunner().invoke(cli, ["skills", "info", "hops-demo", wrong])
        assert done.exit_code != 0
        assert "it has references/part.md" in done.output
        assert "Outside" not in done.output


@pytest.mark.parametrize(
    "skill_md", sorted(SKILLS_ROOT.glob("*/*/SKILL.md")), ids=lambda p: p.parent.name
)
def test_shipped_skill_frontmatter_loads_in_every_agent(skill_md):
    # Agents disagree about how strict a YAML parser to use, and the lenient
    # ones hide breakage. An unquoted value containing ": " is a nested mapping
    # to a strict parser, so a description like "Knowledge skill: the sidebar"
    # loads under claude and fails the whole file under copilot with
    # "mapping values are not allowed in this context".
    #
    # Checked by rule rather than by parsing, because no YAML library is a hard
    # dependency of this package: PyYAML is only present transitively and only
    # on some interpreter versions, so importing it would make this test pass by
    # being skipped on exactly the runs that matter.
    text = skill_md.read_text(encoding="utf-8")
    match = re.match(r"---\n(.*?)\n---\n", text, re.S)
    assert match, f"{skill_md} has no frontmatter block"

    fields = {}
    for line in match.group(1).split("\n"):
        field = re.match(r"([A-Za-z][\w-]*): (.*)$", line)
        if not field:
            continue
        key, value = field.group(1), field.group(2).strip()
        fields[key] = value
        quoted = len(value) > 1 and value[0] == value[-1] and value[0] in "\"'"
        assert quoted or ": " not in value, (
            f"{skill_md} field {key!r} is an unquoted value containing ': ', "
            f"which a strict YAML parser reads as a nested mapping. Rephrase it "
            f"or quote the value."
        )

    assert fields.get("name"), f"{skill_md} has no name"
    assert fields.get("description"), f"{skill_md} has no description"
    # The directory name is how every agent addresses the skill.
    assert fields["name"] == skill_md.parent.name, (
        f"{skill_md} declares name={fields['name']!r} but lives in "
        f"{skill_md.parent.name!r}"
    )


def test_every_skill_file_a_playbook_cites_exists():
    cite = re.compile(r"hops skills info (hops-[a-z-]+) (references/[\w./-]+)")
    texts = [
        *(SKILLS_ROOT.parent / "cli" / "templates").glob("*.md"),
        *SKILLS_ROOT.rglob("*.md"),
    ]
    cited = {m.groups() for p in texts for m in cite.finditer(p.read_text("utf-8"))}
    assert cited
    folders = {p.parent.name: p.parent for p in SKILLS_ROOT.glob("*/*/SKILL.md")}
    missing = [(s, f) for s, f in cited if not (folders[s] / f).is_file()]
    assert not missing


def test_info_puts_its_path_header_on_stdout_for_a_pipe(tmp_path, monkeypatch):
    path = _write(tmp_path, "data/hops-demo/SKILL.md")
    monkeypatch.setenv("HOPS_SKILLS_DIR", str(tmp_path))

    done = CliRunner().invoke(cli, ["skills", "info", "hops-demo"])
    assert done.exit_code == 0, done.output
    lines = done.stdout.splitlines()
    assert lines[0].startswith("# hops-demo")
    assert lines[1] == f"# {path}"


def test_playbook_mounts_named_tables_read_in_place_and_previews_crm_tables():
    root = SKILLS_ROOT.parents[2]
    playbooks = [
        root / ".claude" / "commands" / "hops.md",
        SKILLS_ROOT.parent / "cli" / "templates" / "hops.md",
    ]
    for p in playbooks:
        text = " ".join(p.read_text("utf-8").split())
        assert "is mounted as an external feature group" in text, p
        assert (
            "A CRM, Google Sheets or REST table cannot be mounted: preview it with `hops datasource preview <source> --table <t>`"
            in text
        ), p
    skill = " ".join(
        (SKILLS_ROOT / "data" / "hops-data-sources" / "SKILL.md")
        .read_text("utf-8")
        .split()
    )
    assert "These sources cannot be mounted" in skill
    assert "`hops datasource preview` reads a named table's rows here" in skill


def test_playbook_asks_one_question_after_a_connect():
    root = SKILLS_ROOT.parents[2]
    for p in [
        root / ".claude" / "commands" / "hops.md",
        SKILLS_ROOT.parent / "cli" / "templates" / "hops.md",
    ]:
        text = " ".join(p.read_text("utf-8").split())
        for option in (
            "**Mount as data table**",
            "**Ingest into Hopsworks** (a full copy",
            "naming the tables in the question",
            "then always ask, before any analysis",
            "**Analyze the tables**",
            "**Not now**",
        ):
            assert option in text, (p, option)
        assert "Preview all tables" not in text, p


@pytest.mark.parametrize(
    "name", ["hops", "hops-build", "hops-gold", "hops-silver", "hops-bronze"]
)
def test_playbook_asks_a_follow_up_only_after_the_answer_it_depends_on(name):
    root = SKILLS_ROOT.parents[2]
    for p in [
        root / ".claude" / "commands" / f"{name}.md",
        SKILLS_ROOT.parent / "cli" / "templates" / f"{name}.md",
    ]:
        text = " ".join(p.read_text("utf-8").split())
        assert (
            "applies only after some answers of another waits for that answer" in text
        ), p


def test_app_deploy_waits_for_the_users_yes():
    root = SKILLS_ROOT.parents[2]
    for d in [root / ".claude" / "agents", SKILLS_ROOT.parent / "cli" / "templates"]:
        text = " ".join((d / "hops-app-builder.md").read_text("utf-8").split())
        assert "`deploy: no` (the default) stops before the deploy step" in text, d
        assert (
            "only with `deploy: yes`, deploy" in text
            and "with `deploy: yes` only, `hops app deploy" in text
        ), d
    for d in [root / ".claude" / "commands", SKILLS_ROOT.parent / "cli" / "templates"]:
        text = " ".join((d / "hops-piece-app.md").read_text("utf-8").split())
        assert (
            'whether to deploy it to Hopsworks, never marked "(Recommended)"' in text
        ), d
        assert "spawn **hops-app-builder** with `action: deploy`" in text, d


# Hopsable prod turn 334, 2026-12-02: an app scored with a model's coefficients copied into its code.
def test_app_predicts_through_a_deployment_and_embeds_a_model_only_through_its_feature_view():
    app = SKILLS_ROOT / "dashboards" / "hops-app"
    data = " ".join((app / "references" / "data.md").read_text("utf-8").split())
    assert "**A model's predictions** come from its deployment by default" in data
    assert (
        "Embed the model only where it has no deployment (a batch system's what-if score) "
        "or the user asks, and only through its feature view" in data
    )
    assert (
        "Never copy a model's coefficients or weights into the app's code, "
        "and never keep a model file in the app's folder." in data
    )
    skill = " ".join((app / "SKILL.md").read_text("utf-8").split())
    assert "embeds a downloaded model to predict locally" not in skill
    assert (
        "predicts through the model's deployment (an embedded model only through its feature view)"
        in skill
    )


# An agent reads a skill file or a playbook whole, in one tool call. Agent hosts cut long tool
# output (Hopsable keeps the first 8,000 and the last 24,000 characters), so each file stays at
# 24,000 characters or less, which leaves room for another command's output in the same call.
READ_WHOLE_BUDGET = 24_000


def test_every_skill_file_and_playbook_is_read_whole():
    templates = SKILLS_ROOT.parent / "cli" / "templates"
    files = [*SKILLS_ROOT.rglob("*.md"), *templates.glob("*.md")]
    over = {
        str(p.relative_to(SKILLS_ROOT.parent)): n
        for p in files
        if (n := len(p.read_text("utf-8"))) > READ_WHOLE_BUDGET
    }
    assert not over, (
        f"over {READ_WHOLE_BUDGET} characters, move detail into references/: {over}"
    )


# A feature store schema is `<backing name>_featurestore` and the backing name can start with a
# digit, so Trino reads it unquoted as a syntax error. Every SQL text names it in double quotes.
UNQUOTED_STORE = re.compile(
    r"""(?:\b(?:delta|hudi|hive|iceberg)|\})\.(?:
        (?:<[^>]*>|\w*)_featurestore\b(?!\.db)
        | \{(?:schema|store)\}
        | <(?:feature_store|store)>
    )""",
    re.VERBOSE,
)


def test_no_skill_or_playbook_names_a_feature_store_in_sql_without_double_quotes():
    templates = SKILLS_ROOT.parent / "cli" / "templates"
    files = [
        p
        for p in [*SKILLS_ROOT.rglob("*"), *templates.glob("*.md")]
        if p.is_file() and p.suffix in {".md", ".py", ".js", ".sql", ".yaml"}
    ]
    found = {
        f"{p.relative_to(SKILLS_ROOT.parent)}:{n}"
        for p in files
        for n, line in enumerate(p.read_text("utf-8").splitlines(), 1)
        # `hops trino tables|columns` quote each part of their argument themselves.
        if UNQUOTED_STORE.search(line)
        and not re.match(r"\s*hops trino (tables|columns) ", line)
    }
    assert not found, (
        f'quote the schema, delta."<backing name>_featurestore".<table>: {found}'
    )


# A project's display name is not a path component: HopsFS and the feature store are named by the
# backing name. `<project>_Training_Datasets` is not matched: the server names that folder by display name.
DISPLAY_NAME_PATH = re.compile(
    r"/Projects/(?:\{project(?:\.name|_name)\}|<(?:p|proj|project|project_name|project name|this project)>)"
    r"|\{project(?:\.name|_name)(?:\.lower\(\))?\}_featurestore"
    r"|<(?:p|proj|project|project_name|project name)>_featurestore"
)


def test_no_skill_template_or_playbook_builds_a_path_from_the_display_name():
    root = SKILLS_ROOT.parent
    claude = root.parent.parent / ".claude"
    files = [
        p
        for base in (SKILLS_ROOT, root / "cli" / "templates", claude)
        if base.is_dir()
        for p in base.rglob("*")
        if p.is_file() and p.suffix in {".md", ".py", ".js", ".sql", ".yaml"}
    ]
    found = {
        f"{p.name}:{n}"
        for p in files
        for n, line in enumerate(p.read_text("utf-8").splitlines(), 1)
        if DISPLAY_NAME_PATH.search(line)
    }
    assert not found, f"use /Projects/<backing name>, project.backing_name: {found}"


def test_the_hops_skill_says_a_sql_mount_always_passes_its_schema():
    # Without --features Hopsworks runs the source query to read the schema (HABLE-351).
    for skill in (
        SKILLS_ROOT.parent / "cli" / "templates" / "SKILL.md",
        SKILLS_ROOT.parent.parent.parent / ".claude" / "skills" / "hops" / "SKILL.md",
    ):
        text = skill.read_text("utf-8")
        assert "Always pass `--features" in text, skill
        assert "`--features` is optional" not in text, skill
