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
"""Print, as one JSON line, the ontology app the environment running it ships.

`{"version": ..., "commit": ..., "embedding": ...}`: the installed `auto-ontology-server`'s version and the git commit pip recorded for it in `direct_url.json`, `null` for a package installed from a wheel or an archive; `{"version": null, "commit": null, ...}` when it is not installed.
`embedding` is the image's `HOPS_ONTOLOGY_EMBEDDING`, `hopsable` in Hopsable's image, which installs the pinned commit from an archive and so records no commit; `null` when unset.
The ontology factory's build runs it as a Python job in `python-feature-pipeline` before its first phase.
"""

import json
import os
from importlib import metadata


def installed() -> dict:
    try:
        found = metadata.distribution("auto-ontology-server")
    except metadata.PackageNotFoundError:
        return {"version": None, "commit": None, "embedding": _embedding()}
    origin = json.loads(found.read_text("direct_url.json") or "{}")
    return {
        "version": found.version,
        "commit": (origin.get("vcs_info") or {}).get("commit_id"),
        "embedding": _embedding(),
    }


def _embedding():
    return os.environ.get("HOPS_ONTOLOGY_EMBEDDING") or None


if __name__ == "__main__":
    print(json.dumps(installed()))
