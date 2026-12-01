"""CLI tests for ``hops llm``."""

from __future__ import annotations

import json
from unittest import mock

import pytest
from click.testing import CliRunner
from hopsworks.cli import session
from hopsworks.cli.main import cli


@pytest.fixture
def rest(mock_project, monkeypatch):
    from hopsworks_common import client

    rest = mock.MagicMock(_project_id=119)
    monkeypatch.setattr(client, "_get_instance", lambda: rest)
    return rest


def test_llm_logs_in_through_the_session(rest):
    """`hops llm` logs in as every other command does, so it runs in a Hopsworks pod too."""
    rest._send_request.return_value = [
        {"id": "anthropic", "label": "Anthropic", "hasKey": True, "models": ["m"]}
    ]

    result = CliRunner().invoke(cli, ["--json", "llm", "list"])

    assert result.exit_code == 0, result.output
    session.get_project.assert_called_once()
    assert json.loads(result.output)[0]["hasKey"] is True
