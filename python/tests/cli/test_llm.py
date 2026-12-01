"""CLI tests for ``hops llm gateway``: status, the access switch and the errors of the two routes."""

from __future__ import annotations

import json
from unittest import mock

import pytest
from click.testing import CliRunner
from hopsworks.cli import session
from hopsworks.cli.main import cli
from hopsworks_common.client.exceptions import RestAPIError


_URLS = {
    "openai": "https://gw.example/v1/demo/v1",
    "anthropic": "https://gw.example/v1/demo/v1/anthropic",
}


def _gateway(blocked=False, reason=None, owner=True, **extra):
    return {
        "enabled": True,
        "available": True,
        "externalAccess": {"blocked": blocked, "reason": reason},
        "ownerEnabled": owner,
        "baseUrls": _URLS,
        **extra,
    }


def _error(status):
    response = mock.MagicMock(status_code=status)
    response.json.return_value = {"errorCode": 160000, "usrMsg": "refused"}
    return RestAPIError("url", response)


@pytest.fixture
def rest(mock_project, monkeypatch):
    from hopsworks_common import client

    rest = mock.MagicMock(_project_id=119)
    monkeypatch.setattr(client, "_get_instance", lambda: rest)
    return rest


_MODELS = [
    {"name": "hopsable-anthropic/claude-sonnet-5-5", "provider": "hopsable-anthropic"},
    {"name": "hopsable-openai/gpt-5", "provider": "hopsable-openai"},
]


def _unreadable_block(**extra):
    """The GET as ee answers when it cannot read the block: no ownerEnabled, no externalAccess."""
    return {"enabled": True, "available": True, "baseUrls": _URLS, **extra}


def test_status_reads_the_project_gateway(rest):
    rest._send_request.return_value = _gateway(
        defaultModel={"source": "hopsable", "id": "claude-sonnet-5-5"},
        defaultRoutable=True,
        externalModels=_MODELS,
    )

    result = CliRunner().invoke(cli, ["llm", "gateway", "status"])

    assert result.exit_code == 0, result.output
    assert rest._send_request.call_args.args[:2] == (
        "GET",
        ["project", 119, "serving", "llmGateway"],
    )
    rows = {
        line.split("  ")[0]: line.split()[-1] for line in result.output.splitlines()
    }
    assert rows["Access"] == "on"
    assert rows["Owner switch"] == "on"
    assert rows["OpenAI base URL"] == _URLS["openai"]
    assert rows["Anthropic base URL"] == _URLS["anthropic"]
    assert "Default model       claude-sonnet-5-5 (hopsable)" in result.output
    assert rows["Default routes"] == "yes"
    assert "Blocked" not in rows
    assert (
        "External models     hopsable-anthropic/claude-sonnet-5-5, hopsable-openai/gpt-5"
        in result.output
    )


def test_status_json_lists_the_external_model_names(rest):
    rest._send_request.return_value = _gateway(externalModels=_MODELS)

    result = CliRunner().invoke(cli, ["--json", "llm", "gateway", "status"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["externalModels"] == [
        "hopsable-anthropic/claude-sonnet-5-5",
        "hopsable-openai/gpt-5",
    ]


@pytest.mark.parametrize(
    ("reason", "owner", "words"),
    [
        ("credit", True, "credit is used up"),
        ("cap", True, "usage cap"),
        ("metering", True, "metering is behind"),
        ("admin", True, "administrator"),
        ("budget", True, "budget"),
        ("off", False, "turned access off"),
    ],
)
def test_status_json_names_the_block_and_its_message(rest, reason, owner, words):
    rest._send_request.return_value = _gateway(True, reason, owner)

    result = CliRunner().invoke(cli, ["llm", "gateway", "status", "--json"])

    assert result.exit_code == 0, result.output
    state = json.loads(result.output)
    assert state["access"] == "off"
    assert state["ownerEnabled"] is owner
    assert state["reason"] == reason
    assert words in state["message"]
    assert state["baseUrls"] == _URLS
    assert state["defaultModel"] is None
    assert state["defaultRoutable"] is False


def test_status_when_hopsworks_cannot_read_the_block_says_unavailable(rest):
    rest._send_request.return_value = _unreadable_block(externalModels=_MODELS)

    result = CliRunner().invoke(cli, ["--json", "llm", "gateway", "status"])

    assert result.exit_code == 0, result.output
    state = json.loads(result.output)
    assert (state["access"], state["ownerEnabled"], state["reason"]) == (
        "unavailable",
        None,
        None,
    )
    assert state["baseUrls"] == _URLS
    assert len(state["externalModels"]) == 2

    text = CliRunner().invoke(cli, ["llm", "gateway", "status"])
    assert text.exit_code == 0, text.output
    assert "unavailable (Hopsworks could not read it)" in text.output
    assert "does not support" not in text.output


def test_status_project_flag_logs_in_to_that_project(rest):
    rest._send_request.return_value = _gateway()

    result = CliRunner().invoke(cli, ["llm", "gateway", "status", "--project", "other"])

    assert result.exit_code == 0, result.output
    ctx = session.get_project.call_args.args[0]
    assert ctx.obj["config"].project == "other"


@pytest.mark.parametrize(
    "answer",
    [
        _error(404),
        {"enabled": True, "available": True},
        {"enabled": True, "available": True, "externalModels": _MODELS},
    ],
)
def test_status_on_a_cluster_without_the_route(rest, answer):
    if isinstance(answer, Exception):
        rest._send_request.side_effect = answer
    else:
        rest._send_request.return_value = answer

    result = CliRunner().invoke(cli, ["llm", "gateway", "status"])

    assert result.exit_code == 1
    assert "does not support LLM gateway access control" in result.output


@pytest.mark.parametrize(("state", "enabled"), [("on", True), ("off", False)])
def test_access_puts_the_switch_and_reads_it_back(rest, state, enabled):
    rest._send_request.side_effect = [
        None,
        _gateway(not enabled, None if enabled else "off", enabled),
    ]

    result = CliRunner().invoke(cli, ["llm", "gateway", "access", state])

    assert result.exit_code == 0, result.output
    put, get = rest._send_request.call_args_list
    assert put.args[:2] == (
        "PUT",
        ["project", 119, "serving", "llmGateway", "externalAccess"],
    )
    assert json.loads(put.kwargs["data"]) == {"enabled": enabled}
    assert get.args[0] == "GET"
    assert f"Owner switch {state}" in result.output
    rows = {
        line.split("  ")[0]: line.split()[-1] for line in result.output.splitlines()
    }
    assert rows["Access"] == state


def test_access_on_keeps_an_admin_block_visible(rest):
    rest._send_request.side_effect = [None, _gateway(True, "credit", True)]

    result = CliRunner().invoke(cli, ["--json", "llm", "gateway", "access", "on"])

    assert result.exit_code == 0, result.output
    state = json.loads(result.output)
    assert (state["access"], state["ownerEnabled"], state["reason"]) == (
        "off",
        True,
        "credit",
    )


def test_access_fails_when_the_read_back_is_unavailable(rest):
    rest._send_request.side_effect = [None, _unreadable_block()]

    result = CliRunner().invoke(cli, ["llm", "gateway", "access", "off"])

    assert result.exit_code == 1
    assert "Hopsworks took the change" in result.output
    assert "unavailable (Hopsworks could not read it)" in result.output


def test_access_fails_when_the_read_back_disagrees(rest):
    rest._send_request.side_effect = [None, _gateway(True, "off", False)]

    result = CliRunner().invoke(cli, ["llm", "gateway", "access", "on"])

    assert result.exit_code == 1
    assert "still reads the owner switch as off" in result.output


@pytest.mark.parametrize(
    ("status", "words"),
    [
        (
            403,
            "Only the project's Data owner, with an API key that has the SERVING scope, can change access.",
        ),
        (404, "does not support LLM gateway access control"),
    ],
)
def test_access_errors(rest, status, words):
    rest._send_request.side_effect = _error(status)

    result = CliRunner().invoke(cli, ["llm", "gateway", "access", "off"])

    assert result.exit_code == 1
    assert words in result.output
    assert rest._send_request.call_count == 1


def test_access_takes_only_on_or_off(rest):
    result = CliRunner().invoke(cli, ["llm", "gateway", "access", "maybe"])

    assert result.exit_code == 2
    rest._send_request.assert_not_called()


def test_llm_logs_in_through_the_session(rest):
    """`hops llm` logs in as every other command does, so it runs in a Hopsworks pod too."""
    rest._send_request.return_value = [
        {"id": "anthropic", "label": "Anthropic", "hasKey": True, "models": ["m"]}
    ]

    result = CliRunner().invoke(cli, ["--json", "llm", "list"])

    assert result.exit_code == 0, result.output
    session.get_project.assert_called_once()
    assert json.loads(result.output)[0]["hasKey"] is True


def test_status_says_when_the_default_model_does_not_route(rest):
    rest._send_request.return_value = _gateway(
        defaultModel={"source": "own", "id": "m1"}, defaultRoutable=False
    )

    result = CliRunner().invoke(cli, ["--json", "llm", "gateway", "status"])

    assert result.exit_code == 0, result.output
    state = json.loads(result.output)
    assert state["defaultModel"] == {"source": "own", "id": "m1"}
    assert state["defaultRoutable"] is False
    text = CliRunner().invoke(cli, ["llm", "gateway", "status"]).output
    assert "m1 (own)" in text
    assert "Default routes      no" in text
