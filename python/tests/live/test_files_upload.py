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
"""`hops files upload` destinations against a real project.

Uploads into a new folder under Resources, reads back what landed, and removes that folder by its
exact path. Runs only with HOPS_LIVE=1 and a cluster login in HOPSWORKS_HOST, HOPSWORKS_API_KEY
and HOPSWORKS_PROJECT.
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid

import pytest


pytestmark = pytest.mark.skipif(
    os.environ.get("HOPS_LIVE") != "1", reason="needs HOPS_LIVE=1 and a cluster login"
)


def _hops(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "hopsworks.cli", *args], capture_output=True, text=True
    )


def test_an_upload_lands_at_the_named_destination(tmp_path):
    import hopsworks

    api = hopsworks.login().get_dataset_api()
    folder = f"Resources/files_upload_{uuid.uuid4().hex[:8]}"
    print(f"test folder: {folder}")
    # Only a folder this run made is removed at the end.
    assert not api.exists(folder), f"{folder} already exists"
    src = tmp_path / "a.json"
    src.write_text('{"a": 1}')
    same = tmp_path / "same.json"
    same.write_text('{"s": 1}')
    try:
        renamed = _hops("files", "upload", str(src), f"{folder}/new/b.json")
        assert renamed.returncode == 0, renamed.stderr
        assert f"Uploaded to {folder}/new/b.json" in renamed.stdout + renamed.stderr
        assert not api._get(f"{folder}/new/b.json")["attributes"]["dir"]
        assert not api.exists(f"{folder}/new/b.json/a.json")

        kept = _hops("files", "upload", str(same), f"{folder}/other/same.json")
        assert kept.returncode == 0, kept.stderr
        assert not api._get(f"{folder}/other/same.json")["attributes"]["dir"]

        into = _hops("files", "upload", str(src), f"{folder}/dir")
        assert into.returncode == 0, into.stderr
        assert api._get(f"{folder}/dir")["attributes"]["dir"]
        assert not api._get(f"{folder}/dir/a.json")["attributes"]["dir"]

        replaced = _hops(
            "files", "upload", str(same), f"{folder}/new/b.json", "--overwrite"
        )
        assert replaced.returncode == 0, replaced.stderr
        assert int(api._get(f"{folder}/new/b.json")["attributes"]["size"]) == len(
            same.read_text()
        )
    finally:
        if api.exists(folder):
            api.remove(folder)
        assert not api.exists(folder), f"left behind: {folder}"
