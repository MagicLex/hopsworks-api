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
"""Embed text with Hopsworks embedding deployments, as the caller.

Two deployments serve the same model: one for agent queries, one for builds
and refreshes. Each is named by configuration, never by a key.

    HOPSABLE_EMBEDDING_PROJECT           the project serving the deployments
    HOPSABLE_EMBEDDING_MODEL             the model name sent in each request, and the one each answer must report
    HOPSABLE_EMBEDDING_DEPLOYMENT        the query deployment, default ``embedder``
    HOPSABLE_EMBEDDING_BUILD_DEPLOYMENT  the build deployment, default ``embedderbuild``
    HOPSABLE_EMBEDDING_QUERY_DEADLINE_S  seconds one query call may take in all, default 30
    HOPSABLE_EMBEDDING_BUILD_DEADLINE_S  seconds one build call may take in all, default 600

The call goes through the Istio ingress the way ``deployment.predict`` does,
with the caller's own credentials: in a job or a deployment that is its
serving API key (``Authorization: ApiKey``); outside a cluster it falls back to
the Hopsworks inference route of the serving project. No other key is read.

The request is OpenAI's embeddings body inside KServe's envelope::

    {"instances": [{"model": "<model>", "input": ["text", ...]}]}
    {"predictions": [{"model": "<model>", "data": [{"embedding": [...]}, ...]}]}

A busy pod answers 429 with ``Retry-After`` at once. That, and a connection that
failed before a byte was sent, are the only retried failures: with the
``Retry-After`` wait plus jitter, or an exponential backoff when that is longer,
inside one deadline that counts the time each attempt took. Every attempt is
one HTTP request: the transport underneath does not retry.

``hops fg embed`` writes groups with :func:`embed_texts`, and the agent ``hops
agent init --search`` writes embeds its queries with :func:`embed_query`.
"""

from __future__ import annotations

import json
import os
import random
import time
from types import SimpleNamespace

import requests
from hopsworks_apigen import public


PROJECT_ENV = "HOPSABLE_EMBEDDING_PROJECT"
DEPLOYMENT_ENV = "HOPSABLE_EMBEDDING_DEPLOYMENT"
BUILD_DEPLOYMENT_ENV = "HOPSABLE_EMBEDDING_BUILD_DEPLOYMENT"
MODEL_ENV = "HOPSABLE_EMBEDDING_MODEL"
QUERY_DEADLINE_ENV = "HOPSABLE_EMBEDDING_QUERY_DEADLINE_S"
BUILD_DEADLINE_ENV = "HOPSABLE_EMBEDDING_BUILD_DEADLINE_S"

DEFAULT_QUERY_DEPLOYMENT = "embedder"
DEFAULT_BUILD_DEPLOYMENT = "embedderbuild"

#: Texts per request, as the deployments cap them: the query one takes 8, the build one 64.
QUERY_BATCH = 8
BUILD_BATCH = 64
#: Seconds one call may take in all, attempts and waits included.
QUERY_DEADLINE_S = 30.0
BUILD_DEADLINE_S = 600.0
#: Seconds to connect for one attempt; the read waits for what is left of the deadline.
CONNECT_TIMEOUT_S = 10.0
#: Backoff between attempts: the first wait, doubling up to the cap, before jitter.
BACKOFF_FIRST_S = 0.5
BACKOFF_MAX_S = 8.0
#: Jitter added to each wait, as a fraction of it.
JITTER = 0.25
#: Wait used when a 429 carries no usable Retry-After.
RETRY_AFTER_DEFAULT_S = 1.0

_routes: dict[tuple[str, str], tuple] = {}


class EmbedError(RuntimeError):
    """An embedding call did not complete; it names the deployment and the last status."""


@public
def endpoint(
    project: str | None = None,
    deployment: str | None = None,
    model: str | None = None,
    *,
    build: bool = False,
) -> tuple[str, str, str]:
    """The (project, deployment, model) to embed with: the arguments, else the environment.

    The deployment is the query one, or the build one with ``build``; each has a default.

    Raises:
        ValueError: The project or the model is neither passed nor set in the environment.
    """
    if build:
        deployment = (
            deployment
            or os.environ.get(BUILD_DEPLOYMENT_ENV)
            or DEFAULT_BUILD_DEPLOYMENT
        )
    else:
        deployment = (
            deployment or os.environ.get(DEPLOYMENT_ENV) or DEFAULT_QUERY_DEPLOYMENT
        )
    project = project or os.environ.get(PROJECT_ENV)
    model = model or os.environ.get(MODEL_ENV)
    missing = [
        name
        for name, value in ((PROJECT_ENV, project), (MODEL_ENV, model))
        if not value
    ]
    if missing:
        raise ValueError(
            "No embedding endpoint is configured: set " + ", ".join(missing) + "."
        )
    return project, deployment, model


@public
def embed_texts(
    texts: list[str],
    *,
    project: str | None = None,
    deployment: str | None = None,
    model: str | None = None,
) -> list[list[float]]:
    """One vector per text, in order, from the build deployment, for builds and refreshes.

    Texts go in requests of ``BUILD_BATCH``, each with its own deadline
    (``BUILD_DEADLINE_S``). An answer with another count of vectors, or from
    another model, raises, so a vector is never paired with the wrong text.

    Raises:
        ValueError: No endpoint is configured, or the answer is not one vector per text of the model.
        EmbedError: The deployment stayed busy past the deadline, or refused the call.
    """
    return _embed(
        texts,
        endpoint(project, deployment, model, build=True),
        BUILD_BATCH,
        _deadline(BUILD_DEADLINE_ENV, BUILD_DEADLINE_S),
    )


@public
def embed_query(
    text: str,
    *,
    project: str | None = None,
    deployment: str | None = None,
    model: str | None = None,
) -> list[float]:
    """The vector of one query text from the query deployment, within ``QUERY_DEADLINE_S``.

    Raises:
        ValueError: No endpoint is configured, or the answer is not one vector of the model.
        EmbedError: The deployment stayed busy past the deadline, or refused the call.
    """
    return _embed(
        [text],
        endpoint(project, deployment, model),
        QUERY_BATCH,
        _deadline(QUERY_DEADLINE_ENV, QUERY_DEADLINE_S),
    )[0]


def _deadline(env: str, default: float) -> float:
    raw = os.environ.get(env)
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"{env} must be a number of seconds, got {raw!r}.") from None
    if value <= 0:
        raise ValueError(f"{env} must be positive, got {raw!r}.")
    return value


def _embed(
    texts: list[str], target: tuple[str, str, str], batch: int, deadline_s: float
) -> list[list[float]]:
    project, deployment, model = target
    vectors: list[list[float]] = []
    for start in range(0, len(texts), batch):
        chunk = list(texts[start : start + batch])
        answer = _predict(
            project,
            deployment,
            {"instances": [{"model": model, "input": chunk}]},
            deadline_s,
        )
        vectors.extend(_vectors(answer, len(chunk), model))
    return vectors


def _vectors(answer: dict, count: int, model: str) -> list[list[float]]:
    try:
        prediction = answer["predictions"][0]
        data = prediction["data"]
    except (KeyError, IndexError, TypeError):
        raise ValueError(
            "The embedding deployment answered without predictions[0].data."
        ) from None
    if prediction.get("model") != model:
        raise ValueError(
            f"The embedding deployment reports model {prediction.get('model')!r}, not {model!r}."
        )
    if len(data) != count:
        raise ValueError(
            f"The embedding deployment returned {len(data)} vectors for {count} texts."
        )
    if all("index" in item for item in data):
        data = sorted(data, key=lambda item: item["index"])
    return [list(item["embedding"]) for item in data]


def _predict(project: str, deployment: str, body: dict, deadline_s: float) -> dict:
    """POST ``body``; retried only on a 429 or a connection that never sent, inside ``deadline_s`` in all."""
    from hopsworks_common.client.base import _never_sent
    from hopsworks_common.client.exceptions import RestAPIError

    payload = json.dumps(body)
    start = time.monotonic()
    deadline = start + deadline_s
    attempt = 0
    last = "no attempt"

    def spent() -> str:
        return f"{time.monotonic() - start:.1f} s, {attempt + 1} attempt{'s' if attempt else ''}"

    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            raise EmbedError(
                f"Embedding deployment {deployment!r} gave no answer in {deadline_s:g} s: last {last}."
            )
        wait = 0.0
        try:
            return _send(project, deployment, payload, left, deadline)
        except (RestAPIError, requests.HTTPError) as exc:
            response = exc.response
            status = getattr(response, "status_code", None)
            if status == 404:
                # A deployment taken off the platform answers its id with 404: the next call resolves the route again.
                _routes.pop((project, deployment), None)
            if status != 429:
                raise EmbedError(
                    f"Embedding deployment {deployment!r} answered HTTP {status} after {spent()}: "
                    f"{_answer_text(response)}. Not retried."
                ) from exc
            last = "HTTP 429"
            wait = _retry_after(response)
        except requests.exceptions.ConnectionError as exc:
            if not _never_sent(exc):
                raise EmbedError(
                    f"Embedding deployment {deployment!r} dropped the connection after the request went out "
                    f"({type(exc).__name__}, after {spent()}): not retried."
                ) from exc
            last = f"connection error ({type(exc).__name__})"
        # A read timeout, or an error answer at or past the deadline.
        except requests.exceptions.Timeout as exc:
            raise EmbedError(
                f"Embedding deployment {deployment!r} did not answer within the deadline of {deadline_s:g} s "
                f"({type(exc).__name__}, after {spent()})."
            ) from exc
        pause = max(wait, min(BACKOFF_MAX_S, BACKOFF_FIRST_S * 2**attempt))
        pause += random.uniform(0, JITTER * pause)
        attempt += 1
        if time.monotonic() + pause >= deadline:
            raise EmbedError(
                f"Embedding deployment {deployment!r} stayed unavailable for {deadline_s:g} s: last {last}."
            )
        time.sleep(pause)


#: Characters of a refusal's own text kept in an EmbedError.
ANSWER_TEXT_MAX = 300


def _answer_text(response) -> str:
    """The refusal's own words: the predictor names its upstream ("lex-embed did not answer: ...")."""
    if response is None:
        return "no answer body"
    try:
        doc = response.json()
    except ValueError:
        doc = None
    text = ""
    if isinstance(doc, dict):
        words = [_words(doc.get(key)) for key in ("detail", "errorMsg", "usrMsg", "message", "error")]
        # Hopsworks wraps a predictor's refusal as 500 250007: errorMsg is generic, usrMsg holds the predictor's body.
        text = ": ".join(dict.fromkeys(w for w in words if w))
    if not text and doc is None:
        text = (getattr(response, "text", "") or "").strip()
    text = " ".join(text.split())
    if not text:
        return "no answer body"
    return text if len(text) <= ANSWER_TEXT_MAX else text[: ANSWER_TEXT_MAX - 3] + "..."


def _words(value) -> str:
    """A refusal field's text; a field that is itself a JSON body gives its own detail or message."""
    if not isinstance(value, str) or not value.strip():
        return ""
    try:
        inner = json.loads(value)
    except ValueError:
        return value.strip()
    if isinstance(inner, dict):
        for key in ("detail", "message", "error"):
            if isinstance(inner.get(key), str) and inner[key].strip():
                return inner[key].strip()
    return value.strip()


def _retry_after(response) -> float:
    try:
        return max(0.0, float(response.headers.get("Retry-After")))
    except (TypeError, ValueError, AttributeError):
        return RETRY_AFTER_DEFAULT_S


def _send(
    project: str, deployment: str, payload: str, left: float, deadline: float
) -> dict:
    """One HTTP request.

    With ``timeout`` the client sends once. Under ``deadline`` every socket
    wait is clipped to the time left; an error answer raises ``RestAPIError``,
    or ``requests.exceptions.Timeout`` once the deadline has passed. The session
    is a plain ``requests`` one, whose adapters retry nothing.
    """
    from hopsworks_common import client

    namespace, name, project_id, platform_id = _route(project, deployment)
    # Istio only from inside the cluster: an external client (a sandbox, a laptop) may not reach the
    # ingress at all, so it goes through the Hopsworks REST route, the member or the platform one.
    istio = None if client._get_instance()._is_external() else client.istio._get_instance()
    if istio is not None:
        from hopsworks_common.constants import PREDICTOR
        from hsml.core.serving_api import ServingApi

        path = ServingApi()._get_istio_inference_path(
            SimpleNamespace(
                project_namespace=namespace,
                name=name,
                model_server=PREDICTOR.MODEL_SERVER_PYTHON,
            )
        )
        sender, with_base = istio, False
    elif platform_id is not None:
        path = ["serving", "platform", f"{platform_id}:predict"]
        sender, with_base = client._get_instance(), True
    else:
        path = ["project", project_id, "inference", "models", name + ":predict"]
        sender, with_base = client._get_instance(), True
    return sender._send_request(
        "POST",
        path,
        headers={"content-type": "application/json"},
        data=payload,
        with_base_path_params=with_base,
        timeout=(min(CONNECT_TIMEOUT_S, left), left),
        deadline=deadline,
    )


def _route(project: str, deployment: str) -> tuple[str, str, int, int | None]:
    """The ingress path segment of the serving project, the deployment, the project id and its platform id, read once per process.

    A deployment an administrator opened to every user is found among the
    platform deployments (``GET /serving/platform``), matched on its name and
    the configured project's name, namespace or id, and called by its id.
    Only an administrator flags one, so a same-named project of another owner
    is never reached. Otherwise the caller is a member of the serving project
    and it is read by name, as before; a backend without platform deployments
    answers the list with 404.
    """
    key = (project, deployment)
    if key not in _routes:
        from hopsworks_common import client
        from hopsworks_common.client.exceptions import RestAPIError
        from hopsworks_common.project import Project

        sender = client._get_instance()
        try:
            listed = sender._send_request("GET", ["serving", "platform"])
        except RestAPIError as exc:
            if getattr(exc.response, "status_code", None) != 404:
                raise
            listed = []
        matches = [
            d
            for d in listed or []
            if d.get("name") == deployment
            and project
            in (d.get("projectName"), d.get("namespace"), str(d.get("projectId")))
        ]
        if len(matches) > 1:
            raise EmbedError(
                f"Several platform deployments named {deployment!r} match project {project!r}: "
                f"name the project by id ({', '.join(str(d.get('projectId')) for d in matches)})."
            )
        if matches:
            d = matches[0]
            _routes[key] = (d["namespace"], deployment, d["projectId"], d["id"])
        else:
            info = sender._send_request("GET", ["project", "getProjectInfo", project])
            serving = Project.from_response_json(info)
            _routes[key] = (serving.backing_name, deployment, serving.id, None)
    return _routes[key]
