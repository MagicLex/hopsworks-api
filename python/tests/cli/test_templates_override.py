#
#   Copyright 2026 Hopsworks AB
#
#   Licensed under the Apache License, Version 2.0 (the "License");
#   you may not use this file except in compliance with the License.
#   You may obtain a copy of the License at
#
#       http://www.apache.org/licenses/LICENSE-2.0
#
#   Unless required by applicable law or agreed to in writing, software
#   distributed under the License is distributed on an "AS IS" BASIS,
#   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#   See the License for the specific language governing permissions and
#   limitations under the License.
#
"""Templates come from $HOPS_TEMPLATES when it holds the file, else from the package."""

from importlib import resources

from hopsworks.cli import scaffold
from hopsworks.cli.commands import factory


def _packaged(name: str) -> str:
    return (resources.files("hopsworks.cli.templates") / name).read_text(encoding="utf-8")


def test_unset_reads_the_package(monkeypatch):
    monkeypatch.delenv("HOPS_TEMPLATES", raising=False)
    assert scaffold.load_template("hops.md") == _packaged("hops.md")


def test_override_reads_its_copy(monkeypatch, tmp_path):
    (tmp_path / "hops.md").write_text("override text\n", encoding="utf-8")
    monkeypatch.setenv("HOPS_TEMPLATES", str(tmp_path))
    assert scaffold.load_template("hops.md") == "override text\n"


def test_override_missing_file_reads_the_package(monkeypatch, tmp_path):
    monkeypatch.setenv("HOPS_TEMPLATES", str(tmp_path))
    assert scaffold.load_template("hops-ml.md") == _packaged("hops-ml.md")


def test_factory_command_uses_the_override(monkeypatch, tmp_path):
    templates = tmp_path / "templates"
    templates.mkdir()
    (templates / "hops-factory.md").write_text("Build {name} as {slug}.\n{instructions}\n", encoding="utf-8")
    monkeypatch.setenv("HOPS_TEMPLATES", str(templates))
    target = tmp_path / "sys"
    target.mkdir()
    definition = {"name": "churn", "version": 1}
    spec = {"title": "Churn", "phases": [{"key": "code", "label": "Code"}], "build": {"instructions": "go"}}
    factory._write_build_files(target, definition, spec, "churn")
    text = (target / ".claude" / "commands" / "hops-factory-churn.md").read_text(encoding="utf-8")
    assert text == "Build churn as churn.\ngo\n"


def test_factory_command_without_override_uses_the_package(monkeypatch, tmp_path):
    monkeypatch.delenv("HOPS_TEMPLATES", raising=False)
    target = tmp_path / "sys"
    target.mkdir()
    definition = {"name": "churn", "version": 1}
    spec = {"title": "Churn", "phases": [{"key": "code", "label": "Code"}], "build": {}}
    factory._write_build_files(target, definition, spec, "churn")
    text = (target / ".claude" / "commands" / "hops-factory-churn.md").read_text(encoding="utf-8")
    assert "churn" in text
    assert "{name}" not in text
