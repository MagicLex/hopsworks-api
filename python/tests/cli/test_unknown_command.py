"""An unknown top-level command names the commands there are."""

from __future__ import annotations

from click.testing import CliRunner
from hopsworks.cli.main import cli


def test_unknown_command_lists_the_commands():
    # A model guessed `hops fs list` for the feature groups (Hopsable, turn 46).
    result = CliRunner().invoke(cli, ["fs", "list"])
    assert result.exit_code == 2
    line = next(l for l in result.output.splitlines() if "No such command" in l)
    assert "No such command 'fs'." in line
    commands = line.split("Commands: ", 1)[1].rstrip(".").split(", ")
    assert {"fg", "fv", "job", "files"} <= set(commands)
    assert commands == sorted(commands)


def test_a_known_command_is_unchanged():
    result = CliRunner().invoke(cli, ["fg", "--help"])
    assert result.exit_code == 0
    assert "Commands:" in result.output
