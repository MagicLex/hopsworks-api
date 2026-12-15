"""The serving-only login of `hops deployment` and `hops agent` (HABLE-354)."""

from __future__ import annotations

from unittest import mock

import click
import pytest
from hopsworks.cli import auth


def _login(info):
    backend = mock.MagicMock(_project_backing_name=None)
    backend._get_project_info.return_value = info
    with (
        mock.patch("hopsworks.connection"),
        mock.patch("hopsworks_common.client._get_instance", return_value=backend),
    ):
        serving = auth.login_serving("https://h.example", "key", "Fraud Demo")
    return backend, serving


def test_the_serving_login_sets_the_backing_name_of_the_project():
    backend, serving = _login(
        {"projectId": 7, "namespace": "ns", "backingName": "1rmmmbjza9ih"}
    )
    assert backend._project_name == "Fraud Demo"
    assert backend._project_backing_name == "1rmmmbjza9ih"
    assert serving._project_backing_name == "1rmmmbjza9ih"


def test_the_serving_login_falls_back_to_the_name_on_a_backend_without_backing_names():
    backend, serving = _login({"projectId": 7})
    assert backend._project_backing_name == "Fraud Demo"
    assert serving._project_backing_name == "Fraud Demo"


def _login_by_id(answer):
    backend = mock.MagicMock(_project_backing_name=None)
    backend._send_request.side_effect = answer
    with (
        mock.patch("hopsworks.connection"),
        mock.patch("hopsworks_common.client._get_instance", return_value=backend),
    ):
        serving = auth.login_serving("https://h.example", "key", None, project_id=7)
    return backend, serving


def test_the_serving_login_reads_the_project_by_id_when_only_the_id_is_known():
    backend, serving = _login_by_id(
        lambda method, path: {"projectName": "Fraud Demo", "projectId": 7, "namespace": "ns", "backingName": "1rmmmbjza9ih"}
    )
    backend._send_request.assert_called_once_with("GET", ["project", 7])
    backend._get_project_info.assert_not_called()
    assert backend._project_name == "Fraud Demo"
    assert backend._project_id == "7"
    assert serving._project_backing_name == "1rmmmbjza9ih"


def test_the_serving_login_by_id_names_the_fix_when_the_key_cannot_read_the_project():
    def refuse(method, path):
        raise RuntimeError("403: the key has no PROJECT scope")

    with (
        mock.patch.object(auth, "is_scope_refusal", return_value=True),
        pytest.raises(click.ClickException, match="no PROJECT scope"),
    ):
        _login_by_id(refuse)


def test_the_serving_login_by_id_says_when_the_answer_has_no_name():
    with pytest.raises(click.ClickException, match="without its name"):
        _login_by_id(lambda method, path: {"projectId": 7})


def test_deployment_and_agent_commands_take_the_project_from_its_id_alone():
    from hopsworks.cli import config, session

    cfg = config.HopsConfig(host="https://h.example", api_key="key", project=None, project_id=7)
    ctx = click.Context(click.Command("deployment"), obj={"config": cfg})
    with mock.patch.object(auth, "login_serving", return_value="serving") as login:
        assert session.get_model_serving(ctx) == "serving"
    assert login.call_args.kwargs["project"] is None
    assert login.call_args.kwargs["project_id"] == 7


def test_deployment_and_agent_commands_refuse_with_neither_name_nor_id():
    from hopsworks.cli import config, session

    cfg = config.HopsConfig(host="https://h.example", api_key="key", project=None, project_id=None)
    ctx = click.Context(click.Command("deployment"), obj={"config": cfg})
    with pytest.raises(click.ClickException, match="HOPSWORKS_PROJECT_ID"):
        session.get_model_serving(ctx)
