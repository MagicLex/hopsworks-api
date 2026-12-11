"""Shared fixtures for CLI tests.

The central ``mock_project`` fixture patches ``hopsworks.cli.session`` so no
test ever touches ``hopsworks.login()`` or the real SDK. Individual tests
customise the returned ``Project`` mock to shape the command's output.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
from pathlib import Path
from unittest import mock

import pytest
from hopsworks.cli import agents, config, output, session, system_doc, waits
from hopsworks.cli.commands import factory
from hopsworks_common.core.dataset_api import DatasetApi

from tests.fixtures.backend_fixtures import backend_fixtures_json


def _is_agent(args) -> bool:
    return (
        isinstance(args, (list, tuple))
        and bool(args)
        and Path(str(args[0])).name in agents.AGENTS
    )


@pytest.fixture(autouse=True)
def agents_started(monkeypatch):
    """The agents a test starts, recorded instead of run: no test ever starts a real Claude Code or GitHub Copilot.

    Each is `(argv, env, lease)`, the lease being the one on the directory it
    started in, taken while it ran. One run as a child (a leased start) exits 0
    at once; one exec'd (an unleased start, a draft) ends the command as an exec
    would, with SystemExit(0). A test that patches `subprocess.run` or
    `os.execvpe` itself replaces this, and a capture of `subprocess.run` it makes
    first (to pass other commands through) still records agents.
    """
    started = []
    run = subprocess.run
    # A launch changes into the system's directory before it starts the agent.
    # monkeypatch restores the directory of its first chdir, so that is this one.
    monkeypatch.chdir(os.getcwd())

    def child(args, *rest, **kwargs):
        if not _is_agent(args):
            return run(args, *rest, **kwargs)
        started.append((list(args), kwargs.get("env"), system_doc.lease(Path.cwd())))
        return subprocess.CompletedProcess(args, 0)

    def execvpe(file, args, env):
        if not _is_agent(args):
            raise AssertionError(f"a test exec'd {args}, which would replace pytest")
        started.append((list(args), env, system_doc.lease(Path.cwd())))
        raise SystemExit(0)

    monkeypatch.setattr(subprocess, "run", child)
    monkeypatch.setattr(os, "execvpe", execvpe)
    return started


@pytest.fixture(autouse=True)
def outside_a_terminal(monkeypatch):
    """No test runs as inside a Hopsworks Terminal unless it sets the variable: a build started in one extends the real Terminal session."""
    monkeypatch.delenv("TERMINAL_SHARED_SECRET", raising=False)


@pytest.fixture(autouse=True)
def reset_output_mode(monkeypatch):
    """CliRunner shares one process across commands and tests."""
    monkeypatch.setattr(output, "JSON_MODE", False)


@pytest.fixture(autouse=True)
def factory_enabled():
    """Run `hops factory` commands as on a cluster with the Factory enabled; test_factory_enabled checks the check."""
    with mock.patch.object(factory, "_require_enabled"):
        yield


@pytest.fixture(autouse=True)
def copilot_signed_in():
    """Start GitHub Copilot as a signed-in Terminal does, whatever `gh` on this machine says; test_agents checks the check."""
    with mock.patch.object(agents, "copilot_signed_in", return_value=True):
        yield


class Clock:
    """Time for `waits`: sleeping moves it on at once."""

    def __init__(self):
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def tty(monkeypatch):
    """A terminal on stdin, so prompts are asked and the runner's input answers them."""
    monkeypatch.setattr(output, "_stdin_tty", lambda: True)


@pytest.fixture
def clock():
    """Run every wait, the CLI's and the SDK's, on a fake clock: a 600 s timeout passes in no time."""
    fake = Clock()
    with (
        mock.patch.object(waits, "time", fake),
        # The SDK's await_termination sleeps between its polls.
        mock.patch("hopsworks_common.engine.execution_engine.time", fake),
    ):
        yield fake


FIXTURES = Path(__file__).parent / "fixtures"


def backend(name: str) -> dict:
    """A backend response body from fixtures/: captured from a cluster, or edited from one."""
    return json.loads((FIXTURES / f"{name}.json").read_text())


def execution(key: str) -> dict:
    """A captured execution body from the SDK's fixtures, tests/fixtures/execution_fixtures.json."""
    return copy.deepcopy(backend_fixtures_json["execution"][key]["response"])


def environment_refused(code: int = 300029) -> Exception:
    """The 403 Hopsworks answers a change to an environment the caller did not create (code 300029)."""
    import requests
    from hopsworks_common.client.exceptions import RestAPIError

    response = requests.Response()
    response.status_code = 403
    response.reason = "Forbidden"
    response._content = json.dumps(
        {
            "errorCode": code,
            "errorMsg": "Only the creator of the environment or a Data owner can change it.",
            "usrMsg": "Only the creator of environment shop-app-env or a Data owner can change it.",
        }
    ).encode()
    return RestAPIError(
        "https://h/hopsworks-api/api/project/119/python/environments/shop-app-env/libraries/r.txt",
        response,
    )


def environment_missing(name: str) -> Exception:
    """The 404 Hopsworks answers for an environment that is gone."""
    import requests
    from hopsworks_common.client.exceptions import RestAPIError

    response = requests.Response()
    response.status_code = 404
    response.reason = "Not Found"
    response._content = json.dumps({"errorMsg": "Environment not found."}).encode()
    return RestAPIError(
        f"https://h/hopsworks-api/api/project/119/python/environments/{name}",
        response,
    )


class Environments:
    """The project's environments by name, as `get_environment_api()` serves them; a clone or create adds one."""

    def __init__(self, mock_project, *names):
        self.api = mock_project.get_environment_api.return_value
        self.envs = {}
        for name in names:
            self.add(name)
        self.api.get_environment.side_effect = self.envs.get
        self.api.create_environment.side_effect = lambda name, **kwargs: self.add(name)

    def add(self, name):
        env = mock.MagicMock(name=f"env {name}")
        env.name = name
        # A copy `<env>-app-env-<user>` was created by its user.
        env.creator = name.rsplit("-app-env-", 1)[1] if "-app-env-" in name else None
        env.commands = None
        env.library_versions = None
        # A project environment; a test of a built-in one sets it to True.
        env.preinstalled = False
        self.envs[name] = env
        return env


class HopsFS:
    """The Logs dataset: each path's content, and the existence check it shows up at (1 = the first)."""

    def __init__(self):
        self.files: dict[str, tuple[str, int]] = {}
        self.checks: dict[str, int] = {}

    def exists(self, path: str) -> bool:
        self.checks[path] = self.checks.get(path, 0) + 1
        return path in self.files and self.checks[path] >= self.files[path][1]

    def download(self, path, local_path=None, overwrite=False, **kwargs) -> str:
        target = os.path.join(local_path, os.path.basename(path))
        with open(target, "w") as fd:
            fd.write(self.files[path][0])
        return target


@pytest.fixture
def hopsfs():
    """A fake Logs dataset behind the SDK's DatasetApi; tests put files in `files`."""
    fake = HopsFS()
    with (
        mock.patch.object(DatasetApi, "exists", lambda self, path: fake.exists(path)),
        mock.patch.object(
            DatasetApi,
            "download",
            lambda self, path, *a, **k: fake.download(path, *a, **k),
        ),
    ):
        yield fake


# The reason Kubernetes gave for a pod it could not place on the dev cluster.
PENDING_REASON = (
    "FailedScheduling: 0/6 nodes are available: 1 node(s) didn't match Pod's node "
    "affinity/selector, 5 Insufficient memory. preemption: 0/6 nodes are available: "
    "1 Preemption is not helpful for scheduling, 5 No preemption victims found for "
    "incoming pod."
)


@pytest.fixture
def unschedulable():
    """The KubeMonitorDTO of a job execution whose pod Kubernetes cannot place."""
    return execution("get_python_queued")["kubeMonitor"]


def _isolate_home(home, monkeypatch):
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(config, "CONFIG_PATH", home / ".hops.toml")
    monkeypatch.setattr(config, "LEGACY_YAML_PATH", home / ".hops" / "config")
    for key in (
        "HOPSWORKS_HOST",
        "HOPSWORKS_API_KEY",
        "HOPSWORKS_PROJECT",
        "HOPSWORKS_PROJECT_ID",
        "HOPSWORKS_HOSTNAME_VERIFICATION",
        "HOPSWORKS_PORT",
        "REST_ENDPOINT",
        "PROJECT_NAME",
        "SECRETS_DIR",
    ):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture(autouse=True)
def hermetic_home(tmp_path_factory, monkeypatch):
    """No test reads the developer's own config: a saved login there sends its key to a real host."""
    _isolate_home(tmp_path_factory.mktemp("home"), monkeypatch)


@pytest.fixture
def tmp_home(tmp_path, monkeypatch):
    """Redirect HOME and env vars so config operations are hermetic."""
    _isolate_home(tmp_path, monkeypatch)
    return tmp_path


@pytest.fixture
def authed_config(tmp_home):
    """Persist a valid-looking config so ``session.require_auth`` passes."""
    config.save(
        config.HopsConfig(
            host="https://c.app.hopsworks.ai",
            api_key="AAA.BBB",
            project="demo",
        )
    )
    return config.load()


@pytest.fixture
def mock_project(authed_config):
    """Yield a fake ``Project`` wired into ``session.get_project``.

    Tests can reach into the returned mock to set return values on feature
    store, job api, model registry, and model serving before invoking the
    CLI with ``CliRunner``.
    """
    project = mock.MagicMock(name="Project")
    project.name = "demo"
    project.backing_name = "demo"
    project.id = 119

    fs = mock.MagicMock(name="FeatureStore")
    fs.id = 67
    fs.name = "demo_featurestore"
    project.get_feature_store.return_value = fs

    # The CLI resolves an omitted version through the list of a name's versions, so
    # a test that shapes the single-version getter gets the same object, or error,
    # there. A listing without a name keeps the list's own return value.
    def versions_of(getter):
        def listed(name=None, *args, **kwargs):
            if name is None:
                return mock.DEFAULT
            return [item for item in [getter(name)] if item is not None]

        return listed

    fs._get_feature_group_in_store.side_effect = lambda name, version: (
        fs.get_feature_group(name, version=version)
    )
    fs.get_feature_groups.side_effect = versions_of(fs.get_feature_group)
    fs.get_feature_views.side_effect = versions_of(fs.get_feature_view)

    with (
        mock.patch.object(session, "get_project", return_value=project),
        mock.patch.object(session, "get_feature_store", return_value=fs),
        mock.patch.object(
            session,
            "get_model_serving",
            side_effect=lambda ctx: project.get_model_serving(),
        ),
        # A logged-in session has a client; these tests have none, and run as
        # if inside the cluster unless a test says otherwise.
        mock.patch("hopsworks_common.client._is_external", return_value=False),
        # No feature store is shared with the project.
        mock.patch(
            "hsfs.core.feature_store_api.FeatureStoreApi._get_all", return_value=[]
        ),
    ):
        yield project


@pytest.fixture
def fs(mock_project):
    """The feature store of `mock_project`."""
    return mock_project.get_feature_store.return_value
