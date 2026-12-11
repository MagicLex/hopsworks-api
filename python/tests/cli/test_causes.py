"""A data source failure gets one ``Cause:`` line when its text is a recorded one.

Each case is a failure text recorded on the dev or prod cluster, with the
project's bucket, host and Supabase project names replaced. Texts that already
name their cause, and requests' bare 404 from Hopsworks' own endpoints, get no
line.
"""

from __future__ import annotations

import json

import click
import httpx
import pytest
import requests
from click.testing import CliRunner
from hopsworks.cli import causes
from hopsworks.cli.commands.setup import _failed
from hopsworks.cli.main import cli
from hopsworks_common.client.exceptions import RestAPIError


RECORDED = {
    # Supabase pooler on a paused project (evidence 20261207-supabase-paused).
    "supabase-paused": (
        "FATAL:  (ENOTFOUND) tenant/user postgres.abcdefghijklmnopqrst not found"
    ),
    # Turns 296 and 304, error 270136.
    "api-refused-key": (
        "Could not connect to data source 'kleer': Hopsworks refused the request "
        "(HTTP 400, error 270136): The API at api.example.com refused the "
        "credentials (HTTP 401)."
    ),
    # Turn 238, error 270136.
    "tls-untrusted": (
        "Could not connect to data source 'ecb_api': Hopsworks refused the request "
        "(HTTP 400, error 270136): Could not reach api.example.com: "
        "(certificate_unknown) PKIX path building failed: "
        "sun.security.provider.certpath.SunCertPathBuilderException: unable to "
        "find valid certification path to requested target"
    ),
    # Turns 246 and 293.
    "object-missing": (
        "Could not create external FG: Schema fetch failed for path 'Gold.csv/' "
        "on data source 's3_data':\nHTTP Error: HTTP HEAD error checking "
        "'s3://example-bucket/Gold.csv' (HTTP 404 Not Found)"
    ),
    # Turns 246, 289 and 293.
    "no-files-matched": (
        "Could not create external FG: Schema fetch failed for path 'Gold/*' on "
        "data source 's3_data':\nIO Error: No files found that match the pattern "
        '"s3://example-bucket/Gold/*/**/*.parquet"'
    ),
    # Turn 289.
    "not-delta": (
        "Could not create external FG: Schema fetch failed for path 'Gold' on data "
        "source 's3_data':\nIO Error: DeltaKernel GenericError (5): Generic delta "
        "kernel error: No files in log segment"
    ),
    # Turn 278 (Confluence through dlt).
    "rest-404": (
        "Could not preview data source 'confluence': Schema fetch failed for table "
        "'space' on data source 'confluence':\nIn processing pipe `space`: "
        "extraction of resource `space` in `generator` `paginate_resource` caused "
        "an exception: 404 Client Error: Not Found for url: "
        "https://example.atlassian.net/rest/api/space?next=true&limit=5&start=5"
    ),
    # Localhost turn 2026-12-07 13:09:49Z, Supabase source main_db (HABLE-393).
    "postgres-rls-recursion": (
        "Could not preview data source 'main_db': Schema fetch failed for table "
        "'users' on data source 'main_db':\ninfinite recursion detected in "
        'policy for relation "users". Detail: Failed'
    ),
}


@pytest.mark.parametrize("entry", causes.CAUSES, ids=lambda entry: entry.id)
def test_each_recorded_text_gets_its_cause(entry):
    assert causes.cause(RECORDED[entry.id]) == entry.text


def test_every_entry_has_a_recorded_text():
    assert {entry.id for entry in causes.CAUSES} == set(RECORDED)


@pytest.mark.parametrize(
    "message",
    [
        # Hopsworks' own text already names the cause.
        "Hopsworks refused the request (HTTP 400, error 270060): Storage "
        "connector type 'GOOGLE_SHEETS' is not yet supported",
        "Hopsworks refused the request (HTTP 400, error 130000): SQL connector "
        "authentication method is not supported",
        # Turn 402: plain HTTP to a TLS port, a connector gap with no user step.
        "Could not preview data source 'ch': ('Connection aborted.', "
        "RemoteDisconnected('Remote end closed connection without response')) "
        "http://play.example.com:443",
        # Turn 306: neutral already.
        "Backend unavailable: ReadTimeout",
        "Hopsworks refused the request (HTTP 503, error 0): Service Unavailable",
    ],
)
def test_texts_that_name_their_cause_get_no_line(message):
    assert causes.cause(message) is None
    assert causes.with_cause(message) == message


def _requests_404(url: str) -> requests.HTTPError:
    response = requests.Response()
    response.status_code = 404
    response.reason = "Not Found"
    response.url = url
    with pytest.raises(requests.HTTPError) as caught:
        response.raise_for_status()
    return caught.value


def test_setup_wait_404_gets_no_line():
    # setup.py's _wait_for_key raises this; _failed is what the user reads.
    exc = _requests_404(
        "https://hopsworks.example.com/hopsworks-api/api/auth/token-flow/wait/abc"
    )
    message = _failed("hopsworks.example.com", exc).message
    assert "404 Client Error: Not Found for url" in message
    assert causes.cause(message) is None


def test_superset_404_gets_no_line():
    exc = _requests_404(
        "https://hopsworks.example.com/superset/api/v1/security/csrf_token/"
    )
    assert causes.cause(f"Could not reach Superset: {exc}") is None


def test_feature_logging_404_gets_no_line():
    request = httpx.Request("POST", "https://hopsworks.example.com/log")
    with pytest.raises(httpx.HTTPStatusError) as caught:
        httpx.Response(404, request=request).raise_for_status()
    assert causes.cause(str(caught.value)) is None


def _run(exc: BaseException, wrap: str | None = None):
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
        return CliRunner().invoke(cli, ["boom"])
    finally:
        del cli.commands["boom"]


def test_a_wrapped_data_source_error_prints_the_raw_text_then_the_cause(tmp_home):
    result = _run(Exception(RECORDED["object-missing"]), wrap="")
    assert result.exit_code == 1
    lines = result.output.splitlines()
    assert "HTTP HEAD error checking 's3://example-bucket/Gold.csv'" in result.output
    assert lines[-1] == "Cause: " + causes.cause(RECORDED["object-missing"])


def test_a_rest_error_carrying_a_recorded_text_gets_the_cause(tmp_home):
    response = requests.Response()
    response.status_code = 400
    response.reason = "Bad Request"
    response._content = json.dumps(
        {
            "errorCode": 270136,
            "usrMsg": "The API at api.example.com refused the credentials (HTTP 401).",
        }
    ).encode()
    exc = RestAPIError(
        "https://hopsworks.example.com/hopsworks-api/api/project/119/storageconnectors",
        response,
    )
    result = _run(exc)
    assert result.exit_code == 1
    assert "refused the credentials (HTTP 401)" in result.output
    assert result.output.splitlines()[-1] == "Cause: " + causes.cause(
        RECORDED["api-refused-key"]
    )


def test_a_failure_without_a_recorded_text_prints_no_cause(tmp_home):
    result = _run(Exception("Could not preview: table not found"), wrap="")
    assert result.exit_code == 1
    assert "Cause:" not in result.output
