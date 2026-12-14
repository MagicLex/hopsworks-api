"""The /hops software factories: the command, the agents, and the files the skills ship.

The skills carry programs that end up running in users' ML systems (the system
template, the synthetic data generator, the dashboard program, the app
skeleton), so they are tested here like code, offline.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import textwrap
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import quote

import click
import numpy as np
import pytest
from click.testing import CliRunner
from hopsworks.cli import scaffold
from hopsworks.cli.main import cli


yaml = pytest.importorskip("yaml")

needs_cluster_python = pytest.mark.skipif(
    sys.version_info < (3, 11),
    reason="the system code runs on the cluster's Python 3.13 and imports datetime.UTC",
)

SKILLS = Path(scaffold.__file__).resolve().parents[1] / "skills"
TEMPLATES = Path(scaffold.__file__).resolve().parent / "templates"
REQS = SKILLS / "ml" / "hops-reqs" / "references"
TEMPLATE = REQS / "system_template"
EXAMPLE = REQS / "example-system.yaml"
GENERATOR = SKILLS / "data" / "hops-synthetic-data" / "references" / "generator.py"
DASHBOARD = (
    SKILLS / "dashboards" / "hops-superset" / "references" / "dashboard_program.py"
)
APP = SKILLS / "dashboards" / "hops-app" / "references" / "app_skeleton"
APP_EXAMPLE = SKILLS / "dashboards" / "hops-app" / "references" / "app_example"
TRINO_JS = SKILLS / "dashboards" / "hops-app" / "references" / "trino_js"
ENTRYPOINTS = [
    TEMPLATE / "src" / "slug_pkg" / "evaluate.py",
    TEMPLATE / "src" / "slug_pkg" / "feature_pipeline.py",
    TEMPLATE / "src" / "slug_pkg" / "training_pipeline.py",
    TEMPLATE / "src" / "slug_pkg" / "inference_pipeline.py",
    TEMPLATE / "benchmarks" / "benchmark_inference.py",
    TEMPLATE / "tests" / "run_integration.py",
    GENERATOR,
]


def _load(path: Path, name: str | None = None):
    spec = importlib.util.spec_from_file_location(name or path.stem, path)
    module = importlib.util.module_from_spec(spec)
    # Registered first, so pydantic can resolve a model's postponed annotations.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _example() -> dict:
    return yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))


def _validate(doc: dict) -> list[str]:
    return _load(TEMPLATE / "tests" / "unit" / "test_system_yaml.py").validate(doc)


# region The command and the agents


COMMANDS = [
    "hops.md",
    "hops-ml.md",
    "hops-build.md",
    "hops-bronze.md",
    "hops-silver.md",
    "hops-gold.md",
    "hops-semantic-layer.md",
    "hops-piece-dashboard.md",
    "hops-piece-notebook.md",
    "hops-piece-app.md",
    "hops-piece-agent.md",
    "hops-piece-first-result.md",
]
AGENTS = {
    # The ML agents inherit the model of /hops-build, the session's own.
    "hops-train-agent": None,
    "hops-infer-agent": None,
    # Spawned from /hops, which runs on Haiku: inheriting would build on Haiku too.
    "hops-dashboard-builder": "opus",
    "hops-app-builder": "opus",
    "hops-data-builder": "opus",
    "hops-features-builder": "opus",
    "hops-model-builder": "opus",
    "hops-infer-builder": "opus",
    "hops-deploy-builder": "opus",
    "hops-agent-builder": "opus",
}
# Spawned by /hops for one piece built outside an ML system; /hops-build builds its own.
ONE_PIECE = {
    "hops-data-builder",
    "hops-features-builder",
    "hops-model-builder",
    "hops-infer-builder",
    "hops-deploy-builder",
    "hops-agent-builder",
}


def _front(name: str) -> dict:
    return yaml.safe_load(
        (TEMPLATES / name).read_text(encoding="utf-8").split("---")[1]
    )


def test_the_cli_bundle_ships_every_command_and_agent_and_retires_fti():
    files = scaffold.build_files(internal=True, project="p")
    for command in COMMANDS:
        assert f".claude/commands/{command}" in files
    for agent in AGENTS:
        assert f".claude/agents/{agent}.md" in files
    assert not any("hops-fti" in path for path in files)
    assert not (TEMPLATES / "hops-fti.md").exists()


@pytest.mark.parametrize(("name", "model"), sorted(AGENTS.items()))
def test_agent_definitions_use_the_subagent_frontmatter(name, model):
    front = _front(f"{name}.md")
    assert front["name"] == name
    # `tools` is the key Claude Code reads for subagents; `allowed-tools` is ignored there.
    assert "allowed-tools" not in front
    assert set(front["tools"].split(", ")) == {
        "Read",
        "Grep",
        "Glob",
        "Edit",
        "Write",
        "Bash",
    }
    assert front.get("model") == model
    assert "never asks the user" in front["description"]


def test_the_menu_runs_on_haiku_and_hands_every_build_to_a_stronger_agent():
    front = _front("hops.md")
    text = (TEMPLATES / "hops.md").read_text(encoding="utf-8")
    assert front["model"] == "haiku"
    assert "AskUserQuestion" in text
    for section in ("## Explore", "## Status"):
        assert section in text
    for piece, section in (
        ("dashboard", "## Dashboard"),
        ("notebook", "## Notebook"),
        ("app", "## App"),
        ("agent", "## Agent"),
    ):
        name = f"hops-piece-{piece}.md"
        assert _front(name)["model"] == "haiku"
        assert section in (TEMPLATES / name).read_text(encoding="utf-8")
        assert f"`hops-piece-{piece}`" in text or f"`/hops-piece-{piece}`" in text
    assert "hops-dashboard-builder" in text and "hops-app-builder" in text
    assert "## Pieces" in text
    for agent in ONE_PIECE:
        assert agent in text
    assert "`/hops-ml`" in text
    # The menu carries no build instructions of its own.
    for build_step in ("hops app create", "dashboard_program.py", "system_template"):
        assert build_step not in text
    # State the first menu needs is injected, not fetched by a tool call.
    assert "!`ls -d */system.yaml" in text


def test_every_next_step_offer_has_a_data_pipeline_and_a_notebook():
    text = (TEMPLATES / "hops.md").read_text(encoding="utf-8")
    rules = " ".join(text.split("## Rules", 1)[1].split("\n## ", 1)[0].split())
    assert "**Build a data pipeline over it**" in rules
    assert "**Explore it in a notebook**" in rules
    assert "**Build a semantic layer using selected tables**" in rules
    assert "`multiSelect`: **All** first" in rules
    # Explore and Pieces offer through that rule, with no list of their own.
    text = " ".join(text.split())
    assert text.count("next-step offer (Rules") == 2
    assert "offer the next step" not in text


def test_the_interview_runs_on_haiku_and_records_every_answer_as_it_goes():
    front = _front("hops-ml.md")
    text = (TEMPLATES / "hops-ml.md").read_text(encoding="utf-8")
    assert front["model"] == "haiku"
    assert "AskUserQuestion" in text and "set.py" in text
    for branch in ("### Batch", "### Real-time", "### Agentic", "### Data sources"):
        assert branch in text
    # The interview builds nothing: that is /hops-build, on the session model.
    assert "`/hops-build`" in text
    for agent in AGENTS:
        assert agent not in text
    assert "### train" not in text
    assert "!`hops fg list" in text and "!`hops datasource list" in text


def test_the_first_question_offers_a_description_or_an_example_system():
    text = (TEMPLATES / "hops-ml.md").read_text(encoding="utf-8")
    assert "**Start a new ML system (Recommended)**" in text
    assert "**Build an example ML system**" in text
    labels = {
        slug: entry["label"]
        for slug, entry in yaml.safe_load(
            (REQS / "example-systems.yaml").read_text(encoding="utf-8")
        ).items()
    }
    assert labels == {
        "churn-example": "Churn: which customers will cancel next month (batch)",
        "recs-example": "Personalized recommendations: the products each shopper is likely to buy next (real-time)",
        "fraud-example": "Credit card fraud: flags fraudulent card transactions as they happen, from streaming features (real-time)",
        "debitcard-example": "Debit card fraud: scores how unusual each card's last hour is, from dbt batch features and Spark streaming features (real-time)",
        "gis-example": "GIS military infrastructure finder: outlines aircraft, ships and harbours on a map of Sweden with a pretrained YOLO model (real-time)",
        "helpdesk-example": "Help desk agent: answers support questions from your documents and the customer's recent events (agentic)",
        "run-example": "Hops Run with Kumo Tabular: a racing game flown by NVIDIA's pretrained in-context classifier, served as a deployment (real-time)",
        "leasing-example": "Gardening machine leasing: XGBoost and NVIDIA Kumo Tabular decide from a feature view's custom transformations, retrained on simulated outcomes (real-time)",
    }
    for slug in labels:
        assert f"`{slug}`" in text
    assert "--example <example>" in text
    assert "`app.wanted` is recorded, never ask" in _build_text()


def test_an_example_system_records_synthetic_data_and_an_app(tmp_path):
    target = _load(REQS / "new_system.py").create(tmp_path / "churn-example")
    done = _set(
        target,
        "schema_version=1",
        "system={name: Churn next month, slug: churn-example, status: draft, "
        "example: churn-example, target: {cluster: c, project: p, stage: development}}",
        "requirements.status=pending",
        "requirements.system_type=batch",
        "requirements.sla.batch={cadence: daily}",
        "requirements.data_sources+={name: customers, kind: synthetic, shape: batch, "
        "status: needs_generation}",
        "requirements.data_sources+={name: usage_events, kind: synthetic, "
        "shape: events, status: needs_generation}",
        "data.customers.generator.story=5,000 telco customers",
        "data.status=pending",
        "requirements.consumers=ui",
        "app={wanted: true, kind: query_ui, name: churn-example-app, status: pending}",
    )
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize(
    "example",
    [
        "churn-example",
        "recs-example",
        "fraud-example",
        "debitcard-example",
        "helpdesk-example",
        "gis-example",
        "run-example",
        "leasing-example",
    ],
)
def test_every_example_creates_a_valid_system(tmp_path, example):
    new_system = _load(REQS / "new_system.py")
    target = new_system.create(tmp_path / example, example)
    done = _set(target, "system.target={cluster: c, project: p, stage: development}")
    assert done.returncode == 0, done.stderr
    # An example built on reference code names a directory the skills ship.
    reference = yaml.safe_load((target / "system.yaml").read_text())[
        "requirements"
    ].get("reference_code")
    if reference:
        prefix = "<hops-reqs>/references/"
        assert (
            reference.startswith(prefix) and (REQS / reference[len(prefix) :]).is_dir()
        )
    doc = yaml.safe_load((target / "system.yaml").read_text(encoding="utf-8"))
    assert doc["system"]["example"] == example
    assert doc["app"]["wanted"] is True



def _build_text() -> str:
    """/hops-build: its command and the parts it reads from hops-reqs/references."""
    parts = sorted(REQS.glob("build-*.md"))
    return "\n".join(
        p.read_text(encoding="utf-8") for p in [TEMPLATES / "hops-build.md", *parts]
    )


def test_the_build_names_each_part_where_it_is_read():
    core = (TEMPLATES / "hops-build.md").read_text(encoding="utf-8")
    parts = sorted(p.name for p in REQS.glob("build-*.md"))
    assert parts == ["build-edits.md", "build-phases.md", "build-reqs.md"]
    for part in parts:
        assert f"read `hops skills info hops-reqs references/{part}`" in core, part


def test_the_builder_runs_on_the_session_model():
    front = _front("hops-build.md")
    text = _build_text()
    assert "model" not in front
    assert "argument-hint" in front
    for phase in (
        "## reqs",
        "## data",
        "## features",
        "## train",
        "## infer",
        "## app",
        "### verify",
        "### stop",
        "### Finishing",
    ):
        assert phase in text
    for agent in set(AGENTS) - ONE_PIECE:
        assert agent in text
    assert "!`hops fg list" in text and "*/system.yaml 2>/dev/null" in text


def test_every_skill_and_agent_the_templates_name_is_shipped():
    shipped = {p.parent.name for p in SKILLS.glob("*/*/SKILL.md")}
    for template in [*COMMANDS, *(f"{a}.md" for a in AGENTS)]:
        text = (TEMPLATES / template).read_text(encoding="utf-8")
        named = set(re.findall(r"\*\*(hops-[a-z-]+)\*\*", text))
        named |= set(re.findall(r"`(hops-[a-z-]+)/references/", text))
        agents = {n for n in named if n in AGENTS}
        assert all((TEMPLATES / f"{a}.md").is_file() for a in agents), agents
        named -= agents
        # The menu and its piece commands may load no skill; everything that builds does.
        assert named or template == "hops.md" or template.startswith("hops-piece-"), (
            template
        )
        assert named <= shipped, f"{template} names missing skills: {named - shipped}"
        # A layer's one runner is run_layer.py: the playbooks name no program the layer lacks.
        layer = SKILLS / "data" / "hops-analytics" / "references" / "dbt_layer"
        for script in set(re.findall(r"\b(run_[a-z_]+\.py)\b", text)):
            assert (layer / script).is_file(), f"{template} names {script}"


def test_the_repository_dev_copies_match_the_templates():
    repo_claude = Path(scaffold.__file__).resolve().parents[3] / ".claude"
    if not repo_claude.is_dir():
        pytest.skip("not running from a source checkout")
    pairs = [(f"commands/{c}", c) for c in COMMANDS]
    pairs += [(f"agents/{a}.md", f"{a}.md") for a in AGENTS]
    for rel, template in pairs:
        assert (repo_claude / rel).read_text(encoding="utf-8") == (
            TEMPLATES / template
        ).read_text(encoding="utf-8")
    assert not (repo_claude / "agents" / "hops-fti.md").exists()


@pytest.mark.parametrize(
    ("template", "output"),
    [
        ("silver_template", "semantic_project"),
        ("semantic_template", "semantic_project"),
        ("semantic_template", "app"),
    ],
)
def test_a_layer_template_records_what_a_layer_delete_needs(template, output):
    """A layer delete deletes a service only by the id recorded, and only when a build of the layer created it."""
    spec = SKILLS / "data" / "hops-analytics" / "references" / template / "system.yaml"
    line = next(
        line
        for line in spec.read_text(encoding="utf-8").splitlines()
        if line.strip().startswith(f"{output}: {{}}")
    )
    fields = re.search(r"# \{([^}]*)\}", line).group(1).split(", ")
    assert {"name", "id", "created"} <= set(fields)


def test_setup_removes_an_unedited_fti_agent_and_keeps_an_edited_one(tmp_path):
    for edited in (False, True):
        root = tmp_path / ("edited" if edited else "unedited")
        old = "old fti agent\n"
        scaffold.scaffold(root, {".claude/agents/hops-fti.md": old})
        if edited:
            (root / ".claude/agents/hops-fti.md").write_text(
                "my notes\n", encoding="utf-8"
            )
        result = scaffold.scaffold(
            root, scaffold.build_files(internal=True, project="p")
        )
        assert (root / ".claude/commands/hops.md").is_file()
        if edited:
            assert result.orphaned == [".claude/agents/hops-fti.md"]
            assert (root / ".claude/agents/hops-fti.md").is_file()
        else:
            assert ".claude/agents/hops-fti.md" in result.removed
            assert not (root / ".claude/agents/hops-fti.md").exists()


# endregion

# region Skills shipping


def test_skills_install_delivers_the_protocol_and_the_template_to_every_agent(tmp_path):
    result = CliRunner().invoke(
        cli,
        [
            "skills",
            "install",
            "--dir",
            str(tmp_path),
            "--agent",
            "claude",
            "--agent",
            "codex",
            "--agent",
            "copilot",
        ],
    )
    assert result.exit_code == 0, result.output
    for agent_dir in (".claude/skills", ".codex/skills", ".agents/skills"):
        base = tmp_path / agent_dir
        assert (base / "hops-train/references/autoresearch.md").is_file()
        assert (base / "hops-reqs/references/system_template/pyproject.toml").is_file()
        assert (base / "hops-reqs/references/system_template/gitignore").is_file()
        assert (base / "hops-reqs/references/example-system.yaml").is_file()
        assert (base / "hops-app/references/app_skeleton/static/app.js").is_file()
        assert (base / "hops-app/references/trino_js/package.json").is_file()
        assert (base / "hops-synthetic-data/SKILL.md").is_file()
        assert not (base / "hops-eda-checklist").exists()


def test_package_data_covers_every_file_the_skills_ship():
    pyproject = Path(scaffold.__file__).resolve().parents[2] / "pyproject.toml"
    if not pyproject.exists():
        pytest.skip("not running from a source checkout")
    block = re.search(
        r'"hopsworks" = \[(.*?)\]', pyproject.read_text(), re.DOTALL
    ).group(1)
    patterns = re.findall(r'"skills/\*\*/([^"]+)"', block)
    for path in SKILLS.rglob("*"):
        rel = path.relative_to(SKILLS).parts
        if path.is_file() and not any(
            p.startswith(".") or p == "__pycache__" for p in rel
        ):
            assert any(path.match(p) for p in patterns), (
                f"{path} is not in package data"
            )


def test_nothing_refers_to_retired_skills_or_agents():
    roots = [SKILLS, TEMPLATES]
    for root in roots:
        for path in root.rglob("*"):
            if path.is_file() and path.suffix in (".md", ".py", ".yaml", ".toml"):
                text = path.read_text(encoding="utf-8")
                assert "hops-eda-checklist" not in text, path
                assert "hops-fti" not in text, path


def test_every_skill_is_listed_in_both_readmes():
    top = (SKILLS / "README.md").read_text(encoding="utf-8")
    for skill_md in SKILLS.glob("*/*/SKILL.md"):
        bucket, name = skill_md.parent.parent.name, skill_md.parent.name
        assert f"[{name}]({bucket}/{name}/SKILL.md)" in top, name
        bucket_readme = (skill_md.parent.parent / "README.md").read_text(
            encoding="utf-8"
        )
        assert f"[{name}]({name}/SKILL.md)" in bucket_readme, name


def test_the_data_sources_table_names_every_required_option():
    text = (REQS / "data-sources.md").read_text(encoding="utf-8")
    table = {}
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if (
            len(cells) == 4
            and re.fullmatch(r"[a-z0-9-]+", cells[0])
            and cells[0] != "---"
        ):
            table[cells[0]] = set(re.findall(r"`(--[a-z-]+)`", cells[2]))
    ctx = click.Context(cli)
    create = cli.get_command(ctx, "datasource").get_command(ctx, "create")
    types = create.list_commands(ctx)
    assert set(table) == set(types)
    for name in types:
        command = create.get_command(ctx, name)
        required = {
            max(p.opts, key=len)
            for p in command.params
            if isinstance(p, click.Option) and p.required
        }
        assert table[name] == required, name


# endregion

# region system.yaml: the schema, the validator and the worked example


def test_the_schema_block_parses_as_yaml():
    text = (REQS / "system-yaml-schema.md").read_text(encoding="utf-8")
    schema = re.search(r"## Schema\n\n```yaml\n(.*?)```", text, re.DOTALL).group(1)
    doc = yaml.safe_load(schema)
    for block in (
        "system",
        "requirements",
        "data",
        "features",
        "training",
        "inference",
        "app",
        "verify",
        "decisions",
    ):
        assert block in doc


def test_the_worked_example_is_valid():
    assert _validate(_example()) == []


def _break(path: list, value):
    doc = _example()
    node = doc
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    return doc


@pytest.mark.parametrize(
    ("path", "value", "expected"),
    [
        (["schema_version"], 2, "schema_version"),
        (["system", "slug"], "telco_churn", "system.slug"),
        (["system", "target", "stage"], "production", "stage"),
        (["system", "status"], "done", "system.status"),
        (["requirements", "status"], "done", "requirements.status"),
        (["requirements", "sla"], {"batch": {}, "realtime": {}}, "exactly one"),
        (["requirements", "sla"], {"realtime": {"p99_ms": 5}}, "system_type is batch"),
        (["requirements", "problem", "task"], "magic", "task"),
        (["requirements", "targets", "target"], "high", "must be a number"),
        (["requirements", "targets", "direction"], "up", "direction"),
        (
            ["requirements", "operations", "features", "run"],
            "daily",
            "operations.features",
        ),
        (
            ["requirements", "models", "token"],
            "hf_abcdefghijklmnopqrstuvwxyz0123",
            "literal value",
        ),
        (["features", "pipelines", 0, "run"], "hourly", "features.pipelines[0].run"),
        (["features", "pipelines", 0, "job", "name"], "Telco_Features", "job"),
        (["training", "runs", 0, "commit"], None, "has no commit"),
        (["training", "runs", 0, "state"], "done", "state"),
        (["training", "runs", 0, "status"], "maybe", "verdict"),
        (["training", "runs", 0, "model", "name"], "telco_churn_model", "_research"),
        (["training", "model", "name"], "telco_churn_research", "_model"),
        (["inference", "measured", 0, "execution"], None, "no execution"),
        (["decisions", 0, "by"], "robot", "user, claude or copilot"),
        (["verify", "status"], "ok", "verify.status"),
        (["training", "estimate"], "soon", "training.estimate"),
    ],
)
def test_the_validator_rejects_each_broken_rule(path, value, expected):
    problems = _validate(_break(path, value))
    assert any(expected in p for p in problems), problems


def _release(version, kind, commit="a1b2c3d"):
    return {"version": version, "tag": f"v{version}", "kind": kind, "commit": commit}


def test_releases_start_at_0_1_0_and_step_by_their_kind():
    validator = _load(TEMPLATE / "tests" / "unit" / "test_system_yaml.py")
    assert validator.next_version(None, "minor") == "0.1.0"
    assert validator.next_version("0.1.0", "patch") == "0.1.1"
    assert validator.next_version("0.1.1", "minor") == "0.2.0"
    assert validator.next_version("0.2.0", "major") == "1.0.0"

    doc = _example()
    doc["system"]["releases"] = [
        _release("0.1.0", "initial"),
        _release("0.1.1", "patch"),
        _release("0.2.0", "minor"),
        _release("1.0.0", "major"),
    ]
    # Changed since the last release: the next version, released when it ships.
    doc["system"]["version"] = "1.0.1"
    assert _validate(doc) == []
    # Unchanged since the last release, the version is that release's.
    doc["system"]["version"] = "1.0.0"
    assert _validate(doc) == []


@pytest.mark.parametrize(
    ("releases", "version", "expected"),
    [
        ([_release("1.0.0", "initial")], "1.0.0", "first release: version 0.1.0"),
        (
            [_release("0.1.0", "initial"), _release("0.3.0", "minor")],
            "0.3.0",
            "so 0.2.0",
        ),
        (
            [_release("0.1.0", "initial"), _release("0.1.1", "bugfix")],
            "0.1.1",
            "kind 'bugfix'",
        ),
        (
            [{**_release("0.1.0", "initial"), "tag": "0.1.0"}],
            "0.1.0",
            "tag must be v0.1.0",
        ),
        ([{**_release("0.1.0", "initial"), "commit": ""}], "0.1.0", "has no commit"),
        ([_release("0.1", "initial")], "0.1.0", "is not MAJOR.MINOR.PATCH"),
        ([], "1.0.0", "must be 0.1.0 until the first release"),
        (
            [_release("0.1.0", "initial")],
            "0.3.0",
            "or the next one: 0.1.1, 0.2.0, 1.0.0",
        ),
        (
            [_release("0.1.0", "initial")],
            "1.0",
            "system.version '1.0' is not MAJOR.MINOR.PATCH",
        ),
        ([_release("0.1.0", "initial")], None, "system.version is missing"),
    ],
)
def test_the_validator_rejects_releases_that_break_the_versioning(
    releases, version, expected
):
    doc = _example()
    doc["system"]["releases"] = releases
    doc["system"].pop("version", None)
    if version:
        doc["system"]["version"] = version
    problems = _validate(doc)
    assert any(expected in problem for problem in problems), problems


def test_new_systems_start_at_0_1_0_and_the_status_says_whether_it_is_released(
    tmp_path,
):
    new_system = _load(REQS / "new_system.py")
    target = new_system.create(tmp_path / "recs-example", "recs-example")
    doc = yaml.safe_load((target / "system.yaml").read_text(encoding="utf-8"))
    assert doc["system"]["version"] == "0.1.0"
    status = _load(TEMPLATE / "status.py", "status_under_test")
    assert status.version_line(doc) == "version 0.1.0, not released yet"
    doc["system"]["releases"] = [
        {
            **_release("0.1.0", "initial"),
            "url": "https://github.com/a/b/releases/tag/v0.1.0",
        }
    ]
    assert status.version_line(doc) == (
        "version 0.1.0, released: https://github.com/a/b/releases/tag/v0.1.0"
    )
    doc["system"]["version"] = "0.2.0"
    assert (
        status.version_line(doc)
        == "version 0.2.0, not released yet (last release 0.1.0)"
    )
    del doc["system"]["version"]
    assert status.version_line(doc) == ""


def test_the_validator_rejects_a_phase_that_finishes_before_it_starts():
    doc = _example()
    doc["training"]["started"] = "2026-09-22T11:00Z"
    doc["training"]["finished"] = "2026-09-22T09:30Z"
    problems = _validate(doc)
    assert any("training.finished" in p and "date -u" in p for p in problems), problems
    doc["training"]["finished"] = "2026-09-22T11:40Z"
    assert not any("training.finished" in p for p in _validate(doc))


def test_the_validator_rejects_a_data_source_without_a_route():
    doc = _example()
    doc["requirements"]["data_sources"][0]["kind"] = "magic"
    doc["requirements"]["data_sources"][2]["shape"] = "blob"
    problems = _validate(doc)
    assert any("one route" in p for p in problems)
    assert any("shape batch or events" in p for p in problems)


def test_the_validator_is_the_gate_for_an_atomic_write(tmp_path):
    good, bad = tmp_path / "good.yaml", tmp_path / "bad.yaml"
    good.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    bad.write_text(yaml.safe_dump(_break(["schema_version"], 9)), encoding="utf-8")
    script = TEMPLATE / "tests" / "unit" / "test_system_yaml.py"
    assert (
        subprocess.run([sys.executable, str(script), str(good)], check=False).returncode
        == 0
    )
    failed = subprocess.run(
        [sys.executable, str(script), str(bad)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert failed.returncode == 1
    assert "schema_version" in failed.stderr


def test_a_draft_may_lack_what_the_interview_has_not_asked_yet():
    draft = {
        "schema_version": 1,
        "system": {
            "name": "Churn",
            "slug": "churn",
            "target": {"cluster": "c", "project": "p", "stage": "development"},
            "status": "draft",
        },
        "requirements": {"status": "pending", "description": "who churns"},
    }
    assert _validate(draft) == []
    draft["requirements"]["system_type"] = "nonsense"
    assert any("system_type" in p for p in _validate(draft))
    draft["requirements"].update(system_type="batch", status="met")
    assert any("task" in p for p in _validate(draft))


def _set(target: Path, *assignments: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(target / "set.py"), *assignments],
        capture_output=True,
        text=True,
        check=False,
    )


def test_set_records_interview_answers_and_refuses_an_invalid_one(tmp_path):
    target = _load(REQS / "new_system.py").create(tmp_path / "churn")
    done = _set(
        target,
        "schema_version=1",
        "system={name: Churn, slug: churn, status: draft, "
        "target: {cluster: c, project: p, stage: development}}",
        "requirements.status=pending",
        "requirements.system_type=batch",
        "requirements.sla.batch={cadence: daily}",
        "requirements.data_sources+={name: customers, kind: feature_group, "
        "version: 1, status: present}",
    )
    assert done.returncode == 0, done.stderr
    written = (target / "system.yaml").read_text(encoding="utf-8")
    doc = yaml.safe_load(written)
    assert doc["requirements"]["sla"] == {"batch": {"cadence": "daily"}}
    assert doc["requirements"]["data_sources"][0]["version"] == 1
    refused = _set(target, "requirements.system_type=nonsense")
    assert refused.returncode == 1
    assert "system_type" in refused.stderr
    assert (target / "system.yaml").read_text(encoding="utf-8") == written
    assert not list(target.glob(".system.yaml.*"))
    indexed = _set(target, "requirements.data_sources[0].status=needs_generation")
    assert indexed.returncode == 0, indexed.stderr
    doc = yaml.safe_load((target / "system.yaml").read_text(encoding="utf-8"))
    assert doc["requirements"]["data_sources"][0]["status"] == "needs_generation"
    assert "data_sources[0]" not in doc["requirements"]
    missing = _set(target, "requirements.data_sources[3].status=present")
    assert missing.returncode != 0 and "no item 3" in missing.stderr
    listed = _set(target, "requirements.consumers=[dashboard]")
    assert listed.returncode == 1
    assert "requirements.consumers" in listed.stderr


def _pending(tmp_path: Path, slug: str = "delays") -> Path:
    target = _load(REQS / "new_system.py").create(tmp_path / slug)
    done = _set(
        target,
        "schema_version=1",
        f"system={{name: Delays, slug: {slug}, status: draft, "
        "target: {cluster: c, project: p, stage: development}}",
        "requirements.status=pending",
        "requirements.problem.task=regression",
        "requirements.system_type=batch",
        "requirements.sla.batch={cadence: daily}",
    )
    assert done.returncode == 0, done.stderr
    return target


def test_the_turn_22_requirements_are_refused_by_name(tmp_path):
    # Papercut 8: the interview wrote a singular `target` with a relative goal, no budget,
    # and a model note split at its comma; the build then crashed at run 1.
    target = _pending(tmp_path)
    written = (target / "system.yaml").read_text(encoding="utf-8")
    singular = _set(
        target,
        "requirements.target={metric: mae, direction: min, goal: 5% below the mean-delay baseline}",
    )
    assert singular.returncode == 1
    assert (
        "requirements.target is not in the schema: did you mean requirements.targets?"
        in (singular.stderr)
    )
    split = _set(target, "training.model={name: delays_model, note: fast, cheap}")
    assert split.returncode == 1
    assert "training.model.cheap is not in the schema" in split.stderr
    misplaced = _set(target, "requirements.app={wanted: true}")
    assert "app is a top-level block of system.yaml" in misplaced.stderr
    met = _set(target, "requirements.status=met")
    assert met.returncode == 1
    for key in (
        "requirements.targets.target",
        "requirements.budget.training.per_run",
        "requirements.budget.training.max_runs",
        "requirements.budget.inference.max_attempts",
    ):
        assert key in met.stderr
    assert (target / "system.yaml").read_text(encoding="utf-8") == written


def test_requirements_the_template_reads_make_the_status_met(tmp_path):
    target = _pending(tmp_path)
    done = _set(
        target,
        "requirements.targets.metric=mae",
        "requirements.targets.target=4.2",
        "requirements.targets.direction=min",
        "requirements.targets.note=5% below the mean-delay baseline of 4.4",
        "requirements.budget.training={max_runs: 3, per_run: 10m}",
        "requirements.budget.inference.max_attempts=2",
        "training.status=pending",
        "training.model.name=delays_model",
        'training.model.note="fast, cheap"',
        "requirements.status=met",
    )
    assert done.returncode == 0, done.stderr
    doc = yaml.safe_load((target / "system.yaml").read_text(encoding="utf-8"))
    assert doc["training"]["model"] == {"name": "delays_model", "note": "fast, cheap"}


def test_an_existing_file_keeps_working_for_every_writer_but_a_requirements_edit(
    tmp_path,
):
    target = _pending(tmp_path)
    doc = yaml.safe_load((target / "system.yaml").read_text(encoding="utf-8"))
    # A file written before these checks: met without targets or budget, with a misplaced key.
    doc["requirements"].update(status="met", app={"wanted": True})
    (target / "system.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")
    phase = _set(
        target, "decisions+={phase: train, by: claude, what: kept, why: tests}"
    )
    assert phase.returncode == 0, phase.stderr
    edit = _set(target, "requirements.description=who is late")
    assert edit.returncode == 1
    assert "requirements.budget.training.per_run" in edit.stderr
    assert "requirements.app" not in edit.stderr


def test_every_shipped_example_writes_only_known_keys():
    checks = _load(REQS / "system_template" / "tests" / "unit" / "test_system_yaml.py")
    examples = yaml.safe_load((REQS / "example-systems.yaml").read_text(encoding="utf-8"))
    docs = [yaml.safe_load(EXAMPLE.read_text(encoding="utf-8")), *examples.values()]
    for doc in docs:
        assert checks.new_unknown_keys({}, doc) == [], doc.get("label")


@needs_cluster_python
def test_a_system_from_the_interviews_writes_passes_its_own_unit_tests(tmp_path):
    new_system = _load(REQS / "new_system.py")
    target = new_system.create(tmp_path / "telco-churn")
    example = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    requirements = example.pop("requirements")
    example["requirements"] = {"status": "pending"}
    (target / "system.yaml").write_text(yaml.safe_dump(example), encoding="utf-8")
    # The interview records one answer at a time, as hops-ml does.
    for key, value in requirements.items():
        if key == "status":
            continue
        flow = yaml.safe_dump(value, default_flow_style=True, width=10**6).strip()
        done = _set(target, f"requirements.{key}={flow}")
        assert done.returncode == 0, f"{key}: {done.stderr}"
    done = _set(target, "requirements.status=met")
    assert done.returncode == 0, done.stderr
    for phase in new_system.PHASES:
        new_system.add_phase(target, phase)
    tests = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/unit"],
        cwd=target,
        capture_output=True,
        text=True,
        check=False,
    )
    assert tests.returncode == 0, tests.stdout + tests.stderr


def test_every_append_the_interview_writes_goes_to_a_list(tmp_path):
    text = (TEMPLATES / "hops-ml.md").read_text(encoding="utf-8")
    target = _load(REQS / "new_system.py").create(tmp_path / "deal-win")
    created = _set(
        target,
        "schema_version=1",
        "system={name: Deal win, slug: deal-win, status: draft, "
        "target: {cluster: c, project: p, stage: development}}",
        "requirements.status=pending",
        "requirements.description=Which open deals will close",
        "requirements.problem.task=classification",
    )
    assert created.returncode == 0, created.stderr
    doc = yaml.safe_load((target / "system.yaml").read_text(encoding="utf-8"))
    appended = set(re.findall(r"([a-z_]+(?:\.[a-z_]+)+)\+=", text))
    assert appended
    for key in appended:
        node = doc
        for part in key.split("."):
            node = node.get(part) if isinstance(node, dict) else None
        assert node is None or isinstance(node, list), f"{key} is not a list"


def test_the_interview_names_the_hops_reqs_directory(tmp_path):
    text = (TEMPLATES / "hops-ml.md").read_text(encoding="utf-8")
    known = text.split("## How to ask and record")[0]
    line = next(x for x in known.splitlines() if "`<hops-reqs>`" in x)
    command = re.search(r"!`(.+)`$", line).group(1)
    hops = f"{shlex.quote(sys.executable)} -m hopsworks.cli.main"
    done = subprocess.run(
        ["bash", "-c", re.sub(r"\bhops (?=skills)", f"{hops} ", command)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert (Path(done.stdout.strip()) / "references" / "new_system.py").is_file()


def test_the_interview_leaves_requirements_pending_and_marks_no_cadence():
    text = (TEMPLATES / "hops-ml.md").read_text(encoding="utf-8")
    # /hops-build completes the specification and writes met (hops-reqs build-reqs.md).
    assert "requirements.status=met" not in text
    finish = " ".join(text.split("## Finish")[1].split())
    assert "`requirements.status` at `pending`" in finish
    # A schedule holds cluster resources: the user picks it (/hops Rules).
    batch = " ".join(text.split("### Batch")[1].split("- **Data.**")[0].split())
    assert "recommended" not in batch.lower().replace('"(recommended)"', "")
    assert 'none marked "(Recommended)"' in batch


def test_a_new_system_is_a_git_repository_unless_it_is_inside_one(tmp_path):
    new_system = _load(REQS / "new_system.py")
    alone = new_system.create(tmp_path / "churn")
    branch = subprocess.run(
        ["git", "-C", str(alone), "symbolic-ref", "--short", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert branch.stdout.strip() == "main"
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    nested = new_system.create(repo / "churn")
    assert not (nested / ".git").exists()


# endregion

# region status.py


def _in_progress() -> dict:
    doc = _example()
    training = doc["training"]
    training["status"] = "running"
    for key in ("finished", "acceptance", "model"):
        training.pop(key)
    training["runs"].append(
        {
            "run_id": "train-4-1",
            "n": 4,
            "attempt": 1,
            "commit": "aa11bb2",
            "state": "running",
            "execution": 1110,
        }
    )
    for key in ("inference", "app", "verify"):
        doc.pop(key)
    doc["system"]["progress"] = {
        "phase": "train",
        "now": "run 4 of 5, execution 1110 at 6m of 10m",
    }
    return doc


def test_status_renders_the_table_the_reference_documents():
    status = _load(TEMPLATE / "status.py")
    rendered = status.render(_in_progress(), status.parse_time("2026-09-22T10:11Z"))
    documented = (REQS / "system-yaml.md").read_text(encoding="utf-8")
    table = re.search(r"```\n(phase .*?)```", documented, re.DOTALL).group(1).strip()
    assert rendered == table


def test_status_of_a_finished_system_has_nothing_left():
    status = _load(TEMPLATE / "status.py")
    rendered = status.render(_example(), status.parse_time("2026-09-22T12:10Z"))
    assert rendered.splitlines()[-1] == "7 of 7 phases done; nothing left to run"
    assert "train      met       09:33    1h32m" in rendered


def test_status_estimates_from_measurements_before_defaults():
    status = _load(TEMPLATE / "status.py")
    now = status.parse_time("2026-09-22T12:00Z")
    doc = _example()
    # A rerun: the phase is pending again but ran before, so its own duration is the estimate.
    doc["inference"]["status"] = "stale"
    rows = {r["phase"]: r for r in status.rows(doc, now)}
    assert rows["infer"]["basis"] == "measured"
    assert status.fmt_duration(rows["infer"]["remaining"]) == "37m"
    # Never run: the default of 3 minutes per attempt.
    doc.pop("inference")
    rows = {r["phase"]: r for r in status.rows(doc, now)}
    assert rows["infer"]["basis"] == "default"
    assert status.fmt_duration(rows["infer"]["remaining"]) == "15m"
    # A training round in progress with no finished run yet: what is left of wall_clock.
    doc = _in_progress()
    doc["training"]["runs"] = []
    rows = {
        r["phase"]: r for r in status.rows(doc, status.parse_time("2026-09-22T09:53Z"))
    }
    assert rows["train"]["basis"] == "budget wall_clock"
    assert status.fmt_duration(rows["train"]["remaining"]) == "40m"
    # The build's own estimate for a phase wins over every default.
    doc = _example()
    doc["inference"] = {"status": "pending", "estimate": "12m"}
    rows = {r["phase"]: r for r in status.rows(doc, now)}
    assert status.fmt_duration(rows["infer"]["remaining"]) == "12m"
    # In progress with no finished run: the estimate less the time spent.
    doc = _in_progress()
    doc["training"]["runs"] = []
    doc["training"]["estimate"] = "30m"
    rows = {
        r["phase"]: r for r in status.rows(doc, status.parse_time("2026-09-22T09:53Z"))
    }
    assert rows["train"]["basis"] == "estimate"
    assert status.fmt_duration(rows["train"]["remaining"]) == "10m"
    # A pretrained model is only downloaded and registered: 5 minutes, not the budget.
    doc = _example()
    doc["training"] = {"required": False, "status": "pending"}
    rows = {r["phase"]: r for r in status.rows(doc, now)}
    assert status.fmt_duration(rows["train"]["remaining"]) == "5m"


def test_status_runs_as_a_script_without_a_session(tmp_path):
    system_dir = tmp_path / "telco-churn"
    system_dir.mkdir()
    (system_dir / "system.yaml").write_text(
        EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8"
    )
    done = subprocess.run(
        [
            sys.executable,
            str(TEMPLATE / "status.py"),
            str(system_dir / "system.yaml"),
            "--now",
            "2026-09-22T12:10Z",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert "nothing left to run" in done.stdout


# endregion

# region The generated system, bundles and the prelude


def test_a_new_system_carries_its_agents_md(tmp_path):
    new_system = _load(REQS / "new_system.py")
    target = new_system.create(tmp_path / "churn")
    agents = (target / "AGENTS.md").read_text(encoding="utf-8")
    assert "built from system.yaml" in agents.splitlines()[0]
    assert "hops fg lineage" in agents and "Brewer-Edit" in agents
    assert not (target / "CLAUDE.md").exists()
    assert not (tmp_path / "AGENTS.md").exists()


def _new_system(tmp_path: Path) -> Path:
    new_system = _load(REQS / "new_system.py")
    target = new_system.create(tmp_path / "telco-churn")
    (target / "system.yaml").write_text(
        EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8"
    )
    for phase in new_system.PHASES:
        new_system.add_phase(target, phase)
    return target


def test_each_phase_brings_its_own_stubs(tmp_path):
    new_system = _load(REQS / "new_system.py")
    target = new_system.create(tmp_path / "telco-churn")
    package = target / "src" / "telco_churn"
    assert (package / "__init__.py").is_file() and (target / "status.py").is_file()
    assert not (package / "feature_pipeline.py").exists()
    assert not (target / "benchmarks").exists()
    with pytest.raises(SystemExit, match="no system.yaml"):
        new_system.add_phase(target, "train")

    (target / "system.yaml").write_text("schema_version: 1\n", encoding="utf-8")
    created = new_system.add_phase(target, "train")
    assert sorted(p.name for p in created) == [
        "charts.py",
        "evaluate.py",
        "test_training.py",
        "training_pipeline.py",
    ]
    assert (
        "slug_pkg" not in (target / "tests" / "unit" / "test_training.py").read_text()
    )
    (package / "evaluate.py").write_text("# the phase's work\n", encoding="utf-8")
    assert new_system.add_phase(target, "train") == []
    assert (package / "evaluate.py").read_text() == "# the phase's work\n"
    assert not (package / "predictor.py").exists()


def test_new_system_names_the_package_after_the_slug(tmp_path):
    target = _new_system(tmp_path)
    assert (target / "src" / "telco_churn" / "evaluate.py").is_file()
    assert not (target / "src" / "slug_pkg").exists()
    assert (target / ".gitignore").is_file()
    assert (
        "slug_pkg" not in (target / "tests" / "unit" / "test_training.py").read_text()
    )
    new_system = _load(REQS / "new_system.py")
    with pytest.raises(SystemExit):
        new_system.create(target)


@needs_cluster_python
def test_a_generated_system_passes_its_own_unit_tests(tmp_path):
    target = _new_system(tmp_path)
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
        cwd=target,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert re.search(r"\b(\d+) passed", done.stdout)


def test_an_integration_run_that_collects_nothing_fails(tmp_path):
    target = _new_system(tmp_path)
    (target / "tests" / "integration" / "test_parity.py").unlink()
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "tests/integration",
        ],
        cwd=target,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 1, done.stdout + done.stderr


def test_every_entrypoint_carries_the_same_prelude():
    def region(path: Path) -> str:
        text = path.read_text(encoding="utf-8")
        start = text.index("# region bundle prelude")
        return text[start : text.index("# endregion", start)]

    first = region(ENTRYPOINTS[0])
    for path in ENTRYPOINTS[1:]:
        assert region(path) == first, path


def _git(target: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args],
        cwd=target,
        check=True,
        capture_output=True,
    )


@needs_cluster_python
def test_a_bundle_is_checked_against_its_manifest(tmp_path, monkeypatch):
    target = _new_system(tmp_path)
    _git(target, "init", "-q")
    _git(target, "add", "-A")
    _git(target, "commit", "-q", "-m", "system")
    bundle = _load(target / "bundle.py")
    archive = bundle.make("train-1-1", root=target)
    with pytest.raises(SystemExit):
        bundle.make("train-1-1", root=target)

    evaluate = _load(
        target / "src" / "telco_churn" / "evaluate.py", "evaluate_under_test"
    )
    monkeypatch.setattr(sys, "path", list(sys.path))
    workdir, manifest, system = evaluate._load_bundle(str(archive))
    assert manifest["run_id"] == "train-1-1"
    assert manifest["slug"] == "telco-churn"
    assert "src/telco_churn/training_pipeline.py" in manifest["files"]
    assert "tests/unit/test_training.py" not in manifest["files"]
    assert system["system"]["slug"] == "telco-churn"
    assert sys.path[0] == str(workdir / "src")

    monkeypatch.setenv("HOPS_RESULT_DIR", str(tmp_path))
    written = evaluate._write_result(manifest, {"metrics": {"pr_auc": 0.6}})
    result = json.loads(Path(written).read_text(encoding="utf-8"))
    assert result["run_id"] == "train-1-1" and result["commit"] == manifest["commit"]

    tampered = tmp_path / "tampered.tar.gz"
    with tarfile.open(archive) as src, tarfile.open(tampered, "w:gz") as dst:
        for member in src.getmembers():
            data = src.extractfile(member).read()
            if member.name == "system.yaml":
                data += b"\n# edited after the bundle was made\n"
                member.size = len(data)
            dst.addfile(member, io.BytesIO(data))
    with pytest.raises(SystemExit, match="does not match its manifest"):
        evaluate._load_bundle(str(tampered))


def test_a_bundle_refuses_uncommitted_changes(tmp_path):
    target = _new_system(tmp_path)
    _git(target, "init", "-q")
    _git(target, "add", "-A")
    _git(target, "commit", "-q", "-m", "system")
    (target / "src" / "telco_churn" / "training_pipeline.py").write_text("# edited\n")
    bundle = _load(target / "bundle.py")
    with pytest.raises(SystemExit, match="uncommitted"):
        bundle.make("train-2-1", root=target)


# endregion

# region The synthetic data generator


@needs_cluster_python
def test_the_generator_is_seeded_and_tells_its_story():
    pytest.importorskip("polars")
    generator = _load(GENERATOR, "generator_under_test")
    end = datetime(2026, 9, 22, tzinfo=timezone.utc)
    start = datetime(2026, 6, 1, tzinfo=timezone.utc)
    entities = generator.entities(2000, 7, 0.26, end)
    assert entities.equals(generator.entities(2000, 7, 0.26, end))
    assert abs(entities["churn"].mean() - 0.26) < 0.01

    events = generator.events(entities, start, end, 0.02, 7)
    assert events.equals(generator.events(entities, start, end, 0.02, 7))
    assert events["event_id"].n_unique() == events.height

    import polars as pl

    late = events.filter(pl.col("ts") > datetime(2026, 8, 23, tzinfo=timezone.utc))
    joined = late.join(entities, on="customer_id")
    churner_share = joined["churn"].mean()
    # Churners are 26% of customers but their calls decay before the end.
    assert churner_share < 0.2


@needs_cluster_python
def test_a_live_tick_writes_its_rate_inside_the_tick():
    pytest.importorskip("polars")
    generator = _load(GENERATOR, "generator_under_test")
    now = datetime(2026, 9, 22, 12, 0, 10, tzinfo=timezone.utc)
    entities = generator.entities(100, 7, 0.2, now)
    tick = generator.tick(entities, now, 10, 5, 7)
    assert tick.height == 50
    assert tick["ts"].min() >= datetime(2026, 9, 22, 12, 0, 0, tzinfo=timezone.utc)
    assert tick["ts"].max() < now
    assert tick.equals(generator.tick(entities, now, 10, 5, 7))


@needs_cluster_python
def test_an_offline_source_gets_an_offline_delta_group():
    pytest.importorskip("polars")
    generator = _load(GENERATOR, "generator_under_test")

    class FakeStore:
        def get_or_create_feature_group(self, **kwargs):
            self.kwargs = kwargs

    fs = FakeStore()
    generator._sink(fs, {"feature_group": "usage_events", "online": False})
    assert fs.kwargs["online_enabled"] is False
    assert fs.kwargs["time_travel_format"] == "DELTA"
    assert "stream" not in fs.kwargs
    assert "ttl" not in fs.kwargs
    generator._sink(fs, {"feature_group": "usage_events"})
    assert fs.kwargs["online_enabled"] is True
    assert fs.kwargs["stream"] is True


# endregion

# region The recommender


RECS = REQS / "recommender"


def test_the_hm_features_keep_the_ids_the_pictures_and_the_month_cycle():
    pl = pytest.importorskip("polars")
    features = _load(RECS / "hm_features.py", "hm_features_under_test")
    articles = features.compute_articles(
        pl.DataFrame(
            {
                **{c: ["x"] for c in features.ARTICLE_COLUMNS},
                "article_id": ["0108775015"],
            }
        ).with_columns(detail_desc=pl.lit(None, pl.Utf8))
    )
    assert articles["article_id"][0] == "108775015"
    assert articles["image_url"][0].endswith("/images/010/0108775015.jpg")
    transactions = features.compute_transactions(
        pl.DataFrame(
            {
                "t_dat": [date(2020, 3, 1), date(2020, 3, 1), date(2020, 9, 1)],
                "customer_id": ["c", "c", "c"],
                "article_id": [108775015, 108775015, 108775016],
                "price": [0.1, 0.1, 0.2],
                "sales_channel_id": [2, 2, 1],
            }
        )
    )
    assert transactions.height == 2
    assert transactions["article_id"].to_list() == ["108775015", "108775016"]
    assert transactions["month_sin"][0] == pytest.approx(1.0)


def test_the_hm_features_read_only_the_sampled_customers_purchases(tmp_path):
    pytest.importorskip("polars")
    features = _load(RECS / "hm_features.py", "hm_features_under_test")
    a, b = "a" * 64, "b" * 64
    csv = tmp_path / "transactions_train.csv"
    csv.write_text(
        "t_dat,customer_id,article_id,price,sales_channel_id\n"
        f"2018-09-20,{a},0663713001,0.05,2\n"
        f"2018-09-20,{b},0541518023,0.03,2\n"
        f"2018-09-21,{a},0505221004,0.01,1\n"
    )
    kept = features.read_purchases(csv.as_uri(), [a])
    assert kept["customer_id"].to_list() == [a, a]
    assert kept["article_id"].to_list() == [663713001, 505221004]


def test_synthetic_purchases_follow_each_customers_own_groups():
    pl = pytest.importorskip("polars")
    features = _load(RECS / "hm_features.py", "hm_features_under_test")
    articles = pl.DataFrame(
        {
            "article_id": ["1", "2", "3", "4"],
            "index_group_name": ["Ladies", "Ladies", "Men", "Men"],
            "garment_group_name": ["Dress", "Dress", "Shoes", "Shoes"],
        }
    )
    transactions = pl.DataFrame(
        {
            "t_dat": [
                datetime(2020, 3, 1),
                datetime(2020, 3, 11),
                datetime(2020, 5, 1),
            ],
            "customer_id": ["c", "c", "d"],
            "article_id": ["1", "1", "3"],
            "price": [0.1, 0.1, 0.2],
            "sales_channel_id": [2, 2, 1],
        }
    )
    extra = features.synthetic_purchases(transactions, articles, 25, 7)
    per_customer = dict(extra.group_by("customer_id").len().iter_rows())
    # Draws that land on the same article and day are one purchase: d has one of each.
    assert per_customer["d"] == 1
    assert 1 < per_customer["c"] <= 25
    assert set(extra.filter(pl.col("customer_id") == "c")["article_id"]) <= {"1", "2"}
    assert set(extra.filter(pl.col("customer_id") == "d")["article_id"]) == {"3"}
    c_days = extra.filter(pl.col("customer_id") == "c")["t_dat"]
    assert c_days.min() >= datetime(2020, 3, 1) and c_days.max() <= datetime(
        2020, 3, 11
    )
    assert extra.columns == transactions.columns + ["month_sin", "month_cos"]


def test_the_generated_interactions_surround_every_purchase():
    pl = pytest.importorskip("polars")
    features = _load(RECS / "hm_features.py", "hm_features_under_test")
    transactions = pl.DataFrame(
        {
            "t_dat": [datetime(2020, 3, d) for d in (1, 5, 9)],
            "customer_id": ["c", "c", "d"],
            "article_id": ["1", "2", "3"],
        }
    )
    interactions = features.generate_interactions(
        transactions, pl.Series(["1", "2", "3", "4"]), 7
    )
    purchases = interactions.filter(pl.col("interaction_score") == 2)
    assert purchases.height == 3
    per_customer = (
        interactions.group_by("customer_id").len().sort("customer_id")["len"].to_list()
    )
    assert all(n >= 3 + 40 for n in per_customer[:1])
    first = interactions.filter(pl.col("customer_id") == "c").sort("t_dat")
    assert first["prev_article_id"][0] == "START"
    assert first["prev_article_id"][1:].to_list() == first["article_id"][:-1].to_list()
    assert interactions.equals(
        features.generate_interactions(transactions, pl.Series(["1", "2", "3", "4"]), 7)
    )


def test_retrieval_recall_counts_the_true_article_in_the_top_k_chunk_by_chunk():
    pytest.importorskip("polars")
    retrieval = _load(RECS / "train_retrieval.py", "train_retrieval_under_test")
    rng = np.random.default_rng(0)
    query, items = rng.normal(size=(300, 4)), rng.normal(size=(50, 4))
    true_items = rng.integers(-1, 50, 300)
    top = np.argsort(-(query @ items.T), axis=1)[:, :10]
    exact = np.mean([t in row for t, row in zip(true_items, top, strict=True)])
    assert retrieval.recall_at_k(query, items, true_items, k=10) == pytest.approx(exact)
    assert retrieval.recall_at_k(
        query, items, true_items, k=10, chunk=7
    ) == pytest.approx(exact)


def test_the_ranker_learns_from_earlier_purchases_and_labels_the_latest():
    pl = pytest.importorskip("polars")
    ranker = _load(RECS / "train_ranker.py", "train_ranker_under_test")
    days = [datetime(2020, 1, d) for d in (1, 2, 3, 4, 5)]
    purchases = pl.DataFrame(
        {
            "customer_id": ["c"] * 5 + ["d"],
            "article_id": ["1", "1", "2", "2", "3", "4"],
            "t_dat": [*days, days[0]],
        }
    )
    history, labels = ranker.split_history(purchases)
    # d has one purchase and nothing to learn from; c's latest fifth is the label.
    assert labels["article_id"].to_list() == ["3"]
    assert history["article_id"].to_list() == ["1", "1", "2", "2"]

    customers = pl.DataFrame({"customer_id": ["c", "d"], "age": [30.0, 40.0]})
    colours = {"1": "Black", "2": "Red", "3": "Red", "4": "Black"}
    articles = pl.DataFrame(
        {
            "article_id": list(colours),
            **{c: ["x"] * 4 for c in ranker.CATEGORICAL},
        }
    ).with_columns(colour_group_name=pl.Series(list(colours.values())))
    pairs = ranker.ranking_pairs(purchases, customers, articles)
    assert pairs.columns == [*ranker.FEATURES, "label"]
    positive = pairs.filter(pl.col("label") == 1)
    assert positive.height == 1
    # Article 3 is red and half of c's earlier purchases were red; the label never
    # counts towards its own share.
    assert positive["colour_group_name_share"][0] == pytest.approx(0.5)
    assert positive["index_group_name_share"][0] == pytest.approx(1.0)
    assert ranker.roc_auc(np.array([0, 0, 1, 1]), np.array([0.1, 0.2, 0.8, 0.9])) == 1.0
    assert ranker.roc_auc(np.array([0, 1]), np.array([0.5, 0.5])) == 0.5
    metrics = ranker.evaluate(np.array([0, 1, 1]), np.array([0.2, 0.9, 0.4]))
    assert metrics["precision"] == 1.0
    assert metrics["recall"] == 0.5
    assert all(type(v) is float for v in metrics.values())


@needs_cluster_python
def test_the_deployment_serves_requests_at_once():
    import asyncio
    import threading
    import time

    predictor = _load(RECS / "predictor.py", "recs_predictor_under_test")
    serving = predictor.Predict.__new__(predictor.Predict)
    serving._local = threading.local()
    serving.pool = predictor.ThreadPoolExecutor(4)

    def recommend(customer_id, k, recent):
        time.sleep(0.2)  # waiting on the online store
        return {"customer_id": customer_id, "generator": id(serving.rng)}

    serving.recommend = recommend

    async def four():
        requests = [{"instances": [{"customer_id": str(i)}]} for i in range(4)]
        return await asyncio.gather(*(serving.predict(r) for r in requests))

    started = time.monotonic()
    replies = asyncio.run(four())
    assert time.monotonic() - started < 0.6
    assert [r["predictions"][0]["customer_id"] for r in replies] == ["0", "1", "2", "3"]
    assert len({r["predictions"][0]["generator"] for r in replies}) == 4


@needs_cluster_python
def test_the_deployment_ranks_by_taste_what_the_customer_has_not_bought():
    pd = pytest.importorskip("pandas")
    predictor = _load(RECS / "predictor.py", "recs_predictor_under_test")

    class Model:
        def predict_proba(self, rows, thread_count=-1):
            score = 0.2 + 0.7 * rows["colour_group_name_share"]
            return np.column_stack([1 - score, score])

    articles = pd.DataFrame(
        {
            "article_id": ["1", "2", "3", None],
            "prod_name": ["a", "b", "c", None],
            "colour_group_name": ["blue", "red", "red", None],
            "image_url": ["u1", None, "u3", None],
        }
    )
    history = pd.DataFrame(
        {
            "article_id": ["3", "9", "8", "7"],
            "colour_group_name": ["red", "red", "red", "blue"],
        }
    )
    spec = {
        "features": ["age", "colour_group_name", "colour_group_name_share"],
        "categorical": ["colour_group_name"],
        "taste": ["colour_group_name"],
    }
    items = predictor.rank(
        ["1", "2", "3", "4", "2"], history, articles, 30.0, Model(), spec, 5
    )
    assert [i["article_id"] for i in items] == ["2", "1"]
    assert items[0]["score"] == pytest.approx(0.2 + 0.7 * 0.75)
    assert items[1]["score"] == pytest.approx(0.2 + 0.7 * 0.25)
    assert items[0]["image_url"] is None
    no_history = predictor.rank(
        ["1"], history.iloc[0:0], articles, 30.0, Model(), spec, 5
    )
    assert no_history[0]["score"] == pytest.approx(0.2)
    sin, cos = predictor.month_cycle(datetime(2026, 3, 1, tzinfo=timezone.utc))
    assert sin == pytest.approx(1.0)
    assert cos == pytest.approx(0.0, abs=1e-9)


def test_session_embeddings_are_centered_and_unit_length():
    pytest.importorskip("polars")
    retrieval = _load(RECS / "train_retrieval.py", "train_retrieval_under_test")
    # Three articles sharing one large direction, as trained item embeddings do.
    shared = np.array([30.0, 30.0])
    vectors = np.stack([shared + [1, 0], shared + [0.9, 0.1], shared + [-1, 0]])
    raw = vectors / np.linalg.norm(vectors, axis=1, keepdims=True)
    assert raw[0] @ raw[2] > 0.99
    session = retrieval.session_embeddings(vectors)
    assert np.linalg.norm(session, axis=1) == pytest.approx(np.ones(3))
    assert session[0] @ session[1] > 0.9
    assert session[0] @ session[2] < -0.9


@needs_cluster_python
def test_the_session_steers_retrieval_and_ranking_and_leaves_room_to_explore():
    pytest.importorskip("pandas")
    predictor = _load(RECS / "predictor.py", "recs_predictor_under_test")
    assert predictor.session_vector(np.zeros((0, 2))) is None
    # Newest first, each older article counting 0.7 of the next.
    newest, older = np.array([1.0, 0.0]), np.array([0.0, 1.0])
    session = predictor.session_vector(np.stack([newest, older]))
    assert session == pytest.approx(np.array([1, 0.7]) / 1.7)

    query = np.array([0.0, 3.0])
    assert predictor.blend(query, None, 0.6) is query
    shoe = np.array([1.0, 0.0])
    turned = predictor.blend(query, shoe, 0.6)
    assert np.linalg.norm(turned) == pytest.approx(3.0)
    assert turned[0] > 0 and turned[1] > 0

    def items():
        return [
            {"article_id": str(i), "score": p}
            for i, p in enumerate([0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3, 0.2, 0.1, 0.05])
        ]

    rng = np.random.default_rng(0)
    plain = predictor.select(items(), {}, None, 5, rng)
    assert [i["article_id"] for i in plain[:4]] == ["0", "1", "2", "3"]
    assert [i["reason"] for i in plain] == ["taste"] * 4 + ["explore"]
    assert plain[4]["article_id"] in {"4", "5", "6", "7", "8", "9"}

    # Articles 8 and 9 rank last by purchase probability but are the shoes the
    # session is about: they take half of the slots not left to exploring.
    embeddings = {str(i): np.array([0.0, 1.0]) for i in range(10)}
    embeddings |= {"8": shoe, "9": np.array([0.9, 0.1])}
    steered = predictor.select(items(), embeddings, shoe, 8, rng)
    reasons = [i["reason"] for i in steered]
    assert reasons == ["session"] * 3 + ["taste"] * 3 + ["explore"] * 2
    assert [i["article_id"] for i in steered[:2]] == ["8", "9"]
    assert steered[0]["session_similarity"] == pytest.approx(1.0)
    assert len({i["article_id"] for i in steered}) == 8
    # Nothing is left to explore when every candidate is shown.
    assert "explore" not in {
        i["reason"] for i in predictor.select(items(), embeddings, shoe, 10, rng)
    }
    assert len(predictor.select(items()[:3], {}, None, 5, rng)) == 3


@needs_cluster_python
def test_the_storefront_records_clicks_purchases_and_ignores(monkeypatch):
    pytest.importorskip("fastapi")
    from starlette.testclient import TestClient

    storefront = _load(RECS / "app" / "app.py", "recs_app_under_test")
    written = []
    monkeypatch.setattr(
        storefront, "_insert", lambda name, rows: written.append((name, rows))
    )
    client = TestClient(storefront.app)
    assert client.get("/health").json() == {"status": "ok"}
    assert "Storefront" in client.get("/").text
    assert client.get("/static/app.js").status_code == 200

    reply = client.post(
        "/api/interactions",
        json={
            "customer_id": "c",
            "kind": "ignore",
            "article_ids": ["1", "2"],
            "prev_article_id": "9",
        },
    )
    assert reply.json() == {"recorded": 2}
    name, rows = written.pop()
    assert name == "interactions"
    assert [r["interaction_score"] for r in rows] == [0, 0]
    assert [r["prev_article_id"] for r in rows] == ["9", "1"]
    assert rows[0]["t_dat"] != rows[1]["t_dat"]

    client.post(
        "/api/interactions",
        json={"customer_id": "c", "kind": "buy", "article_ids": ["5"]},
    )
    assert [name for name, _ in written] == ["interactions", "transactions"]
    purchase = written[1][1][0]
    assert purchase["article_id"] == "5"
    assert written[0][1][0]["interaction_score"] == 2
    assert (
        client.post(
            "/api/interactions",
            json={"customer_id": "c", "kind": "stare", "article_ids": ["5"]},
        ).status_code
        == 422
    )

    class Deployment:
        def predict(self, data):
            assert data == {"instances": [{"customer_id": "c", "k": 12, "recent": []}]}
            return {
                "predictions": [
                    {"items": [], "timings_ms": {"query": 2.0, "rank": 9.5}}
                ]
            }

    monkeypatch.setattr(storefront, "_deployment", Deployment)
    reply = client.post("/api/recommend", json={"customer_id": "c"}).json()
    assert reply["timings_ms"] == {"query": 2.0, "rank": 9.5}
    assert reply["round_trip_ms"] >= 0


# endregion

# region The dashboard program


class FakeSuperset:
    """The subset of the Superset API the dashboard program uses, held in memory."""

    def __init__(self):
        self.next_id = 100
        self.databases = [{"id": 3, "database_name": "Trino"}]
        self.datasets, self.charts, self.dashboards = {}, {}, {}
        self.refreshed = []
        # Superset 6 served dashboards under /superset/dashboard/.
        self.dashboard_route = "/dashboard/"
        # What /api/v1/chart/data answers per dataset id: rows by default.
        self.chart_data = {}
        self.queries = []

    def _id(self) -> int:
        self.next_id += 1
        return self.next_id

    def _request(self, method, path, json_data=None):
        if path == "/api/v1/chart/data":
            self.queries.append(json_data)
            answer = self.chart_data.get(json_data["datasource"]["id"], {"rowcount": 1})
            if isinstance(answer, Exception):
                raise answer
            return {"result": [answer]}
        if method == "PUT":
            self.refreshed.append(
                int(re.match(r"/api/v1/dataset/(\d+)/refresh", path)[1])
            )
            return {}
        resource, page = re.match(r"/api/v1/(\w+)/\?q=\(page:(\d+)", path).groups()
        store = {
            "database": {db["id"]: db for db in self.databases},
            "dataset": self.datasets,
            "chart": self.charts,
            "dashboard": self.dashboards,
        }[resource]
        items = list(store.values())[int(page) * 100 : (int(page) + 1) * 100]
        return {"result": [dict(i) for i in items]}

    def list_databases(self):
        return {"result": self.databases}

    def create_dataset(self, database_id, table_name, schema, sql):
        i = self._id()
        self.datasets[i] = {
            "id": i,
            "table_name": table_name,
            "schema": schema,
            "sql": sql,
        }
        return {"id": i}

    def update_dataset(self, dataset_id, sql):
        self.datasets[dataset_id]["sql"] = sql

    def delete_dataset(self, dataset_id):
        del self.datasets[dataset_id]

    def create_chart(
        self, slice_name, viz_type, datasource_id, params, datasource_type="table"
    ):
        i = self._id()
        self.charts[i] = {
            "id": i,
            "slice_name": slice_name,
            "viz_type": viz_type,
            "datasource_id": datasource_id,
            "datasource_type": datasource_type,
            "params": params,
            "dashboards": [],
        }
        return {"id": i}

    def get_chart(self, chart_id):
        chart = self.charts[chart_id]
        return {
            "result": {**chart, "dashboards": [{"id": d} for d in chart["dashboards"]]}
        }

    def update_chart(self, chart_id, dashboards):
        self.charts[chart_id]["dashboards"] = list(dashboards)

    def delete_chart(self, chart_id):
        del self.charts[chart_id]

    def create_dashboard(self, dashboard_title, published, position_json):
        i = self._id()
        self.dashboards[i] = {
            "id": i,
            "dashboard_title": dashboard_title,
            "position_json": position_json,
        }
        return {"id": i}

    def get_dashboard(self, dashboard_id):
        return {
            "result": {
                **self.dashboards[dashboard_id],
                "url": f"{self.dashboard_route}{dashboard_id}/",
            }
        }

    def update_dashboard(self, dashboard_id, **fields):
        self.dashboards[dashboard_id].update(fields)

    def delete_dashboard(self, dashboard_id):
        del self.dashboards[dashboard_id]


def _dashboard_program():
    return _load(DASHBOARD, "dashboard_program_under_test")


def test_the_dashboard_program_creates_then_updates_in_place():
    program, api = _dashboard_program(), FakeSuperset()
    first = program.build(api, "SkillsTest")
    second = program.build(api, "SkillsTest")
    assert first == second
    assert len(api.dashboards) == 1
    assert len(api.charts) == len(program.CHARTS)
    assert len(api.datasets) == 1
    dataset = next(iter(api.datasets.values()))
    assert (
        dataset["sql"] == 'SELECT * FROM delta."skillstest_featurestore"."customers_1"'
    )
    assert all(c["dashboards"] == [first] for c in api.charts.values())
    layout = json.loads(api.dashboards[first]["position_json"])
    for row in layout["GRID_ID"]["children"]:
        assert sum(layout[c]["meta"]["width"] for c in layout[row]["children"]) <= 12


def test_two_dashboards_over_one_feature_group_keep_their_own_datasets():
    first, second, api = _dashboard_program(), _dashboard_program(), FakeSuperset()
    second.SLUG, second.TITLE = "customers-churn", "Customers Churn"
    first.build(api, "p")
    second.build(api, "p")
    names = sorted(d["table_name"] for d in api.datasets.values())
    assert names == ["customers-churn__customers_1", "customers-overview__customers_1"]
    second.delete(api, "p")
    assert [d["table_name"] for d in api.datasets.values()] == [
        "customers-overview__customers_1"
    ]
    assert len(api.charts) == len(first.CHARTS)


def test_a_chart_that_does_not_render_fails_the_build():
    program, api = _dashboard_program(), FakeSuperset()
    program.build(api, "p")
    assert len(api.queries) == len(program.CHARTS)
    bar = next(q for q in api.queries if q["queries"][0]["columns"] == ["plan"])
    assert bar["queries"][0]["metrics"][0]["sqlExpression"] == "COUNT(*)"
    dataset = next(iter(api.datasets))
    api.chart_data[dataset] = {"rowcount": 0, "data": []}
    with pytest.raises(SystemExit, match="Total Customers .*returns no rows"):
        program.build(api, "p")
    api.chart_data[dataset] = RuntimeError("Column 'plan' does not exist")
    with pytest.raises(
        SystemExit, match="Customers by Plan .*Column 'plan' does not exist"
    ):
        program.build(api, "p")


def test_the_dashboard_program_links_charts_without_touching_their_query(mocker):
    """Its dashboards-only chart updates are one PUT each: no read, no new query context."""
    from hopsworks_common.core.superset_api import SupersetApi

    mocker.patch("hopsworks_common.core.superset_api.VariableApi")
    mocker.patch(
        "hopsworks_common.core.superset_api.client._is_external", return_value=False
    )
    api = SupersetApi(project=SimpleNamespace(id=1))
    charts = {11: [{"id": 8}, {"id": 9}], 12: [{"id": 9}]}

    def answer(method, path, json_data=None):
        if path.startswith("/api/v1/chart/?q="):
            return {"result": [{"id": i, "slice_name": "x"} for i in charts]}
        if method == "GET":
            return {"result": {"dashboards": charts[int(path.rsplit("/", 1)[1])]}}
        return {"id": 9}

    api._request = Mock(side_effect=answer)
    program = _dashboard_program()

    def chart_writes():
        return [
            (c.args, c.kwargs.get("json_data"))
            for c in api._request.call_args_list
            if c.args[0] == "PUT" and c.args[1].startswith("/api/v1/chart/")
        ]

    assert program.owned_charts(api, 9) == [12]
    assert chart_writes() == [(("PUT", "/api/v1/chart/11"), {"dashboards": [8]})]
    api._request.reset_mock()
    chart_ids = [20 + i for i in range(len(program.CHARTS))]
    program.ensure_dashboard(api, None, chart_ids)
    chart_calls = [c for c in api._request.call_args_list if "/chart/" in c.args[1]]
    assert chart_calls == [
        mocker.call("PUT", f"/api/v1/chart/{i}", json_data={"dashboards": [9]})
        for i in chart_ids
    ]


def test_an_edit_that_drops_a_chart_leaves_no_trace_of_it():
    program, api = _dashboard_program(), FakeSuperset()
    program.build(api, "p")
    program.CHARTS = program.CHARTS[:2]
    program.build(api, "p")
    assert sorted(c["slice_name"] for c in api.charts.values()) == sorted(
        c["slice_name"] for c in program.CHARTS
    )


def test_delete_removes_only_what_the_program_made():
    program, api = _dashboard_program(), FakeSuperset()
    other_dashboard = api.create_dashboard("Someone else's", True, "{}")["id"]
    shared = api.create_dataset(3, "orders_1", "p_featurestore", "SELECT 1")["id"]
    foreign = api.create_chart("Total Customers", "big_number_total", shared, "{}")[
        "id"
    ]
    api.update_chart(foreign, dashboards=[other_dashboard])

    program.build(api, "p")
    assert foreign in api.charts
    removed = program.delete(api, "p")
    assert removed["dashboards"] and removed["charts"] and removed["datasets"]
    assert set(api.dashboards) == {other_dashboard}
    assert set(api.charts) == {foreign}
    assert set(api.datasets) == {shared}


def test_a_chart_shared_with_another_dashboard_survives_a_rebuild_and_a_delete():
    program, api = _dashboard_program(), FakeSuperset()
    ours = program.build(api, "p")
    other = api.create_dashboard("Other", True, "{}")["id"]
    shared = next(iter(api.charts))
    api.update_chart(shared, dashboards=[ours, other])
    program.build(api, "p")
    assert api.charts[shared]["dashboards"] == [other]
    program.delete(api, "p")
    assert shared in api.charts


def test_delete_keeps_a_dataset_another_chart_still_reads():
    program, api = _dashboard_program(), FakeSuperset()
    program.build(api, "p")
    dataset = next(iter(api.datasets))
    reader = api.create_chart("Someone's chart", "table", dataset, "{}")["id"]
    api.update_chart(
        reader, dashboards=[api.create_dashboard("Other", True, "{}")["id"]]
    )
    program.delete(api, "p")
    assert dataset in api.datasets


class FakeSemanticLayer:
    def __init__(self):
        self.compiled = "SELECT revenue FROM build_1"
        self.calls = []
        self.explored = []
        self.error = None

    def get_project(self, name):
        if name != "sales":
            return None
        layer = self

        class Project:
            id = 7

            def sql(self, metrics, group_by=None):
                layer.calls.append((metrics, group_by))
                return layer.compiled

            def explore_url(self, metric):
                # Hopsworks creates or refreshes the caller's dataset of the metrics table here.
                layer.explored.append(metric)
                if layer.error is not None:
                    raise layer.error
                form_data = {"datasource": "51__table", "viz_type": "line"}
                return (
                    "https://host/hopsworks-api/superset/explore/?form_data="
                    + quote(json.dumps(form_data))
                    + "&projectId=119"
                )

        return Project()


def test_a_metric_dataset_takes_the_sql_the_semantic_layer_compiles_on_every_run():
    program, api, semantic = _dashboard_program(), FakeSuperset(), FakeSemanticLayer()
    program.METRIC_DATASETS = [
        {
            "name": "revenue_by_month",
            "semantic_project": "sales",
            "metrics": ["revenue"],
            "group_by": ["metric_time__month"],
        }
    ]
    program.CHARTS = [{**program.CHARTS[0], "dataset": "revenue_by_month"}]

    program.build(api, "p", semantic)
    metric_dataset = next(
        i
        for i, d in api.datasets.items()
        if d["table_name"] == program.metric_dataset_name(program.METRIC_DATASETS[0])
    )
    assert api.datasets[metric_dataset]["sql"] == "SELECT revenue FROM build_1"
    assert next(iter(api.charts.values()))["datasource_id"] == metric_dataset
    assert semantic.calls == [(["revenue"], ["metric_time__month"])]

    semantic.compiled = "SELECT revenue FROM build_2"
    program.build(api, "p", semantic)
    assert api.datasets[metric_dataset]["sql"] == "SELECT revenue FROM build_2"
    assert api.refreshed == [metric_dataset]

    program.delete(api, "p")
    assert metric_dataset not in api.datasets


def test_two_dashboards_with_the_same_metric_dataset_name_keep_their_own():
    first, api, semantic = _dashboard_program(), FakeSuperset(), FakeSemanticLayer()
    entry = {"name": "revenue_by_month", "semantic_project": "sales", "metrics": ["r"]}
    first.METRIC_DATASETS = [entry]
    first.CHARTS = [{**first.CHARTS[0], "dataset": "revenue_by_month"}]
    second = _dashboard_program()
    second.TITLE = "Finance"
    second.METRIC_DATASETS = [entry]
    second.CHARTS = [{**second.CHARTS[0], "dataset": "revenue_by_month"}]

    first.build(api, "p", semantic)
    semantic.compiled = "SELECT other FROM build_2"
    second.build(api, "p", semantic)

    sql = {d["table_name"]: d["sql"] for d in api.datasets.values()}
    assert sql[first.metric_dataset_name(entry)] == "SELECT revenue FROM build_1"
    assert sql[second.metric_dataset_name(entry)] == "SELECT other FROM build_2"


def test_titles_that_differ_only_in_punctuation_name_different_datasets():
    first, second = _dashboard_program(), _dashboard_program()
    first.TITLE, second.TITLE = "Sales Overview", "Sales-Overview"
    entry = {"name": "revenue_by_month"}

    names = {first.metric_dataset_name(entry), second.metric_dataset_name(entry)}
    assert len(names) == 2
    assert all(name.startswith("sales_overview_") for name in names)


def test_a_metric_dataset_on_an_unknown_semantic_project_fails_the_run():
    program, api = _dashboard_program(), FakeSuperset()
    program.METRIC_DATASETS = [
        {"name": "x", "semantic_project": "missing", "metrics": ["m"]}
    ]
    with pytest.raises(RuntimeError, match="No semantic project named missing"):
        program.build(api, "p", FakeSemanticLayer())


SALES_METRICS = {
    "name": "sales_metrics",
    "semantic_project": "sales",
    "metric": "revenue",
}


def _revenue_chart():
    return {
        "slice_name": "Revenue",
        "dataset": "sales_metrics",
        "viz_type": "echarts_timeseries_line",
        "params": {
            "x_axis": "metric_time__day",
            "time_grain_sqla": "P1M",
            "metrics": ["revenue"],
        },
    }


class _Refused(Exception):
    def __init__(self, error_code):
        super().__init__(f"refused with {error_code}")
        self.error_code = error_code


def test_a_chart_of_metrics_reads_the_dataset_hopsworks_names_in_its_explore_link():
    program, api, semantic = _dashboard_program(), FakeSuperset(), FakeSemanticLayer()
    # The caller's dataset of sales' metrics table, which Hopsworks made, and another member's.
    api.datasets[50] = {"id": 50, "table_name": "metrics", "schema": "sales"}
    api.datasets[51] = {"id": 51, "table_name": "metrics", "schema": "sales"}
    program.SEMANTIC_DATASETS = [SALES_METRICS]
    program.CHARTS = [program.CHARTS[0], _revenue_chart()]

    program.build(api, "p", semantic)

    charts = {c["slice_name"]: c for c in api.charts.values()}
    assert charts["Revenue"]["datasource_id"] == 51
    assert charts["Revenue"]["datasource_type"] == "table"
    assert json.loads(charts["Revenue"]["params"])["metrics"] == ["revenue"]
    assert semantic.explored == ["revenue"]

    program.delete(api, "p")
    assert {50, 51} <= set(api.datasets), "Hopsworks' datasets are not the program's"


def test_without_a_semantic_connection_the_dashboard_is_left_as_it_was():
    program, api, semantic = _dashboard_program(), FakeSuperset(), FakeSemanticLayer()
    dashboard = program.build(api, "p")
    charts = set(api.charts)
    program.SEMANTIC_DATASETS = [SALES_METRICS]
    program.CHARTS = [*program.CHARTS, _revenue_chart()]
    semantic.error = _Refused(600014)

    with pytest.raises(RuntimeError, match="use METRIC_DATASETS instead"):
        program.build(api, "p", semantic)

    assert set(api.charts) == charts
    assert set(api.dashboards) == {dashboard}


def test_another_superset_failure_is_raised_as_it_is():
    program, api, semantic = _dashboard_program(), FakeSuperset(), FakeSemanticLayer()
    program.SEMANTIC_DATASETS = [SALES_METRICS]
    program.CHARTS = [_revenue_chart()]
    semantic.error = _Refused(600015)

    with pytest.raises(_Refused):
        program.build(api, "p", semantic)

    assert not api.charts and not api.dashboards


@pytest.mark.parametrize(
    ("route", "path"),
    [("/dashboard/", "dashboard"), ("/superset/dashboard/", "superset/dashboard")],
    ids=["superset-7", "superset-6"],
)
def test_the_printed_url_follows_the_route_superset_reports(route, path):
    program, api = _dashboard_program(), FakeSuperset()
    api.dashboard_route = route
    dashboard = program.build(api, "p")

    url = program.dashboard_url(api, "https://h.example/p/119", dashboard)

    assert url == f"https://h.example/hopsworks-api/superset/{path}/{dashboard}/"


# endregion

# region The app skeleton


def test_the_app_skeleton_serves_health_the_page_and_its_assets():
    pytest.importorskip("fastapi")
    from starlette.testclient import TestClient

    app = _load(APP / "app.py", "app_skeleton_under_test")
    client = TestClient(app.app)
    assert client.get("/health").json() == {"status": "ok"}
    page = client.get("/")
    assert page.status_code == 200 and "static/app.js" in page.text
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/app.css").status_code == 200
    assert client.get("/static/chart-theme.js").status_code == 200
    chart = client.get("/static/vendor/chart.umd.min.js")
    # Vendored, so the app runs without the network; the MIT header stays with it.
    assert chart.status_code == 200 and "Released under the MIT License" in chart.text
    assert (APP / "static" / "vendor" / "chart.js.LICENSE.md").is_file()


def test_the_app_skeleton_renders_an_agent_reply_as_sanitized_markdown():
    # An app showed an agent's Markdown table as text (HABLE-336). The renderer and the
    # sanitizer are vendored beside Chart.js, loaded by the page, and the helper sanitizes.
    vendor = APP / "static" / "vendor"
    marked = (vendor / "marked.umd.js").read_text(encoding="utf-8")
    purify = (vendor / "purify.min.js").read_text(encoding="utf-8")
    assert "marked v18.4.0" in marked and "MIT License" in marked
    assert "DOMPurify 3.5.1" in purify
    for licence in (
        "marked.LICENSE.md",
        "dompurify.LICENSE.txt",
        "dompurify.LICENSE-MPL.txt",
    ):
        assert (vendor / licence).is_file()
    page = (APP / "static" / "index.html").read_text(encoding="utf-8")
    assert '<script src="static/vendor/marked.umd.js"></script>' in page
    assert '<script src="static/vendor/purify.min.js"></script>' in page
    assert page.index("purify.min.js") < page.index("static/app.js")
    script = (APP / "static" / "app.js").read_text(encoding="utf-8")
    helper = script[script.index("export function renderMarkdown(") :]
    helper = helper[: helper.index("\n}\n")]
    assert "DOMPurify.sanitize(html" in helper and "marked.parse(" in helper
    assert (
        'link.rel = "noopener noreferrer"' in helper
        and 'link.target = "_blank"' in helper
    )
    assert "innerHTML" not in script
    css = (APP / "static" / "app.css").read_text(encoding="utf-8")
    assert "font-family: var(--mono)" in _css_rule(css, ".markdown pre")
    assert "background: var(--tint)" in _css_rule(css, ".markdown pre")
    # The skill and the playbook send every reply through it.
    skill = " ".join(
        (SKILLS / "dashboards" / "hops-app" / "SKILL.md").read_text("utf-8").split()
    )
    builder = " ".join((TEMPLATES / "hops-app-builder.md").read_text("utf-8").split())
    for text in (skill, builder):
        assert "renderMarkdown(element," in text
        assert "never as text or through `innerHTML`" in text


def test_the_vendored_marked_renders_tables_and_code():
    sample = "# Deals\n\n| stage | deals |\n|---|---:|\n| won | 40 |\n\n```sql\nSELECT 1\n```\n"
    done = subprocess.run(
        [
            "node",
            "-e",
            "const m = require(process.argv[1]);"
            "process.stdout.write(m.parse(process.argv[2], {async: false, gfm: true}));",
            str(APP / "static" / "vendor" / "marked.umd.js"),
            sample,
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-400:]
    assert "<h1>Deals</h1>" in done.stdout
    assert (
        "<th>stage</th>" in done.stdout and '<td align="right">40</td>' in done.stdout
    )
    assert '<pre><code class="language-sql">SELECT 1' in done.stdout


def test_the_app_skeleton_shows_nothing_of_another_app():
    # A copy of the skeleton is served in the Preview before the app's own page is written:
    # it names no app and calls no API route, so it shows no other app and no error.
    pytest.importorskip("fastapi")
    from starlette.testclient import TestClient

    app = _load(APP / "app.py", "app_skeleton_blank")
    routes = {r.path for r in app.app.routes}
    assert not [r for r in routes if r.startswith("/api")], routes
    script = (APP / "static" / "app.js").read_text(encoding="utf-8")
    loader = (APP / "static" / "hops.js").read_text(encoding="utf-8")
    page = TestClient(app.app).get("/").text
    # hops.js's own fetch only: nothing calls it.
    assert script.count("fetch(") == 0 and loader.count("fetch(") == 1
    for code in (script, loader):
        assert not re.findall(r"(?:getJSON|postJSON)\(\s*[`\"']", code)
    assert "<h1>App</h1>" in page and 'class="sub"' not in page
    assert "aria-busy" not in page and 'class="loading"' not in page


def _css_rule(css, selector):
    found = re.search(rf"(?m)^{re.escape(selector)} \{{([^}}]*)\}}", css)
    assert found, f"app.css has no rule for {selector}"
    return found.group(1)


def test_an_edit_replaces_the_skeleton_owned_files_first():
    root = Path(__file__).resolve().parents[2]
    built = (
        root / "hopsworks/skills/dashboards/hops-app/references/hops-app-built.md"
    ).read_text(encoding="utf-8")
    playbook = (root / "hopsworks/cli/templates/hops-app-builder.md").read_text(
        encoding="utf-8"
    )
    edit = playbook[playbook.index("- **edit:**") : playbook.index("- **delete:**")]

    for text in (" ".join(built.split()), " ".join(edit.split())):
        assert "`static/chart-theme.js` and `static/vendor/`" in text
        assert "`static/hops.js`" in text
    assert "replaced with the skeleton's current copy" in " ".join(built.split())
    assert edit.index("copy the skeleton's current") < edit.index("change the source")


def test_the_app_skeleton_has_two_modes_its_primitives_and_click_motion():
    # An app built on a skeleton without them came out clean and flat: a small title, a row of
    # figures and a table, light only, with nothing that answers a click.
    static = APP / "static"
    css = (static / "app.css").read_text(encoding="utf-8")
    page = (static / "index.html").read_text(encoding="utf-8")
    script = (static / "app.js").read_text(encoding="utf-8")
    design = (SKILLS / "dashboards" / "hops-design" / "SKILL.md").read_text(encoding="utf-8")

    # Both modes set the same variables, and the dark values are the hops-design dark column.
    dark = re.findall(r'(?:data-theme="light"\]\)|data-theme="dark"\]) \{(.*?)\n\s*\}', css, re.S)
    assert len(dark) == 2 and dark[0].split() == dark[1].split()
    assert "color-scheme: dark" in dark[0]
    for name, variable in [("background", "--bg"), ("muted", "--tint"), ("border", "--line"), ("text", "--text"), ("muted text", "--muted")]:
        value = re.search(rf"\| {name} \| `#[0-9a-f]{{6}}` \| `(#[0-9a-f]{{6}})`", design).group(1)
        assert f"{variable}: {value};" in dark[0], name
    # The pick is applied before the stylesheet loads, and the page holds the button.
    assert page.index('localStorage.getItem("hops-theme")') < page.index('href="static/app.css"')
    assert '<button class="mode" id="mode" type="button">' in page
    assert 'localStorage.setItem("hops-theme"' in script and "hopsChart?.theme(" in script

    # The primitives a layout is composed from.
    for selector in [".hero", ".display .figure", ".split", ".stage", ".sheet", ".thumb", ".badge", ".share"]:
        assert _css_rule(css, selector), selector
    sheet = _css_rule(css, ".sheet")
    assert "box-shadow" in sheet
    # Only a page-shaped sheet reserves a page's height; a verdict or a record is as tall as its
    # content, or look reports the reserved space as an empty gap.
    assert "min-height" not in sheet and "min-height" in _css_rule(css, ".sheet.page")
    # The toolbar's padding shorthand comes after the select rule: without its own right
    # padding a toolbar select's text runs under the chevron.
    toolbar = css.index(".toolbar input, .toolbar select, .toolbar button {")
    assert css.index(".toolbar select { padding-right: var(--s6); }") > toolbar
    # The sheet follows the mode: paper tokens only, no light value of its own. A prod app in dark
    # mode showed a white sheet on its dark page (2026-12-09).
    assert "color-scheme" not in sheet and not re.search(r"#[0-9a-f]{3,6}", sheet)
    for name, variable in [("paper", "--paper"), ("paper border", "--paper-line")]:
        value = re.search(rf"\| {name} \| `#[0-9a-f]{{6}}` \| `(#[0-9a-f]{{6}})`", design).group(1)
        assert f"{variable}: {value};" in dark[0], name
    # The stage is a plain tint: a dotted ground around an empty sheet read as a placeholder.
    assert "background-image" not in _css_rule(css, ".stage")

    # A click answers; a load moves nothing; reduced motion stops all of it.
    assert "transform: scale(0.96)" in _css_rule(css, "button:active")
    assert ".acted .sheet.swap { animation:" in css
    assert "animation" not in sheet
    assert 'root.classList.add("acted")' in script
    assert "prefers-reduced-motion: reduce" in css

    # No accent line on one edge of a rounded box.
    for rule in re.findall(r"\{([^}]*border-radius[^}]*)\}", css):
        if "border-radius: 0" in rule:
            continue
        assert not re.search(r"border-(top|left|bottom|right)(-color)?:[^;]*var\(--(accent|chart)", rule), rule

    for words in [
        "**Appeal.**",
        "Two modes, always",
        "Every click answers",
        "never a load",
        "No accent line on one edge",
        "always on\n  a hairline",
        "No text for its own sake",
        "never a sentence",
        "never a light box on a dark page",
        "No panel on a fill of its own colour",
    ]:
        assert words in design, words


def test_the_app_skeleton_has_underline_tabs_and_a_question_box():
    # An app without them invented its own: filled accent buttons as tabs and a
    # browser-default textarea.
    css = (APP / "static" / "app.css").read_text(encoding="utf-8")
    assert "display: flex" in _css_rule(css, ".tabs")
    tab = _css_rule(css, ".tab")
    assert "background: none" in tab and "border-bottom: 2px solid transparent" in tab
    selected = _css_rule(css, '.tab[aria-selected="true"]')
    assert "border-bottom-color: var(--accent)" in selected
    assert "background" not in selected
    assert "outline" in _css_rule(css, ".tab:focus-visible")

    box = _css_rule(css, ".ask")
    assert "width: 100%" in box and "border: 1px solid var(--line)" in box
    assert "border-color: var(--accent)" in _css_rule(css, ".ask:focus-within")
    area = _css_rule(css, ".ask textarea")
    assert "width: 100%" in area and "field-sizing: content" in area
    assert re.search(r"min-height: [\d.]+rem", area)
    assert re.search(r"max-height: [\d.]+rem", area)
    assert "max-width" not in box + area
    # A textarea outside the box takes the input look, never the browser's.
    assert "input, select, textarea {" in css

    # Only tokens: no colour the skeleton did not already have.
    added = css[css.index(".tabs {") : css.index("#result")]
    assert not re.findall(r"#[0-9a-fA-F]{3,8}\b|rgba?\(", added)


@pytest.mark.parametrize(
    "script", [APP / "static" / "app.js"]
)
def test_the_app_skeleton_scripts_select_a_tab_by_click_and_keys(script):
    text = script.read_text(encoding="utf-8")
    assert 'setAttribute("aria-selected"' in text and "aria-controls" in text
    assert "panel.hidden" in text and "tabIndex" in text
    for key in ("ArrowRight", "ArrowLeft", "Home", "End"):
        assert key in text


def test_the_skills_name_the_tabs_and_the_question_box():
    dashboards = SKILLS / "dashboards"
    skill = (dashboards / "hops-app" / "SKILL.md").read_text(encoding="utf-8")
    assert "`.tabs`" in skill and "`form.ask`" in skill
    look = (dashboards / "hops-app" / "references" / "look.md").read_text(
        encoding="utf-8"
    )
    assert '<div class="tabs" role="tablist"' in look
    assert '<button class="tab" role="tab" type="button"' in look
    assert 'role="tabpanel"' in look and 'aria-selected="true"' in look
    assert '<form class="ask">' in look and "<textarea" in look
    # A filled button as a tab is named as the wrong way.
    assert "a filled button is an action, not a tab" in look
    design = (dashboards / "hops-design" / "SKILL.md").read_text(encoding="utf-8")
    assert (
        "never filled buttons" in design
        and "`.tabs`" in design
        and "`form.ask`" in design
    )
    builder = (TEMPLATES / "hops-app-builder.md").read_text(encoding="utf-8")
    assert "underline tabs, the question box" in builder


def test_apps_get_primitives_and_qualities_not_a_page_frame():
    # Every app came out with the same title band, hero figure on one side and tinted stage on
    # the other, so a camera app and a receipt reader looked as if made from one template
    # (Lex, 2026-12-10: "just primitives rules", "qualitative specs", "UNLESS its a chat").
    references = SKILLS / "dashboards" / "hops-app" / "references"
    design = " ".join(
        (SKILLS / "dashboards" / "hops-design" / "SKILL.md").read_text(encoding="utf-8").split()
    )
    look = " ".join((references / "look.md").read_text(encoding="utf-8").split())
    builder = " ".join(
        (TEMPLATES / "hops-app-builder.md").read_text(encoding="utf-8").split()
    )
    assert "### Layout: qualities, not a frame" in design
    assert "They give no page frame" in design
    assert "never share one" in design
    # A chat app keeps its frame.
    assert "A chat app is the exception" in design and "keeps its chat frame" in design
    for text in (design, look, builder):
        assert "header class=\"band\"" not in text
        assert "The first screen is the hero" not in text
    assert "None of them is a page frame" in look
    assert '<section class="hero">' not in look
    assert "compose the layout from what this app does" in builder
    assert "no fixed title band, no hero beside a stage and no tinted panel behind a card" in builder
    # The skeleton and the example carry no band; the mode button stands on its own.
    css = (APP / "static" / "app.css").read_text(encoding="utf-8")
    assert not re.search(r"\.band(?![\w-])", css)
    assert "justify-self: start" in _css_rule(css, ".mode")
    assert "position: fixed" in _css_rule(css, "body[data-starting]::before")
    for base in (APP, APP_EXAMPLE):
        page = (base / "static" / "index.html").read_text(encoding="utf-8")
        assert 'class="band"' not in page and "<header" not in page


def test_an_app_splits_its_views_and_sets_no_card_on_a_tinted_panel():
    # A prod app came out as one long page (stats, a chart card, two charts, a trades table)
    # with its chart card on a tinted stage, a box on a fill (Lex, 2026-12-10: "its not doing
    # tabs/pages and it still has that odd background hero thing").
    references = SKILLS / "dashboards" / "hops-app" / "references"
    design = " ".join(
        (SKILLS / "dashboards" / "hops-design" / "SKILL.md").read_text(encoding="utf-8").split()
    )
    look = " ".join((references / "look.md").read_text(encoding="utf-8").split())
    builder = " ".join(
        (TEMPLATES / "hops-app-builder.md").read_text(encoding="utf-8").split()
    )
    assert "**More than one view is split, never stacked.**" in design
    assert "never stacks every section down one long page" in design
    assert "each other view as a tab with its panel or a page of its own" in builder
    assert "never one long page" in builder
    assert "the hero and every section" not in builder and "the band" not in builder
    assert "the lead view first" in look
    # No card on a tinted panel: the sheet sits on the page's own ground.
    assert "never inside a tinted panel" in design
    assert "The stage is a plain tint" not in design
    assert "plain tinted stage" not in look and "`.hero` of two children" not in look
    assert "a `.stage` around it has no fill" in look
    assert "hero's headline side" not in look
    # Dense or stacked bars carry no value labels; the Numbers table holds them.
    assert "carry no value labels (`hopsLabels: false`)" in design


@pytest.mark.parametrize("base", [APP, APP_EXAMPLE])
def test_the_app_skeleton_and_example_use_only_relative_urls(base):
    script = (base / "static" / "app.js").read_text(encoding="utf-8")
    page = (base / "static" / "index.html").read_text(encoding="utf-8")
    calls = re.findall(r"getJSON\(\s*[`\"']([^`\"']+)", script)
    assert calls or base == APP
    for url in calls:
        assert not url.startswith(("/", "http")), url
    for url in re.findall(r'(?:src|href)="([^"]+)"', page):
        assert not url.startswith(("/", "http")), url
    assert "cdn" not in page.lower() and "https://" not in page


@pytest.mark.skipif(os.name == "nt", reason="Windows has no POSIX file modes")
def test_trino_env_writes_the_connection_to_a_private_file(tmp_path):
    ca = tmp_path / "ca_chain.pem"
    ca.write_text("CA", encoding="utf-8")
    (tmp_path / "trino_env.py").write_text(
        (TRINO_JS / "trino_env.py").read_text(encoding="utf-8"), encoding="utf-8"
    )
    (tmp_path / "hopsworks.py").write_text(
        f"CA = {str(ca)!r}\n"
        + textwrap.dedent(
            """
            class _Trino:
                def get_basic_auth(self):
                    return "Demo__meb10000", "p'w $(x) \\\\"
                def get_host(self):
                    return "coordinator.trino.service.consul"
                def get_port(self):
                    return 8443
                def _get_ca_chain_path(self, verify):
                    return CA

            class _Project:
                name = "Demo"
                backing_name = "Demo"
                def get_trino_api(self):
                    return _Trino()

            def login():
                return _Project()
            """
        ),
        encoding="utf-8",
    )
    target = tmp_path / "trino.json"
    done = subprocess.run(
        [sys.executable, "trino_env.py"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
        env={
            **os.environ,
            "PYTHONPATH": str(tmp_path),
            "TRINO_CONNECTION": str(target),
            "HOPSWORKS_HOSTNAME_VERIFICATION": "false",
        },
    )
    # The password is never printed, so it reaches no log.
    assert "p'w" not in done.stdout + done.stderr
    assert target.stat().st_mode & 0o777 == 0o600
    assert json.loads(target.read_text(encoding="utf-8")) == {
        "server": "https://coordinator.trino.service.consul:8443",
        "user": "Demo__meb10000",
        "password": "p'w $(x) \\",
        "ca": str(ca),
        "verifyHostname": False,
        "schema": "demo_featurestore",
    }


def test_the_app_example_ranks_in_the_query_engine_with_bound_values(monkeypatch):
    pytest.importorskip("fastapi")
    from starlette.testclient import TestClient

    app = _load(APP_EXAMPLE / "app.py", "app_example_top")
    app._cache.clear()
    executed = []

    class _Cursor:
        def execute(self, sql, params):
            executed.append((sql, params))
            self.params = params

        def fetchall(self):
            if "WHERE customer_id = ?" in executed[-1][0]:
                return [(0.4, "2026-02-01 00:00:00")] if self.params == (3,) else []
            return [(3, 0.7), (2, 0.5)]

    monkeypatch.setattr(app, "_connection", lambda: SimpleNamespace(cursor=_Cursor))
    client = TestClient(app.app)
    assert client.get("/api/top?limit=2").json() == [
        {"customer_id": 3, "score": 0.7},
        {"customer_id": 2, "score": 0.5},
    ]
    sql, params = executed[0]
    # Latest per customer and the top k are the engine's work; the limit is a bound value.
    assert (
        "ROW_NUMBER() OVER (PARTITION BY customer_id ORDER BY predicted_at DESC)" in sql
    )
    assert "ORDER BY score DESC" in sql and "LIMIT ?" in sql and params == (2,)
    assert '"telco_churn_predictions_1"' in sql
    # A repeated request inside the cache window does not query again.
    client.get("/api/top?limit=2")
    assert len(executed) == 1
    assert client.get("/api/top?limit=100000").status_code == 422
    assert client.get("/api/customers/3").json()["score"] == 0.4
    assert executed[-1][1] == (3,) and "LIMIT 1" in executed[-1][0]
    assert client.get("/api/customers/9").status_code == 404


def test_the_trino_js_app_queries_on_the_server_and_uses_relative_urls():
    server = (TRINO_JS / "server.js").read_text(encoding="utf-8")
    script = (APP / "static" / "app.js").read_text(encoding="utf-8")
    page = (APP / "static" / "index.html").read_text(encoding="utf-8")
    assert '"/health"' in server and "ssl: { ca:" in server
    assert "trino-client" not in script and "service.consul" not in script
    for url in re.findall(r"fetch\(\s*[`\"']([^`\"']+)", script):
        assert not url.startswith(("/", "http")), url
    for url in re.findall(r'(?:src|href)="([^"]+)"', page):
        assert not url.startswith(("/", "http")), url
    # The Node start brings no page of its own: it serves the skeleton's static/, with
    # vendor/ below it, and no API route until the app writes one.
    assert not (TRINO_JS / "static").exists()
    assert "const routes = {};" in server
    assert "path.startsWith(STATIC + sep)" in server
    # A failed read answers words and a retry, never the exception text.
    assert '"Retry-After": "3"' in server and '"Something went wrong."' in server
    assert server.count("{ detail: error.message }") == 1 and "error instanceof Unavailable" in server
    assert json.loads((TRINO_JS / "package.json").read_text())["main"] == "server.js"


# endregion


# region Lint


def _lint(target):
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "tests/unit/test_lint.py"],
        cwd=target,
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_new_system_passes_its_own_lint_test(tmp_path):
    pytest.importorskip("ruff")
    new_system = _load(REQS / "new_system.py")
    target = new_system.create(tmp_path / "telco-churn")
    done = _lint(target)
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_files_a_build_copies_in_pass_the_systems_rules(tmp_path):
    """The generator, the reference examples and the app skeleton become the system's code."""
    pytest.importorskip("ruff")
    new_system = _load(REQS / "new_system.py")
    target = new_system.create(tmp_path / "helpdesk-example")
    package = target / "src" / "helpdesk_example"
    shutil.copy(
        SKILLS / "data" / "hops-synthetic-data" / "references" / "generator.py",
        package / "synthetic_data.py",
    )
    for name in ("agent.py", "ingest_docs.py", "register_embedder.py"):
        shutil.copy(REQS / "rag_agent" / name, package / name)
    shutil.copytree(REQS / "rag_agent" / "app", target / "app")
    shutil.copytree(APP, target / "app-skeleton")
    for name in (
        "hm_features.py",
        "train_retrieval.py",
        "train_ranker.py",
        "predictor.py",
    ):
        shutil.copy(REQS / "recommender" / name, package / f"recs_{name}")
    shutil.copytree(REQS / "recommender" / "app", target / "recs-app")
    shutil.copy(REQS / "kumo_run" / "register_kumo.py", package / "register_kumo.py")
    shutil.copy(REQS / "kumo_run" / "predictor.py", package / "kumo_predictor.py")
    shutil.copytree(REQS / "kumo_run" / "app", target / "run-app")
    done = _lint(target)
    assert done.returncode == 0, done.stdout + done.stderr


# endregion


# region Hops Run with Kumo Tabular


KUMO = REQS / "kumo_run"


def _kumo_rules(monkeypatch):
    monkeypatch.syspath_prepend(str(KUMO / "app"))
    return _load(KUMO / "app" / "game_rules.py", "game_rules")


def test_the_rules_label_every_situation_with_a_move_the_hops_can_make(monkeypatch):
    rules = _kumo_rules(monkeypatch)
    every = rules.situations()
    # Three lanes, each with an empty row or one or two of the three obstacle kinds.
    assert len(every) == 3 * (1 + 3 * 3 + 3 * 9)
    for lane, near in every:
        move = rules.rule_move(lane, near)
        assert not (move == "left" and lane == "left")
        assert not (move == "right" and lane == "right")
    assert rules.rule_move("centre", {"centre": "wall", "left": "wall"}) == "right"
    assert rules.rule_move("left", {"left": "low"}) == "up"
    assert rules.rule_move("right", {"right": "bar"}) == "down"
    assert rules.rule_move("centre", {"left": "wall"}) == "hold"

    context, held_out = rules.split()
    assert len(context) + len(held_out) == len(every)
    assert len(held_out) == round(len(every) * 0.3)
    seen = {tuple(sorted(r.items())) for r in context}
    for lane, near in held_out:
        assert (
            tuple(
                sorted(
                    {
                        **rules.features(lane, near),
                        "move": rules.rule_move(lane, near),
                    }.items()
                )
            )
            not in seen
        )
    assert set(context[0]) == {"lane", "left_lane", "centre_lane", "right_lane", "move"}

    row, allowed = rules.query(
        {
            "lane": "left",
            "airborne": True,
            "ahead": [{"distance": 30, "lanes": {"left": "wall"}}],
        }
    )
    assert row == {
        "lane": "left",
        "left_lane": "wall",
        "centre_lane": "open",
        "right_lane": "open",
    }
    assert allowed == ["hold", "right", "down"]
    with pytest.raises(ValueError):
        rules.query({"lane": "up"})


@needs_cluster_python
def test_the_game_asks_kumo_and_keeps_one_board(monkeypatch, tmp_path):
    pytest.importorskip("fastapi")
    from starlette.testclient import TestClient

    _kumo_rules(monkeypatch)
    monkeypatch.setenv("BOARD_FILE", str(tmp_path / "board.json"))
    game = _load(KUMO / "app" / "app.py", "kumo_app_under_test")
    asked = []

    def classify(rows):
        asked.append(rows)
        return [
            {"probabilities": {"left": 0.5, "right": 0.2, "hold": 0.3}, "seconds": 0.4}
        ]

    monkeypatch.setattr(game, "classify", classify)
    monkeypatch.setattr(game, "_kumo", lambda: {"model": "kumo_tabular v1"})
    client = TestClient(game.app)
    page = client.get("/").text
    assert "No runs yet" in page and "{{" not in page and "static/pilot.js" in page

    # In the left lane the hops cannot go left: that probability is masked and the rest renormalised.
    decision = client.post(
        "/api/decide", json={"lane": "left", "airborne": False, "ahead": []}
    ).json()
    assert asked == [
        [
            {
                "lane": "left",
                "left_lane": "open",
                "centre_lane": "open",
                "right_lane": "open",
            }
        ]
    ]
    assert decision["moves"] == ["hold", "right", "up", "down"]
    assert decision["probabilities"] == pytest.approx([0.6, 0.4, 0.0, 0.0])
    assert decision["pilot"] == "kumo" and "kumo_tabular v1" in decision["model"]

    # A player's run needs a takeoff key and the time to have flown it.
    key = client.post("/api/runs/start").json()["runKey"]
    too_far = client.post(
        "/api/runs",
        json={"name": "jim", "distance": 5000, "durationMs": 1000, "runKey": key},
    )
    assert too_far.status_code == 400
    unknown = client.post(
        "/api/runs",
        json={
            "name": "jim",
            "distance": 10,
            "durationMs": 500,
            "runKey": "00000000-0000-0000-0000-000000000000",
        },
    )
    assert unknown.status_code == 400
    monkeypatch.setitem(game.started_runs, key, game.started_runs[key] - 10)
    assert (
        client.post(
            "/api/runs",
            json={"name": "jim", "distance": 300, "durationMs": 5000, "runKey": key},
        ).json()["rank"]
        == 1
    )

    pilot = client.post(
        "/api/runs",
        json={
            "name": "Kumo Tabular",
            "pilot": "kumo",
            "distance": 200,
            "durationMs": 4000,
            "runKey": str(uuid.uuid4()),
        },
    ).json()
    assert (pilot["number"], pilot["best"]) == (1, 200)
    assert [r["pilot"] for r in pilot["runs"]] == ["player", "kumo"]
    # The board is kept: a new process reads it back.
    assert len(game.Board(tmp_path / "board.json").runs) == 2


def test_kumo_is_registered_once_per_revision():
    registration = _load(KUMO / "register_kumo.py", "register_kumo_under_test")
    assert registration.FILES[0] == "small/classifier.pt"

    class Registry:
        def __init__(self, descriptions):
            self.models = [type("M", (), {"description": d})() for d in descriptions]

        def get_models(self, name):
            return self.models

    revision = registration.REVISION
    assert registration.already_registered(
        Registry([f"NVIDIA Kumo Tabular (small) ..., nvidia/Kumo-Tabular@{revision}"]),
        "m",
        revision,
    )
    # The medium checkpoint at the same revision is another model.
    assert not registration.already_registered(
        Registry([f"NVIDIA Kumo Tabular (medium) ..., nvidia/Kumo-Tabular@{revision}"]),
        "m",
        revision,
    )
    assert not registration.already_registered(
        Registry(["(small) @other"]), "m", revision
    )


def test_kumo_is_registered_under_the_systems_name(monkeypatch):
    # Deleting a system with its assets deletes a model whose description names it.
    registration = _load(KUMO / "register_kumo.py", "register_kumo_named")
    created = {}

    class Model:
        def save(self, directory):
            created["saved"] = directory

    class Registry:
        torch = SimpleNamespace(
            create_model=lambda **kwargs: created.update(kwargs) or Model()
        )

        def get_models(self, name):
            return []

    login = SimpleNamespace(get_model_registry=lambda: Registry())
    monkeypatch.setitem(sys.modules, "hopsworks", SimpleNamespace(login=lambda: login))
    monkeypatch.setattr(registration, "download", lambda directory, revision: None)
    assert registration.main(["--system", "my-run"]) == 0
    assert created["description"].startswith("my-run: NVIDIA Kumo Tabular (small)")
    assert registration.REVISION in created["description"]


# endregion


@needs_cluster_python
def test_the_template_metrics_handle_ties_and_probabilities():
    evaluate = _load(TEMPLATE / "src" / "slug_pkg" / "evaluate.py", "template_metrics")
    # Tied scores give one threshold, whatever the row order.
    assert evaluate.pr_auc([1, 0], [0.5, 0.5]) == 0.5
    assert evaluate.pr_auc([0, 1], [0.5, 0.5]) == 0.5
    assert evaluate.pr_auc([1, 0, 1], [0.9, 0.5, 0.1]) == pytest.approx((1 + 2 / 3) / 2)
    assert evaluate.roc_auc([0, 0, 1, 1], [0.1, 0.2, 0.8, 0.9]) == 1.0
    assert evaluate.roc_auc([0, 1], [0.5, 0.5]) == 0.5
    assert evaluate.roc_auc([1, 0, 1, 0], [0.9, 0.5, 0.1, 0.3]) == 0.5
    assert evaluate.accuracy([0, 1], [0.1, 0.9]) == 1.0
    assert evaluate.accuracy(["a", "b"], ["a", "c"]) == 0.5


def test_an_app_is_smoke_tested_at_its_pod_not_through_a_port_forward():
    """A Hopsworks terminal refuses `kubectl port-forward`, so no guide may tell a build to use one."""
    folder = SKILLS / "dashboards" / "hops-app"
    skill = "\n".join(
        (folder / name).read_text(encoding="utf-8")
        for name in ("SKILL.md", "references/hops-app-built.md")
    )
    builder = (TEMPLATES / "hops-app-builder.md").read_text(encoding="utf-8")
    for text in (skill, builder):
        assert "{.status.podIP}" in text
        assert 'kubectl port-forward "$POD"' not in text
        assert "through `kubectl port-forward`" not in text


# What `kubectl` in a Hopsworks terminal refuses: the verbs its wrapper rejects
# (docker-images, terminal-server/kubectl-wrapper.sh) and the kinds its Role does not let it read
# (hopsworks-ee, TerminalKubectlAccessController.buildTerminalKubectlRole).
_REFUSED_VERBS = (
    "create|apply|patch|replace|edit|scale|annotate|label|exec|cp|port-forward|attach|run|expose|"
    "rollout|drain|cordon|uncordon|taint|certificate|auth|api-resources|api-versions|cluster-info|"
    "config|debug|proxy"
)
_UNREADABLE_KINDS = (
    "scaledobject|hpa|interceptorroute|ingress|inferenceservice|ksvc|secret|pvc"
)


def _guide_lines():
    for path in sorted([*SKILLS.rglob("*.md"), *TEMPLATES.glob("*.md")]):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if "kubectl" in line:
                yield f"{path.relative_to(SKILLS.parent)}:{number}", line


def test_no_guide_tells_a_terminal_to_run_a_kubectl_command_it_refuses():
    import re

    verb = re.compile(rf"kubectl`?\s+(?:-\S+\s+)*`?({_REFUSED_VERBS})\b")
    says_so = re.compile(r"refus|cannot|not allowed|may not", re.IGNORECASE)
    for where, line in _guide_lines():
        if verb.search(line):
            assert says_so.search(line), f"{where} runs a refused kubectl verb: {line}"


def test_a_kubectl_read_a_terminal_may_not_make_is_marked_as_an_administrators():
    import re

    read = re.compile(rf"kubectl (?:get|describe) [^`]*\b({_UNREADABLE_KINDS})\b")
    for where, line in _guide_lines():
        if read.search(line):
            assert "administrator" in line, (
                f"{where} reads a kind a terminal cannot: {line}"
            )


def test_a_terminals_kubectl_is_given_no_namespace():
    """The wrapper pins the project's namespace and refuses any other, so a guide passes none."""
    for where, line in _guide_lines():
        if "-n <project>" in line or "--namespace <project>" in line:
            raise AssertionError(f"{where} names a namespace: {line}")
    debug = (SKILLS / "platform" / "hops-kubectl-debug" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    # Services stopped being deletable from a terminal.
    assert "permit deletion of pods, deployments," in debug
    assert "ConfigMaps and services are readable but not deletable" in debug


class FakeFeatureView:
    """A feature view over one frame that, like the query service, returns rows in a new order per read.

    Like the backend, each split or `training_data` call registers a training dataset version
    holding its time bounds, and a read by version reruns the query with those bounds.
    """

    def __init__(self, rows):
        self.rows, self.reads, self.versions = rows, 0, {}

    def _register(self, bounds):
        version = len(self.versions) + 1
        self.versions[version] = bounds
        self.last = version
        return version

    def get_last_accessed_training_dataset(self):
        return self.last

    def _shuffled(self, frame):
        self.reads += 1
        return frame.sample(frac=1, random_state=self.reads).reset_index(drop=True)

    def _xy(self, frame, primary_key):
        frame = self._shuffled(frame)
        x = frame.drop(columns=["won"] + ([] if primary_key else ["deal_id"]))
        return x, frame[["won"]]

    def _until(self, end_time, primary_key):
        frame = self.rows if end_time is None else self.rows[self.rows.ts <= end_time]
        return self._xy(frame, primary_key)

    def _parts(self, bounds):
        parts = []
        for part in ("train", "validation", "test"):
            start, end = bounds[f"{part}_start"], bounds[f"{part}_end"]
            parts.append(
                self._xy(
                    self.rows[(self.rows.ts >= start) & (self.rows.ts < end)], False
                )
            )
        (x_tr, y_tr), (x_va, y_va), (x_te, y_te) = parts
        return x_tr, x_va, x_te, y_tr, y_va, y_te

    def training_data(self, end_time=None, primary_key=False, statistics_config=None):
        self._register({"end_time": end_time})
        return self._until(end_time, primary_key)

    def get_training_data(self, training_dataset_version, primary_key=False):
        return self._until(
            self.versions[training_dataset_version]["end_time"], primary_key
        )

    def train_validation_test_split(self, statistics_config=None, **bounds):
        self._register(bounds)
        return self._parts(bounds)

    def get_train_validation_test_split(self, training_dataset_version):
        if training_dataset_version in self.versions:
            return self._parts(self.versions[training_dataset_version])
        self.materialized = training_dataset_version
        x, y = self._xy(self.rows, False)
        return x, x, x, y, y, y


def _deals(days=60):
    import pandas as pd

    start = datetime(2026, 8, 1)
    return pd.DataFrame(
        {
            "deal_id": [i % 40 for i in range(days * 10)],
            "ts": [start + timedelta(hours=i * 2.4) for i in range(days * 10)],
            "amount": [float(i % 17) for i in range(days * 10)],
            "won": [i % 3 == 0 for i in range(days * 10)],
        }
    )


def _harness_case(kind):
    split = {"kind": kind, "validation_fraction": 0.15, "test_fraction": 0.15}
    if kind == "temporal":
        split["start"] = "2026-08-01T00:00:00"
    return (
        {"split": split, "harness": {"evaluate": "src/x/evaluate.py", "commit": "abc"}},
        {"problem": {"entity": "deal_id", "label_maturity": "7 days"}},
    )


@needs_cluster_python
@pytest.mark.parametrize("kind", ["random", "grouped", "temporal"])
def test_a_frozen_in_memory_split_reads_the_same_rows_after_appends(kind):
    evaluate = _load(TEMPLATE / "src" / "slug_pkg" / "evaluate.py", "template_harness")
    import pandas as pd

    rows = _deals()
    fv = FakeFeatureView(rows)
    training, requirements = _harness_case(kind)
    record, parts = evaluate.freeze(fv, training, requirements, datetime(2026, 9, 20))
    training["harness"].update(record)
    assert all(record["parts"][p]["rows"] for p in evaluate.PARTS)

    later = rows.assign(ts=rows.ts + timedelta(days=120))
    fv.rows = pd.concat([rows, later], ignore_index=True)
    again = evaluate.read_parts(fv, training, requirements)
    assert {p: evaluate.fingerprint(*again[p]) for p in again} == record["parts"]
    evaluate.read_parts(fv, training, requirements)
    assert list(fv.versions) == [record["in_memory_version"]] == [1]
    assert all("deal_id" not in x.columns for x, _ in parts.values())


@needs_cluster_python
def test_a_row_changed_inside_the_frozen_split_stops_the_run():
    evaluate = _load(
        TEMPLATE / "src" / "slug_pkg" / "evaluate.py", "template_harness_drift"
    )
    rows = _deals()
    fv = FakeFeatureView(rows)
    training, requirements = _harness_case("random")
    record, _ = evaluate.freeze(fv, training, requirements, datetime(2026, 9, 20))
    training["harness"].update(record)

    changed = rows.copy()
    changed.loc[3, "amount"] = 999.0
    fv.rows = changed
    with pytest.raises(
        SystemExit,
        match=r"data changed inside the frozen split \(\w+: \d+ rows recorded, \d+ now\): refreeze, which starts a new round",
    ):
        evaluate.read_parts(fv, training, requirements)
    assert evaluate.read_parts(fv, training, requirements, check=False)


@needs_cluster_python
def test_a_harness_frozen_as_a_training_dataset_still_reads_it():
    evaluate = _load(
        TEMPLATE / "src" / "slug_pkg" / "evaluate.py", "template_harness_td"
    )
    fv = FakeFeatureView(_deals())
    training, requirements = _harness_case("random")
    training["harness"]["training_dataset_version"] = 3
    parts = evaluate.read_parts(fv, training, requirements)
    assert fv.materialized == 3 and set(parts) == set(evaluate.PARTS)


def test_the_app_example_aggregates_in_the_query_engine(monkeypatch):
    pytest.importorskip("fastapi")
    from starlette.testclient import TestClient

    app = _load(APP_EXAMPLE / "app.py", "app_example_charts")
    app._cache.clear()
    executed = []

    class _Cursor:
        def execute(self, sql, params):
            executed.append((sql, params))

        def fetchall(self):
            if "date_trunc" in executed[-1][0]:
                return [("2026-10-01", 0.25), ("2026-10-02", 0.5)]
            return [("high", 3), ("low", 7)]

    monkeypatch.setattr(app, "_connection", lambda: SimpleNamespace(cursor=_Cursor))
    client = TestClient(app.app)
    assert client.get("/api/trend").json() == [
        {"day": "2026-10-01", "score": 0.25},
        {"day": "2026-10-02", "score": 0.5},
    ]
    sql, params = executed[0]
    assert "GROUP BY 1" in sql and params == (app.TREND_DAYS,)
    # Every band is listed, an empty one with zero customers.
    assert client.get("/api/bands").json() == [
        {"band": "high", "customers": 3},
        {"band": "mid", "customers": 0},
        {"band": "low", "customers": 7},
    ]
    sql, params = executed[1]
    assert "ROW_NUMBER() OVER (PARTITION BY customer_id" in sql and params == (0.6, 0.3)


def test_every_piece_has_an_exit_check_the_cli_can_run():
    import click
    from hopsworks.cli.main import cli

    text = (TEMPLATES / "hops.md").read_text(encoding="utf-8")
    table = text.split("## Pieces", 1)[1].split("\n1. ", 1)[0]
    rows = [r for r in table.splitlines() if r.startswith("| ") and "---" not in r][1:]
    assert len(rows) >= 7
    ctx = click.Context(cli)
    for row in rows:
        check = row.split(" | ")[3]
        for command in re.findall(r"`hops ([a-z ]+)", check):
            cmd = cli
            for word in command.split():
                if not isinstance(cmd, click.Group):
                    break
                cmd = cmd.get_command(ctx, word) or cmd
            assert not isinstance(cmd, click.Group), (row, command)


def test_no_next_step_offer_holds_an_app():
    text = " ".join((TEMPLATES / "hops.md").read_text(encoding="utf-8").split())
    rules = text.split("## Rules", 1)[1].split(" ## ", 1)[0]
    assert "an app over it" not in rules
    assert "an app or an ML system over it" not in text
    assert "a dashboard or an app over it, or the whole ML system" not in text
    assert "or an app the request did not name is offered" not in text


def test_a_score_request_asks_kumo_first_and_an_app_reads_its_current_run():
    text = " ".join((TEMPLATES / "hops.md").read_text(encoding="utf-8").split())
    pieces = text.split("## Pieces", 1)[1].split("## ", 1)[0]
    kumo = pieces.index("**Kumo-Relational (Recommended)**")
    assert kumo < pieces.index("**Train models**")
    assert "an app that shows them included" in pieces
    piece = " ".join(
        (TEMPLATES / "hops-piece-app.md").read_text(encoding="utf-8").split()
    )
    app = piece.split("## App", 1)[1]
    assert "asks how to score first" in app
    assert "`<name>_scores` rows of the current run" in app


TPCH_DASHBOARD = (
    SKILLS
    / "data"
    / "hops-analytics"
    / "references"
    / "tpch_duckdb"
    / "tpch_dashboard.py"
)
DIGIT_BACKING_NAME = "17eb6uxl2o9f"


def test_the_dashboard_program_quotes_a_feature_store_that_starts_with_a_digit():
    program, api = _dashboard_program(), FakeSuperset()
    program.build(api, DIGIT_BACKING_NAME)
    dataset = next(iter(api.datasets.values()))
    assert dataset["sql"] == (
        'SELECT * FROM delta."17eb6uxl2o9f_featurestore"."customers_1"'
    )


def test_the_tpch_dashboard_quotes_the_feature_store_and_takes_the_backing_name(
    monkeypatch,
):
    program, api = _load(TPCH_DASHBOARD, "tpch_dashboard_under_test"), FakeSuperset()
    program.build(api, DIGIT_BACKING_NAME)
    assert api.datasets
    for dataset in api.datasets.values():
        assert dataset["schema"] == "17eb6uxl2o9f_featurestore"
        assert dataset["sql"].startswith(
            'SELECT * FROM delta."17eb6uxl2o9f_featurestore"."tpch_'
        )
    project = SimpleNamespace(
        name="Display_Name",
        backing_name=DIGIT_BACKING_NAME,
        get_superset_api=lambda: api,
        get_url=lambda: "https://hops.example",
    )
    monkeypatch.setattr("hopsworks.login", lambda *a, **k: project)
    assert program.main(["--delete"]) == 0
    assert not api.datasets


def test_no_skill_file_names_the_source_checkout():
    # An image without the source checkout at /opt/hopsworks-api still runs the skills:
    # they name a skill's directory or the installed package instead.
    found = [
        str(path)
        for root in (SKILLS, TEMPLATES)
        for path in root.rglob("*")
        if path.is_file()
        and path.suffix in {".md", ".yaml", ".py", ".txt", ".template"}
        and "/opt/hopsworks-api" in path.read_text(encoding="utf-8")
    ]
    assert found == []


def test_a_snapshot_source_is_written_whole_not_filtered_by_the_window():
    # A collector reading a live API stamps rows after HOPS_END_TIME; a window filter drops them all.
    texts = {
        "playbook": (TEMPLATES / "hops-features-builder.md").read_text(
            encoding="utf-8"
        ),
        "template": (TEMPLATE / "src" / "slug_pkg" / "feature_pipeline.py").read_text(
            encoding="utf-8"
        ),
        "skill": (SKILLS / "ml" / "hops-features" / "SKILL.md").read_text(
            encoding="utf-8"
        ),
    }
    for where, text in texts.items():
        flat = " ".join(text.split())
        assert "a live API" in flat and "snapshot" in flat, where
        assert "after the window ends" in flat or "after `HOPS_END_TIME`" in flat, where

def test_a_new_app_is_written_route_first_with_no_template_and_its_own_icon_colour():
    # Lex's prod turn 794 (2026-12-10): the board template's page asked for api/board before the
    # route existed (two 404s), and its view.js ran against a rewritten server and page (two
    # TypeErrors), all in the Preview; the builder then replaced every template file anyway.
    root = Path(__file__).resolve().parents[2]
    playbook = " ".join(
        (root / "hopsworks/cli/templates/hops-app-builder.md").read_text().split()
    )
    agent = " ".join(
        (root.parent / ".claude/agents/hops-app-builder.md").read_text().split()
    )
    assert playbook == agent
    assert not (APP.parent / "templates").exists()
    assert not (APP.parent / "templates.md").exists()
    assert "templates.md" not in playbook and "view.js" not in playbook
    order = playbook[playbook.index("Write in an order where every saved state runs") :]
    # Prod turn 820 (2026-12-10): with the route first, the builder made its server code, a 24 MB
    # vendor copy and a test PDF before index.html, and the Preview showed the blank frame for 342 s.
    assert (
        order.index("`static/index.html`")
        < order.index("`server.js`")
        < order.index("`static/app.js`")
    )
    assert "The first write is `index.html`" in order
    # The twelve sim apps of 2026-12-12 typed the skeleton's head again in every index.html, 1,100 to
    # 1,400 characters each: the builder writes the page's <main> and keeps the copy's head.
    assert "the `<main>` of `static/index.html`" in order
    assert "sed -i -e '/<main[ >]/,/<\\/main>/d' -e '/<body>/r /dev/stdin' apps/<name>/static/index.html <<'HTML'" in order
    assert "the head is never typed again" in playbook
    assert "a later change of one view is an edit in place, never the whole `<main>` again" in playbook
    assert "Library installs, vendored files, server code and test inputs all come after it." in order
    assert "A page never asks for a route that does not answer yet." in order
    assert "Write the whole app in one shot" in order
    # Prod turn 824 (2026-12-10): one response of 124 s wrote the page's 19.1k characters, and
    # nothing of it reached the Preview until it ended. Long page code lands in parts, a step each.
    assert "two or three appends of about the same size, one model step each" in order
    assert "Under about 300 lines: one append, since a part costs a model step." in order
    assert "calls sent in one step all land when that step ends" in order
    assert "it calls nothing a later append defines" in order
    assert "appended to `static/app.css` in the step that writes `index.html`" in order
    assert "cat >> apps/<name>/static/app.css <<'CSS'" in order
    assert "Look checks that the app does not break, not how it looks" in playbook
    page = (APP / "static" / "index.html").read_text()
    assert '<meta property="og:title"' in page and '<meta property="og:description"' in page
    assert "s|#1eb182|$(grep -o -m1 -- '--accent: #" in playbook
    assert "s|themes/warm-stone.css|themes/$T.css|" in playbook
    assert "shuf -n1 -e warm-stone plex-instrument manrope-soft editorial-serif warm-terminal" in playbook


def test_the_setup_command_names_and_describes_a_new_app(tmp_path):
    # The name and description were two model steps of their own (an edit of server.js's comment,
    # a sed of package.json); the setup command writes both, copies the start (staged in a Hopsable
    # sandbox with its packages, $HOPS_APP_START) and prints the theme it drew. The description goes
    # in on a quoted heredoc, so an apostrophe cannot break the shell's quoting.
    root = Path(__file__).resolve().parents[2]
    text = (root / "hopsworks/cli/templates/hops-app-builder.md").read_text()
    command = text[text.index("```bash\nR=$(hops skills info hops-app references/data.md") + len("```bash\n") :]
    command = command[: command.index("```")].splitlines()
    assert command[0].endswith('[ -n "$R" ] && [ ! -e apps/<name> ] && mkdir -p apps &&')
    # The contents, never the folder: copied into an existing apps/<name>, the folder would nest as app-start/.
    assert command[1].startswith('if [ -d "$HOPS_APP_START" ]; then mkdir apps/<name> && cp -r "$HOPS_APP_START/." apps/<name>/; else')
    assert "npm install" in command[1] and command[1].endswith("fi &&")
    assert command[2] == "cd apps/<name> &&"
    assert command[3] == "python3 \"$R/set_name.py\" '<name>' <<'APP' &&"
    assert command[4:7] == ["<the app's title, as the user would name it>", "<the description in one sentence>", "APP"]
    assert command[7].startswith("cd static && T=")
    # The command ends where it started: a sim run's first append failed on a path relative to the
    # workspace while the shell still stood in the app's static/ (2026-12-12, 2 of 3 runs).
    assert command[-1] == 'echo "theme: $T" && cd ../../..'
    flat = " ".join(text.split())
    assert "node -e" not in flat
    assert "neither takes an edit of its own" in flat
    start = APP.parent / "trino_js"
    assert "\nApp description.\n" in (start / "server.js").read_text()
    assert json.loads((start / "package.json").read_text())["description"] == "App description."

    # The references path comes from a reference read's second line, as `hops skills info` prints it.
    header = "# hops-app  (dashboards)\n# " + str(APP.parent / "data.md") + "\n\n# Reading"
    pipe = command[0][command[0].index("| sed -n") + 2 : command[0].index(") &&")]
    found = subprocess.run(
        ["bash", "-c", 'printf "%s\\n" "$HEADER" | ' + pipe],
        capture_output=True, text=True, env={**os.environ, "HEADER": header},
    )
    assert found.stdout.strip() == str(APP.parent), found.stderr

    # The Python form (the skeleton copied whole; no node -e and its heredoc) runs from the
    # workspace, sets the theme and the icon and prints the theme.
    python_form = "\n".join(
        [f'R="{APP.parent}" && [ ! -e apps/<name> ] && mkdir -p apps &&',
         'cp -r "$R/app_skeleton/." apps/<name>/ &&',
         command[2], command[3], "Churn Lookup", "Which customers leave next, and why.", "APP"] + command[7:]
    )
    python_form = (
        python_form.replace("<name>", "churn-lookup")
        .replace(
            "<the theme the request fits, else $(shuf -n1 -e warm-stone plex-instrument manrope-soft editorial-serif warm-terminal)>",
            "editorial-serif",
        )
        .replace("<the app name's first letter or digit, else A>", "C")
    )
    # The sandbox has GNU sed; BSD sed (macOS) takes the in-place suffix as its own argument.
    if subprocess.run(["sed", "--version"], capture_output=True).returncode != 0:
        python_form = python_form.replace("sed -i ", "sed -i '' ")
    run = subprocess.run(["bash", "-c", python_form], cwd=tmp_path, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == "theme: editorial-serif"
    app = tmp_path / "apps" / "churn-lookup"
    assert "themes/editorial-serif.css" in (app / "static" / "index.html").read_text()
    assert ">C<" in (app / "static" / "icon.svg").read_text()
    # An app folder that exists already is never copied over.
    again = subprocess.run(["bash", "-c", python_form], cwd=tmp_path, capture_output=True, text=True)
    assert again.returncode != 0
    page = (app / "static" / "index.html").read_text()
    assert "<title>Churn Lookup</title>" in page and "<hgroup><h1>Churn Lookup</h1>" in page
    assert '<p class="muted">Which customers leave next, and why.</p></hgroup>' in page
    assert (app / "app.py").read_text().startswith('# ruff: noqa: INP001\n"""Which customers leave next, and why.\n')


def test_the_start_page_names_the_app_and_keeps_the_mark_quiet(tmp_path):
    # Prod 2026-12-10, Stockholm Flights at Step 3: the setup command named the app in package.json
    # and server.js only, so the Preview showed the start's "App" under a bordered "Made in Hopsable"
    # chip, the loudest thing on the page. The page's title, description and head now carry the
    # app's own words, and the mark is quiet text that the start's page does not show at all.
    root = Path(__file__).resolve().parents[2]
    text = (root / "hopsworks/cli/templates/hops-app-builder.md").read_text()
    command = text[text.index("```bash\nR=$(hops skills info hops-app references/data.md") + len("```bash\n") :]
    command = command[: command.index("```")]
    command = f'R="{APP.parent}" && [ -n "$R" ]' + command[command.index(" && [ ! -e apps/<name> ]") :]
    start = tmp_path / "start"
    shutil.copytree(TRINO_JS, start)
    shutil.copytree(APP / "static", start / "static")
    command = (
        command.replace("<name>", "stockholm-flights")
        .replace("<the app's title, as the user would name it>", "Stockholm <Flights> & Co's")
        .replace("<the description in one sentence>", 'Live "map" of the flights over Stockholm.')
        .replace(
            "<the theme the request fits, else $(shuf -n1 -e warm-stone plex-instrument manrope-soft editorial-serif warm-terminal)>",
            "warm-stone",
        )
        .replace("<the app name's first letter or digit, else A>", "S")
    )
    if subprocess.run(["sed", "--version"], capture_output=True).returncode != 0:
        command = command.replace("sed -i ", "sed -i '' ")
    work = tmp_path / "work"
    work.mkdir()
    run = subprocess.run(
        ["bash", "-c", command], cwd=work, capture_output=True, text=True,
        env={**os.environ, "HOPS_APP_START": str(start)},
    )
    assert run.returncode == 0, run.stderr
    app = work / "apps" / "stockholm-flights"
    title = "Stockholm &lt;Flights&gt; &amp; Co&#x27;s"
    about = "Live &quot;map&quot; of the flights over Stockholm."
    page = (app / "static" / "index.html").read_text()
    assert f"<title>{title}</title>" in page
    assert f'<meta name="description" content="{about}">' in page
    assert f'<meta property="og:title" content="{title}">' in page
    assert f'<meta property="og:description" content="{about}">' in page
    assert f'<hgroup><h1>{title}</h1><p class="muted">{about}</p></hgroup>' in page
    assert ">App<" not in page and '"App"' not in page
    package = json.loads((app / "package.json").read_text())
    assert package["name"] == "stockholm-flights"
    assert package["description"] == 'Live "map" of the flights over Stockholm.'
    assert '\nLive "map" of the flights over Stockholm.\n' in (app / "server.js").read_text()

    # The mark: muted text, no border and no accent swatch, on main's edges, and hidden while main
    # holds only the start's title, description and mode button.
    css = (APP / "static" / "app.css").read_text()
    made = re.search(r"\n\.made \{([^}]*)\}", css).group(1)
    assert "border" not in made and "accent" not in made and "background" not in made
    assert "color: var(--muted)" in made
    assert ".made::before" not in css
    foot = re.search(r"\n\.foot \{([^}]*)\}", css).group(1)
    assert "max-width: 72rem; margin: 0 auto" in foot
    assert "\nmain:not(:has(> :not(h1, hgroup, .mode))) + .foot { display: none; }" in css
    assert "\nhgroup > p { margin: var(--s1) 0 0; }" in css
    body = page[page.index("<body>") : page.index("</body>")]
    main = body[body.index("<main>") + 6 : body.index("</main>")]
    assert re.findall(r"<(\w+)", main) == ["hgroup", "h1", "p", "button"] and 'class="mode"' in main
    assert re.search(r"</main>\s*<footer class=\"foot\">", body)


def test_a_description_never_ends_the_comment_or_docstring_it_is_written_into(tmp_path):
    # server.js holds the description in a /* */ comment and app.py in a """ docstring: a */, a """
    # or a backslash (C:\\Users reads as a \\U escape) written as is would stop the app at start.
    about = 'Reads */ and """quoted""" paths like C:\\Users\\data.'
    script = APP.parent / "set_name.py"
    for kind, files, check in (
        ("js", {"server.js": TRINO_JS / "server.js"}, ["node", "--check", "server.js"]),
        ("py", {"app.py": APP / "app.py"}, [sys.executable, "-m", "py_compile", "app.py"]),
    ):
        work = tmp_path / kind
        work.mkdir()
        for name, source in files.items():
            shutil.copy(source, work / name)
        done = subprocess.run(
            [sys.executable, str(script), "paths"], input=f"Paths\n{about}\n", cwd=work, capture_output=True, text=True
        )
        assert done.returncode == 0, done.stderr
        compiled = subprocess.run(check, cwd=work, capture_output=True, text=True)
        assert compiled.returncode == 0, compiled.stderr
    namespace: dict = {}
    exec(compile((tmp_path / "py" / "app.py").read_text().split("from __future__")[0], "app.py", "exec"), namespace)
    assert namespace["__doc__"].splitlines()[0] == about

def test_the_builder_reads_before_its_first_write_in_one_step_under_the_clip():
    # The read block was 66.5k characters with the hops-app skill, over the harness's 32,000-character
    # cut of one tool result (pnpm sim 2026-12-10, run-before.md step 4 read look.md again); the copy's
    # files were read back after the copy (prod turn 824: a 160-line cat).
    root = Path(__file__).resolve().parents[2]
    text = (root / "hopsworks/cli/templates/hops-app-builder.md").read_text()
    block = text[text.index("Before the first write, read the parts of **hops-app**") :]
    block = block[block.index("```bash\n") + 8 :]
    block = block[: block.index("```")].splitlines()
    assert [line.split("#")[0].strip() for line in block] == [
        "hops skills info hops-app references/hops-app-built.md",
        "hops skills info hops-app references/data.md",
        "hops skills info hops-app references/look.md",
        "hops skills info hops-design",
        "hops skills info hops-app references/app_skeleton/static/index.html",
        "hops fg preview <the source feature group>",
    ]
    for ref in ("hops-app-built.md", "data.md", "look.md", "app_skeleton/static/index.html"):
        assert len((APP.parent / ref).read_text()) < 32_000
    assert len((APP.parent.parent.parent / "hops-design" / "SKILL.md").read_text()) < 32_000
    flat = " ".join(text.split())
    assert "one command a call" in flat
    assert "is read before a deploy or a fix, not before the first write" in flat
    assert "The copy's files are not read before the first write." in flat
    # The helpers the playbook names are the skeleton's own exports.
    page = (APP / "static" / "app.js").read_text()
    for helper in (
        "el(tag, className, text)",
        "format(value, spec",
        "figure(element, value, spec",
        "rowsTable(tbody, rows, columns, {",
        "store(key, fallback)",
    ):
        assert "export function " + helper in page
    # Twelve sim apps each hand-wrote a table loop with its empty state, a date with its time and a
    # localStorage wrapper: the playbook names the skeleton's own, and forbids a second declaration
    # (a `const store` under the export is a SyntaxError that leaves the page blank).
    for named in ("`rowsTable(tbody, rows, columns, { empty })`", "`store(key, fallback)`", "`store.set(key, value)`", "`datetime`"):
        assert named in flat
    assert "never declare one of these names" in flat
    # A number is grouped, so a year would read 2,026; an app built before has no such helper.
    assert "a year or an id goes in as text, `(r) => String(r.year)`" in flat
    assert "In an app built earlier, look in its `app.js` for a name before calling it." in flat
    assert "store.set = (key, value) =>" in page
    assert 'kind === "datetime" && { timeStyle: "short" }' in page
    # A stored value is under the page's path: apps behind one Hopsworks proxy share an origin.
    assert page.count("`${location.pathname}:${key}`") == 2
    look = (APP.parent / "look.md").read_text()
    assert "`rowsTable(tbody, rows, columns, { empty })` from `app.js`" in look
    assert "export { getJSON, load, postJSON };" in page
    assert "renderMarkdown(element, text)" in flat and "export function renderMarkdown(element, text)" in page
    assert page.splitlines()[0] == 'import { getJSON, load, postJSON } from "./hops.js";'
    # A sim builder read "imports from ./app.js" as an import to write, guessed ./hops.js and the page
    # threw "format is not a function": the code goes in app.js, where the helpers already are.
    assert "The page's code is appended at the end of `static/app.js`" in flat
    assert "with no import of its own" in flat
    assert "imports from `./app.js`" not in flat
    # A sim builder spent a step on `wc -l` to find app.js's end, and guessed the routes anchor.
    assert "in one command (`cat >> apps/<name>/static/app.js <<'JS'`)" in flat
    assert "the line `const routes = {};` is replaced by the filled object" in flat
    assert (APP.parent / "trino_js" / "server.js").read_text().count("\nconst routes = {};\n") == 1


def test_the_first_result_delegation_shows_the_build_steps():
    # The main agent wrote a stepless plan.md and delegated the Draft (prod turn 820, 2026-12-10):
    # the steps panel showed nothing for the whole build.
    root = Path(__file__).resolve().parents[2]
    playbook = " ".join((root / "hopsworks/cli/templates/hops-piece-first-result.md").read_text().split())
    command = " ".join((root.parent / ".claude/commands/hops-piece-first-result.md").read_text().split())
    assert playbook == command
    assert "The message that delegates the Draft to the builder also calls `set_plan` with the build's steps" in playbook


def test_a_plain_stage_paints_no_fill_behind_its_sheet():
    """hops-design: no card on a tinted panel; only a photo gives the stage a ground."""
    css = (APP / "static" / "app.css").read_text(encoding="utf-8")
    plain = _css_rule(css, ".stage")
    assert "background" not in plain and "padding" not in plain
    assert "background-image" in _css_rule(css, ".stage.photo")


def test_a_result_offers_the_notebook_first_and_the_pipeline_last():
    # Lex 2026-12-11 (F5 of the live route level 2 sim): after a result nothing more is made in
    # Hopsworks until the user picks it, so the first option is never the scheduled pipeline.
    rules = " ".join((TEMPLATES / "hops.md").read_text(encoding="utf-8").split())
    assert "After a result, **Explore it in a notebook** comes first and the pipeline last" in rules
    first = " ".join((TEMPLATES / "hops-piece-first-result.md").read_text(encoding="utf-8").split())
    assert "with the next-step offer in its result order (`/hops` Rules)" in first


def test_first_result_reads_no_system_word_as_a_result_and_leaves_dashboards_to_their_piece():
    # "a dynamic map of flights" went unasked (F4), and "a dashboard over my data tables" read
    # plan.md before the dashboard kind question (words suite 12A).
    text = " ".join((TEMPLATES / "hops-piece-first-result.md").read_text(encoding="utf-8").split())
    assert "A request with no system word is a result, whatever else it says" in text
    assert "Not for a dashboard: `/hops-piece-dashboard` asks its kind first." in text
    assert "a screen, a dashboard" not in text


def test_the_app_builder_shows_a_chart_loaded_through_load():
    text = (TEMPLATES / "hops-app-builder.md").read_text(encoding="utf-8")
    assert "box.replaceChildren(canvas);" in text
    assert "hopsChart.draw(canvas," in text


def test_a_dashboard_over_external_groups_is_an_app_with_no_kind_question():
    # Words suite 23C: "a dashboard of my website traffic" over an external group asked app or
    # Superset, and Superset cannot chart a group with no SQL table.
    text = " ".join((TEMPLATES / "hops-piece-dashboard.md").read_text(encoding="utf-8").split())
    assert "or every group it reads is external (no SQL table, so Superset cannot chart it: an app, said in one line)" in text


def test_look_md_says_a_map_keeps_its_library_styles():
    text = " ".join((APP.parent / "look.md").read_text(encoding="utf-8").split())
    assert "never reports what the library draws inside it" in text
