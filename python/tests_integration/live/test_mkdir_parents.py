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
r"""Live check: mkdir and upload create the missing parent directories.

Not part of the unit suite (`pytest tests`). Run from the python directory:

    HOPSWORKS_LIVE_HOST=<host or url> HOPSWORKS_LIVE_KEY_FILE=<file holding the API key> \
        HOPSWORKS_LIVE_PROJECT=<project name> HOPSWORKS_LIVE_PROJECT_ID=<project id> \
        pytest tests_integration/live/test_mkdir_parents.py

The backend creates one directory level per request and answers 422, error 120001, when the parent is
missing. The test refuses a root that already exists, works under Resources/hopsable_test_<time>,
removes that root and checks it is gone. A missing environment variable or an unreachable cluster fails
the run: there is no skip.
"""

import os
import time
import urllib.parse

import hopsworks
import pytest


def _required_env(name):
    value = os.environ.get(name)
    if not value:
        pytest.fail(
            f"{name} is not set: the live lane needs it, see the module docstring."
        )
    return value


@pytest.fixture(scope="module")
def project():
    host_value = _required_env("HOPSWORKS_LIVE_HOST").strip()
    host = urllib.parse.urlparse(host_value).hostname or host_value
    project_name = _required_env("HOPSWORKS_LIVE_PROJECT")
    project_id = int(_required_env("HOPSWORKS_LIVE_PROJECT_ID"))
    selected = hopsworks.login(
        host=host,
        port=443,
        project=project_name,
        api_key_file=_required_env("HOPSWORKS_LIVE_KEY_FILE"),
        hostname_verification=False,
        engine="python",
    )
    try:
        assert selected.id == project_id, (
            f"project {project_name} is id {selected.id}, not {project_id}"
        )
        yield selected
    finally:
        hopsworks.logout()


@pytest.fixture
def root(project):
    ds = project.get_dataset_api()
    path = f"Resources/hopsable_test_{int(time.time() * 1000)}"
    assert not ds.exists(path), f"{path} already exists"
    yield ds, path
    if ds.exists(path):
        ds.remove(path)
    assert not ds.exists(path), f"{path} was not removed"


def test_mkdir_creates_missing_parents(root):
    ds, path = root
    nested = f"{path}/a/b/c"
    created = ds.mkdir(nested)
    assert created.endswith(nested), created
    for level in (path, f"{path}/a", f"{path}/a/b", nested):
        assert ds.exists(level), f"{level} was not created"


def test_upload_creates_missing_destination(root, tmp_path):
    # Guards upload's own destination create, which the same mkdir now serves.
    ds, path = root
    local = tmp_path / "bm25.json"
    local.write_text('{"k1": 0.9}')
    destination = f"{path}/index/bm25"
    uploaded = ds.upload(str(local), destination)
    assert uploaded.endswith(f"{destination}/bm25.json"), uploaded
    assert ds.exists(f"{destination}/bm25.json")


def test_mkdir_of_an_existing_directory_still_fails(root):
    ds, path = root
    ds.mkdir(path)
    with pytest.raises(Exception, match="already exists"):
        ds.mkdir(path)
