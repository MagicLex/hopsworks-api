"""The serving-only login of `hops deployment` and `hops agent` (HABLE-354)."""

from __future__ import annotations

from unittest import mock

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
