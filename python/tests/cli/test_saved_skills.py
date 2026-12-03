"""Tests for the checks a skill folder passes before `hops skills add` saves it."""

from __future__ import annotations

import click
import pytest
from hopsworks.cli import saved_skills


def _skill(
    folder, name="kleer-api", description="How to read the Kleer API.", body="Body.\n"
):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n\n{body}",
        encoding="utf-8",
    )
    return folder


def test_a_valid_folder_gives_its_name_and_description(tmp_path):
    folder = _skill(tmp_path / "anything")
    (folder / "references").mkdir()
    (folder / "references" / "endpoints.md").write_text("GET /v1/x\n", encoding="utf-8")

    assert saved_skills.check(folder, set()) == {
        "name": "kleer-api",
        "description": "How to read the Kleer API.",
    }


@pytest.mark.parametrize(
    "name", ["Kleer", "kleer_api", "-kleer", "kleer-", "", "k" * 65]
)
def test_a_name_outside_the_agent_skills_rule_is_refused(tmp_path, name):
    with pytest.raises(
        click.ClickException, match="lowercase letters, digits and hyphens"
    ):
        saved_skills.check(_skill(tmp_path / "s", name=name), set())


def test_a_shipped_name_is_refused(tmp_path):
    with pytest.raises(click.ClickException, match="a skill Hopsworks ships"):
        saved_skills.check(_skill(tmp_path / "s", name="hops-app"), {"hops-app"})


def test_a_missing_or_long_description_is_refused(tmp_path):
    with pytest.raises(click.ClickException, match="needs a frontmatter description"):
        saved_skills.check(_skill(tmp_path / "a", description=""), set())
    with pytest.raises(click.ClickException, match="1025 characters; at most 1024"):
        saved_skills.check(_skill(tmp_path / "b", description="x" * 1025), set())


def test_a_long_body_is_refused(tmp_path):
    with pytest.raises(click.ClickException, match="at most 500"):
        saved_skills.check(_skill(tmp_path / "s", body="line\n" * 500), set())


def test_a_folder_without_skill_md_is_refused(tmp_path):
    (tmp_path / "s").mkdir()
    with pytest.raises(click.ClickException, match="No SKILL.md"):
        saved_skills.check(tmp_path / "s", set())


def test_too_many_large_or_binary_files_are_refused(tmp_path):
    many = _skill(tmp_path / "many")
    for i in range(saved_skills.MAX_FILES):
        (many / f"f{i}.md").write_text("x", encoding="utf-8")
    with pytest.raises(click.ClickException, match="at most 20"):
        saved_skills.check(many, set())

    large = _skill(tmp_path / "large")
    (large / "big.md").write_text(
        "x" * (saved_skills.MAX_FILE_BYTES + 1), encoding="utf-8"
    )
    with pytest.raises(click.ClickException, match="over 256 KiB"):
        saved_skills.check(large, set())

    binary = _skill(tmp_path / "binary")
    (binary / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\xff\xfe")
    with pytest.raises(click.ClickException, match="not UTF-8 text"):
        saved_skills.check(binary, set())


def test_a_file_path_cannot_leave_the_skill(tmp_path):
    for file in ("../other/SKILL.md", "/etc/passwd"):
        with pytest.raises(click.ClickException, match="outside the skill's folder"):
            saved_skills.read_file(None, "/base", "kleer-api", file)


@pytest.mark.parametrize(
    "header, description",
    [
        ('description: "Quoted: yes."', "Quoted: yes."),
        ("description: 'Single.'", "Single."),
        ("description: >\n  Folded over\n  two lines.", "Folded over two lines."),
        ("description: |\n  Literal.", "Literal."),
    ],
)
def test_a_quoted_or_block_description_is_read_as_its_text(
    tmp_path, header, description
):
    folder = tmp_path / "s"
    folder.mkdir()
    (folder / "SKILL.md").write_text(
        f"---\nname: 'kleer-api'\n{header}\n---\n\nBody.\n", encoding="utf-8"
    )
    assert saved_skills.check(folder, set()) == {
        "name": "kleer-api",
        "description": description,
    }
