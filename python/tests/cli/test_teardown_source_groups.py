"""``hops factory system delete`` keeps a data source that feature groups still use.

Hopsworks deletes every feature group made from a data source with it.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest import mock

import click
import hopsworks  # noqa: F401 - loads hsml in the order its modules need
import pytest
import requests
from hopsworks.cli import teardown
from hopsworks_common import client
from hopsworks_common.client.exceptions import RestAPIError


SOURCE = teardown.Asset("data source", "churn_crm")


def _group(name, version, connector_id):
    return {
        "name": name,
        "version": version,
        "dataSource": {"storageConnector": {"id": connector_id}},
    }


def _error(status):
    response = requests.Response()
    response.status_code = status
    response.reason = "err"
    response._content = b'{"errorMsg": "failed"}'
    return RestAPIError("https://hops.example/hopsworks-api/api", response)


@pytest.fixture
def backend(monkeypatch):
    """The backend's answers by method and last path part, with data source churn_crm of id 5 and no feature group on it, and the requests it got."""
    answers = {
        ("GET", "churn_crm"): {"id": 5, "name": "churn_crm"},
        ("GET", "featuregroups"): [_group("other", 1, 6)],
        ("DELETE", "churn_crm"): None,
    }
    sent = []

    def send(method, path, query_params=None, **_):
        sent.append((method, path, query_params))
        answer = answers[(method, path[-1])]
        if isinstance(answer, Exception):
            raise answer
        return answer

    instance = mock.Mock(_project_id=119, _send_request=send)
    monkeypatch.setattr(client, "_get_instance", lambda: instance)
    return answers, sent


def _deleter(groups=()):
    fs = SimpleNamespace(
        id=67,
        get_feature_group=lambda name, version: groups[0],
        get_feature_groups=lambda name=None: list(groups),
    )
    return teardown.Deleter(SimpleNamespace(get_feature_store=lambda: fs))


def _deletes(sent):
    return [request for request in sent if request[0] == "DELETE"]


@pytest.mark.parametrize(
    ("left", "named"),
    [
        ([_group("orders", 2, 5)], "orders v2 uses it"),
        (
            [_group("orders", 2, 5), _group("returns", 1, 5)],
            "orders v2, returns v1 use it",
        ),
    ],
    ids=["one", "two"],
)
def test_a_data_source_with_another_owners_feature_group_is_kept(backend, left, named):
    answers, sent = backend
    answers[("GET", "featuregroups")] = [_group("other", 1, 6), *left]
    outcome = _deleter().delete(SOURCE)
    assert _deletes(sent) == []
    assert outcome == f"kept data source churn_crm: {named}"


def test_a_data_source_of_a_feature_group_the_same_run_kept_is_kept(backend):
    answers, sent = backend
    answers[("GET", "featuregroups")] = [_group("orders", 1, 5)]
    group = mock.Mock(description="made by sales", version=1)
    doc = {
        "data": {"feature_group": "orders", "version": 1},
        "ingestion": {"sources": [{"name": "churn_crm", "reused": False}]},
    }
    planned, _ = teardown.plan(doc, "churn", {})
    deleter = _deleter([group])
    steps = [
        (a.kind, lambda a=a: deleter.delete(a))
        for a in planned
        if (a.kind, a.version) in {("feature group", 1), ("data source", None)}
    ]
    outcomes = []
    failed = teardown.run(steps, lambda kind, outcome: outcomes.append((kind, outcome)))
    assert _deletes(sent) == []
    assert failed is None
    group.delete.assert_not_called()
    assert [kind for kind, _ in outcomes] == ["feature group", "data source"]
    assert outcomes[0][1].endswith("not created by churn")
    assert outcomes[1][1] == "kept data source churn_crm: orders v1 uses it"


def test_a_data_source_no_feature_group_uses_is_deleted_by_the_id_read(backend):
    _, sent = backend
    assert _deleter().delete(SOURCE) == "deleted"
    assert _deletes(sent) == [
        (
            "DELETE",
            ["project", 119, "featurestores", 67, "storageconnectors", "churn_crm"],
            {"expectedId": 5},
        )
    ]


@pytest.mark.parametrize("status", [404, 500])
def test_a_data_source_whose_feature_groups_cannot_be_read_is_kept(backend, status):
    answers, sent = backend
    answers[("GET", "featuregroups")] = _error(status)
    outcome = _deleter().delete(SOURCE)
    assert _deletes(sent) == []
    assert outcome.startswith(
        "kept data source churn_crm: Could not list the feature groups made from it: "
    )


@pytest.mark.parametrize("method", ["GET", "DELETE"])
def test_a_data_source_request_that_fails_raises_unless_it_is_gone(backend, method):
    answers, _ = backend
    answers[(method, "churn_crm")] = _error(404)
    assert _deleter().delete(SOURCE) == "gone"
    answers[(method, "churn_crm")] = _error(500)
    with pytest.raises((RestAPIError, click.ClickException), match="500"):
        _deleter().delete(SOURCE)
