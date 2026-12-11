"""One ``Cause:`` line for data source failures whose raw text hides the cause.

A data source failure reaches the CLI as Hopsworks' or the driver's own text:
DuckDB's HTTP HEAD error, a JVM ``PKIX`` line, the Supabase pooler's
``ENOTFOUND``. The root group prints that text unchanged and adds the line
from the first entry whose pattern finds it, naming which side holds the
fault and the next step.

Each entry matches a text recorded from a real failure. An entry names the
user's side only when the matched text proves it (a 404 for a named object, a
refusal of a named credential); otherwise it names no side.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Cause:
    """A recorded failure text and the line printed under it."""

    id: str
    match: re.Pattern[str]
    side: str
    text: str


CAUSES: tuple[Cause, ...] = (
    Cause(
        "supabase-paused",
        re.compile(r"\(ENOTFOUND\) tenant/user \S+ not found"),
        "user's Supabase project",
        "The Supabase pooler does not know this project: it is paused or "
        "deleted. Restore it on its Supabase project page; the login is not "
        "the cause.",
    ),
    Cause(
        "api-refused-key",
        re.compile(r"refused the credentials \(HTTP 40[13]\)"),
        "the API's account",
        "The API refused the key or token: it is wrong, expired or lacks "
        "access. Get a valid one from the API's account and set it on the data "
        "source again.",
    ),
    Cause(
        "tls-untrusted",
        re.compile(r"PKIX path building failed"),
        "neutral",
        "Hopsworks does not trust the server's TLS certificate (self-signed, "
        "or an issuer missing from the chain). Check the host name; if it is "
        "right, the server's certificate chain must be fixed or the Hopsworks "
        "admin must add its CA.",
    ),
    Cause(
        "object-missing",
        re.compile(r"HTTP HEAD error checking '(?:s3|gs|abfss?)://[^']+' \(HTTP 404"),
        "user's path",
        "No object exists at that path in the bucket. List what is there with "
        "`hops datasource tables <name>` and use one of its paths.",
    ),
    Cause(
        "no-files-matched",
        re.compile(r"No files found that match the pattern"),
        "user's path or format",
        "No file of the given format is under that path. Check `--path` and "
        "`--data-format` against `hops datasource tables <name>`.",
    ),
    Cause(
        "not-delta",
        re.compile(r"No files in log segment"),
        "user's path or format",
        "The path holds no Delta table (no `_delta_log` commits). Use the "
        "format the files have, or the path of the table itself.",
    ),
    # dlt's extraction wording only: requests' bare raise_for_status text also
    # comes from Hopsworks' own endpoints, where the API's docs are no help.
    Cause(
        "rest-404",
        re.compile(r"caused an exception: 404 Client Error: Not Found for url"),
        "user's endpoint",
        "The API answered 404 for this endpoint: the path or a parameter is "
        "wrong for this API. Check the endpoint against the API's "
        "documentation.",
    ),
    Cause(
        "postgres-rls-recursion",
        re.compile(r"infinite recursion detected in policy for relation"),
        "the data source's database",
        "A row-level security policy on this table refers to itself. The "
        "table's owner fixes the policy in the database; the read-only login "
        "is not the cause.",
    ),
)


def cause(message: str) -> str | None:
    """Return the Cause text of the first entry matching ``message``, or None."""
    for entry in CAUSES:
        if entry.match.search(message):
            return entry.text
    return None


def with_cause(message: str) -> str:
    """Return ``message`` with its ``Cause:`` line appended when one applies."""
    text = cause(message)
    return f"{message}\nCause: {text}" if text else message
