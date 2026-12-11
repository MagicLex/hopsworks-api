"""The root group reduces a REST failure to one line the user can act on.

A command that lets the SDK's ``RestAPIError`` escape used to end in a
traceback whose only useful part was the scope name buried in the body; a
command that wrapped it in a ``ClickException`` printed the same raw text.
These tests pin the rewrite for both paths and check that unrelated
exceptions still propagate.
"""

from __future__ import annotations

import json
from unittest import mock

import click
import pytest
import requests
from click.testing import CliRunner
from hopsworks.cli import config
from hopsworks.cli.main import _explain_rest_error, cli
from hopsworks_common.client.exceptions import RestAPIError


NO_SCOPE = {
    "errorCode": 320004,
    "usrMsg": (
        "No valid scope found for this invocation. "
        "Valid scope for this invocation is: [PYTHON_LIBRARIES]"
    ),
    "errorMsg": "No valid scope found for this invocation",
}


def _rest_error(
    status: int, body: dict | str, reason: str = "Forbidden"
) -> RestAPIError:
    response = requests.Response()
    response.status_code = status
    response.reason = reason
    response._content = (json.dumps(body) if isinstance(body, dict) else body).encode()
    return RestAPIError(
        "https://c.app.hopsworks.ai/hopsworks-api/api/project/119/python/environments",
        response,
    )


def _run_command_raising(
    tmp_home,
    exc: BaseException,
    wrap: str | None = None,
    args: tuple[str, ...] = (),
    stdin: str | None = None,
):
    """Invoke a throwaway ``hops boom`` whose body raises ``exc``.

    With ``wrap`` set the command catches the error and re-raises it inside a
    ``ClickException`` with that prefix, the way most commands do. ``args`` go
    before ``boom``, as root options.
    """

    @click.command("boom")
    def boom() -> None:
        if wrap is None:
            raise exc
        try:
            raise exc
        except Exception as caught:
            raise click.ClickException(f"{wrap}{caught}") from caught

    cli.commands["boom"] = boom
    try:
        return CliRunner().invoke(cli, [*args, "boom"], input=stdin)
    finally:
        del cli.commands["boom"]


def test_missing_scope_on_a_real_command_names_scope_and_fix(mock_project):
    api = mock_project.get_environment_api.return_value
    api.get_environments.side_effect = _rest_error(403, NO_SCOPE)

    result = CliRunner().invoke(cli, ["env", "list"])

    assert result.exit_code == 1
    assert "the PYTHON_LIBRARIES scope, and yours does not have it" in result.output
    assert "hops setup --force" in result.output
    assert "Metadata operation error" not in result.output
    assert "Traceback" not in result.output


def test_wrapped_rest_error_keeps_the_prefix_and_drops_the_raw_text(tmp_home):
    result = _run_command_raising(
        tmp_home, _rest_error(403, NO_SCOPE), wrap="Could not list models: "
    )

    assert result.exit_code == 1
    assert result.output.startswith(
        "Error: Could not list models: This command needs an API key with the "
        "PYTHON_LIBRARIES scope"
    )
    assert "Metadata operation error" not in result.output


def test_several_accepted_scopes_are_listed():
    body = dict(
        NO_SCOPE, usrMsg="Valid scope for this invocation is: [FEATURESTORE, KAFKA]"
    )

    text = _explain_rest_error(_rest_error(403, body))

    assert "one of the scopes FEATURESTORE, KAFKA, and yours has none of them" in text


def test_other_rest_errors_keep_status_code_and_server_message(tmp_home):
    body = {"errorCode": 270227, "usrMsg": "Feature group commit not found."}

    result = _run_command_raising(tmp_home, _rest_error(404, body, reason="Not Found"))

    assert result.exit_code == 1
    assert (
        "Error: Hopsworks refused the request (HTTP 404, error 270227): "
        "Feature group commit not found." in result.output
    )
    assert "Traceback" not in result.output


def _unauthorized() -> RestAPIError:
    body = {"errorCode": 200003, "usrMsg": "Invalid API key."}
    return _rest_error(401, body, reason="Unauthorized")


@pytest.mark.parametrize(
    ("code", "limit"),
    [
        (150002, "You reached the limit on the number of projects you can own."),
        (190004, "This project reached its Kafka topic limit."),
        (270369, "This project reached its online table limit."),
        (130087, "This project reached its compute quota."),
        (540016, "This project reached its Trino catalog limit."),
    ],
)
def test_quota_codes_name_the_limit_and_show_the_server_message(code, limit):
    message = (
        "Project demo reached its limit: 5 of 5 used. "
        "Ask for more: https://example.test/billing."
    )
    body = {"errorCode": code, "usrMsg": message}

    text = _explain_rest_error(_rest_error(412, body, reason="Precondition Failed"))

    assert text == f"{limit} {message}"


def test_storage_quota_prints_the_server_text_once():
    message = (
        "Project demo reached its storage quota of 10.00 GiB. "
        "Ask for more: https://example.test/billing"
    )
    body = {"errorCode": 110059, "usrMsg": message}

    text = _explain_rest_error(_rest_error(412, body, reason="Precondition Failed"))

    assert text == message + "."
    assert text.count("reached its storage quota") == 1


def test_storage_quota_without_server_text_names_the_limit():
    body = {"errorCode": 110059}

    text = _explain_rest_error(_rest_error(412, body, reason="Precondition Failed"))

    assert text.startswith("This project reached its storage quota.")


def test_quota_message_without_a_final_period_gets_one():
    body = {"errorCode": 190004, "usrMsg": "5 of 5 topics used"}

    text = _explain_rest_error(_rest_error(412, body, reason="Precondition Failed"))

    assert text == "This project reached its Kafka topic limit. 5 of 5 topics used."


def test_quota_error_on_a_real_command_reads_as_one_line(tmp_home):
    body = {"errorCode": 110059, "usrMsg": "Project demo reached its storage quota."}

    result = _run_command_raising(tmp_home, _rest_error(412, body))

    assert result.exit_code == 1
    assert "Error: Project demo reached its storage quota." in result.output
    assert "This project reached its storage quota." not in result.output
    assert "Traceback" not in result.output


def test_unauthorized_names_the_config_file_profile(tmp_home):
    config.save(config.HopsConfig(host="https://c.app.hopsworks.ai", api_key="A.B"))

    result = _run_command_raising(tmp_home, _unauthorized())

    assert "HTTP 401, error 200003" in result.output
    assert (
        f"The key came from {config.CONFIG_PATH} (profile default): check it, "
        "or run `hops setup --force`" in result.output
    )


def test_unauthorized_names_the_env_var_not_the_config_file(tmp_home, monkeypatch):
    config.save(config.HopsConfig(host="https://c.app.hopsworks.ai", api_key="A.B"))
    monkeypatch.setenv("HOPSWORKS_API_KEY", "C.D")

    result = _run_command_raising(tmp_home, _unauthorized())

    assert "The key came from HOPSWORKS_API_KEY: check it" in result.output
    assert "hops setup --force" not in result.output


def test_unauthorized_names_the_api_key_flag(tmp_home, monkeypatch):
    monkeypatch.setenv("HOPSWORKS_API_KEY", "C.D")

    result = _run_command_raising(tmp_home, _unauthorized(), args=("--api-key", "E.F"))

    assert "The key came from --api-key: check it." in result.output
    assert "HOPSWORKS_API_KEY" not in result.output


def test_unauthorized_names_the_api_key_stdin_flag(tmp_home):
    result = _run_command_raising(
        tmp_home, _unauthorized(), args=("--api-key-stdin",), stdin="E.F\n"
    )

    assert "The key came from --api-key-stdin: check it." in result.output


def test_unauthorized_without_a_key_points_at_setup(tmp_home):
    result = _run_command_raising(tmp_home, _unauthorized())

    assert f"Check the key in {config.CONFIG_PATH}" in result.output
    assert "hops setup --force" in result.output


SCHEMA_ERROR = {
    "code": "SCHEMA_VALIDATION",
    "message": "Prediction request does not match the deployment schema of 'echo'.",
    "schema_id": "s1",
    "errors": [
        {"row": 0, "field": "x", "reason": "expected double, got str"},
        {"row": None, "field": None, "reason": "instances must be an array"},
    ],
}


@pytest.mark.parametrize(
    "body",
    [{"detail": SCHEMA_ERROR}, {"usrMsg": json.dumps({"detail": SCHEMA_ERROR})}],
    ids=["from-the-model-server", "wrapped-by-the-inference-proxy"],
)
def test_a_model_server_error_keeps_its_code_message_and_reasons(body):
    text = _explain_rest_error(_rest_error(400, body, reason="Bad Request"))

    assert text == (
        "Hopsworks refused the request (HTTP 400, error SCHEMA_VALIDATION): "
        "Prediction request does not match the deployment schema of 'echo'.; "
        "row 0, x: expected double, got str; instances must be an array"
    )


@pytest.mark.parametrize(
    ("errors", "reasons"),
    [
        (
            ["the row is empty", {"row": 1, "reason": "too long"}],
            "; the row is empty; row 1: too long",
        ),
        ("the row is empty", ""),
    ],
    ids=["text-entries", "text-instead-of-a-list"],
)
def test_a_custom_model_server_error_keeps_errors_it_does_not_structure(
    errors, reasons
):
    custom = {"code": 422, "message": "Rejected by the predictor", "errors": errors}
    body = {"usrMsg": json.dumps({"detail": custom})}

    text = _explain_rest_error(_rest_error(422, body, reason="Unprocessable Entity"))

    assert text == (
        "Hopsworks refused the request (HTTP 422, error 422): "
        f"Rejected by the predictor{reasons}"
    )


def test_a_model_server_detail_without_a_code_keeps_the_http_reason():
    body = {"detail": "Not Found"}

    text = _explain_rest_error(_rest_error(404, body, reason="Not Found"))

    assert text == "Hopsworks refused the request (HTTP 404): Not Found"


def test_unauthorized_names_the_sdk_key_cache(tmp_home, monkeypatch):
    config.save(config.HopsConfig(host="https://eu-west.cloud.hopsworks.ai"))
    monkeypatch.chdir(tmp_home)
    (tmp_home / ".hw_api_key").write_text("A.B")

    result = _run_command_raising(tmp_home, _unauthorized())

    cache = tmp_home / ".hw_api_key"
    assert f"The key came from the SDK's key cache {cache}: delete it" in result.output
    assert str(config.CONFIG_PATH) not in result.output


def test_unauthorized_in_internal_mode_adds_no_key_hint(tmp_home, monkeypatch):
    (tmp_home / "token.jwt").write_text("jwt\n")
    monkeypatch.setenv(
        "REST_ENDPOINT", "https://hopsworks.glassfish.service.consul:8182"
    )
    monkeypatch.setenv("SECRETS_DIR", str(tmp_home))

    result = _run_command_raising(tmp_home, _unauthorized())

    assert result.output == (
        "Error: Hopsworks refused the request (HTTP 401, error 200003): "
        "Invalid API key.\n"
    )


def test_missing_tag_schema_says_nothing_was_tagged():
    body = {"errorCode": 370000, "usrMsg": "schema: analytics_table is not defined"}

    text = _explain_rest_error(_rest_error(404, body, reason="Not Found"))

    assert "(HTTP 404, error 370000): schema: analytics_table is not defined. " in text
    assert "only a Hopsworks admin can define one; nothing was tagged" in text


def test_non_json_error_body_falls_back_to_the_http_reason():
    text = _explain_rest_error(
        _rest_error(502, "<html>bad gateway</html>", reason="Bad Gateway")
    )

    assert text == "Hopsworks refused the request (HTTP 502): Bad Gateway"


def test_unrelated_exceptions_are_not_rewritten(tmp_home):
    assert _explain_rest_error(ValueError("boom")) is None
    assert _explain_rest_error(None) is None

    result = _run_command_raising(tmp_home, ValueError("boom"))

    assert isinstance(result.exception, ValueError)


ROLE_FORBIDDEN = {
    "errorCode": 150068,
    "errorMsg": "Your project role does not allow to perform this action.",
}


def _owned_by_jane(mock_project):
    mock_project.owner = "jane@example.com"
    mock_project.project_team = [
        {
            "user": {"email": "dan@example.com", "fname": "Dan", "lname": "Lee"},
            "team_role": "Data scientist",
        },
        {
            "user": {"email": "jane@example.com", "fname": "Jane", "lname": "Doe"},
            "team_role": "Data owner",
        },
    ]


def test_role_refusal_names_the_project_owner_and_is_not_retried(mock_project):
    _owned_by_jane(mock_project)
    deployment = mock.MagicMock()
    deployment.stop.side_effect = _rest_error(403, ROLE_FORBIDDEN)
    mock_project.get_model_serving.return_value.get_deployment.return_value = deployment

    result = CliRunner().invoke(cli, ["deployment", "stop", "fraud"])

    assert result.exit_code == 1
    assert result.output.endswith(
        "Only the project's Data owner can do this: ask Jane Doe\n"
    )
    assert len(result.output.splitlines()) == 1
    deployment.stop.assert_called_once()
    deployment.get_state.assert_not_called()


def test_role_refusal_inside_a_wait_stops_it_at_once(mock_project, clock):
    _owned_by_jane(mock_project)
    deployment = mock.MagicMock()
    deployment.get_state.side_effect = _rest_error(403, ROLE_FORBIDDEN)
    mock_project.get_model_serving.return_value.get_deployment.return_value = deployment

    result = CliRunner().invoke(cli, ["deployment", "stop", "fraud"])

    assert result.exit_code == 1
    assert "Only the project's Data owner can do this: ask Jane Doe" in result.output
    assert deployment.get_state.call_count == 1
    assert clock.now == 0


def test_role_refusal_names_the_owner_email_when_no_name_is_known(mock_project):
    mock_project.owner = "jane@example.com"
    mock_project.project_team = None

    result = _run_command_raising(None, _rest_error(403, ROLE_FORBIDDEN))

    assert result.output == (
        "Error: Only the project's Data owner can do this: ask jane@example.com\n"
    )


def test_role_refusal_without_a_readable_project_asks_the_data_owner(tmp_home):
    result = _run_command_raising(tmp_home, _rest_error(403, ROLE_FORBIDDEN))

    assert result.exit_code == 1
    assert result.output == (
        "Error: Only the project's Data owner can do this: "
        "ask the project's Data owner\n"
    )
    assert _explain_rest_error(_rest_error(403, ROLE_FORBIDDEN)) == (
        "Only the project's Data owner can do this: ask the project's Data owner"
    )


def test_a_sdk_error_wrapping_a_scope_refusal_names_the_scope(tmp_home):
    """hopsworks.login raises ProjectException from the 403 of a key without PROJECT."""
    from hopsworks_common.client.exceptions import ProjectException

    body = dict(NO_SCOPE, usrMsg="Valid scope for this invocation is: [PROJECT]")
    try:
        raise ProjectException("Could not find project demo") from _rest_error(
            403, body
        )
    except ProjectException as exc:
        wrapped = exc

    result = _run_command_raising(tmp_home, wrapped)

    assert result.exit_code == 1
    assert "the PROJECT scope, and yours does not have it" in result.output
    assert "Traceback" not in result.output


def test_a_paused_online_ingestion_prints_its_message(tmp_home):
    from hopsworks_common.client.exceptions import OnlineIngestionException

    message = (
        "Online writes paused: the project's online storage quota is reached "
        "(2.4 of 2 MB)."
    )

    result = _run_command_raising(tmp_home, OnlineIngestionException(message))

    assert result.exit_code == 1
    assert result.output == f"Error: {message}\n"
