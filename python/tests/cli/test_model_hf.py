"""CliRunner tests: ``hops model search`` and ``hops model import`` against a local HTTP server.

The server answers with JSON trimmed from the real Hub's answers for prithivMLmods/Hand-Gesture-19
(tests/cli/fixtures/hf/). Only the SDK's ``hf_download`` is the project mock.
"""

from __future__ import annotations

import copy
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import pytest
from click.testing import CliRunner
from hopsworks.cli import output
from hopsworks.cli.main import cli


FIXTURES = Path(__file__).parent / "fixtures" / "hf"
REPO = "prithivMLmods/Hand-Gesture-19"
SHA = "329aaef814210915933998b7c2ffcd02f08e1b0d"


def _fixture(name: str):
    return json.loads((FIXTURES / name).read_text())


class Hub:
    """A local Hub: ``routes`` maps a request path (query included) to (status, JSON body)."""

    def __init__(self):
        self.routes: dict[str, tuple[int, object]] = {}
        self.requests: list[str] = []
        self.headers: list[dict[str, str]] = []
        self.hang = threading.Event()
        self.hanging = False
        hub = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                hub.requests.append(self.path)
                hub.headers.append(dict(self.headers))
                if hub.hanging:
                    hub.hang.wait(5)
                    return
                status, body = hub.routes.get(self.path, (404, {}))
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def serve_repo(self, model: dict, query: str | None = None) -> None:
        self.routes[f"/api/models/{REPO}?blobs=true"] = (200, model)
        self.routes[f"/{REPO}/resolve/main/config.json"] = (
            200,
            _fixture("config_Hand-Gesture-19.json"),
        )
        if query:
            self.routes[f"/api/models?{query}"] = (
                200,
                _fixture("search_hand_gesture.json"),
            )

    def close(self):
        self.hang.set()
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def hub(monkeypatch):
    monkeypatch.setattr(output, "JSON_MODE", False)
    h = Hub()
    monkeypatch.setenv("HOPS_HF_ENDPOINT", h.url)
    yield h
    h.close()


def _run(*args):
    return CliRunner().invoke(cli, ["model", *args])


def _with_files(extra: dict[str, int], drop: tuple[str, ...] = ()) -> dict:
    model = copy.deepcopy(_fixture("model_Hand-Gesture-19.json"))
    model["siblings"] = [s for s in model["siblings"] if s["rfilename"] not in drop]
    model["siblings"] += [{"rfilename": n, "size": size} for n, size in extra.items()]
    return model


SEARCH = "search=hand+gesture&sort=downloads&limit=5"


def test_search_prints_the_table(hub):
    hub.serve_repo(_fixture("model_Hand-Gesture-19.json"), SEARCH)
    result = _run("search", "hand", "gesture")
    assert result.exit_code == 0, result.output
    header, _, row = result.stdout.splitlines()[:3]
    assert header.split() == ["ID", "DOWNLOADS", "LICENSE", "SIZE_MB", "TASK", "LABELS"]
    assert row.split()[:5] == [
        REPO,
        "2717",
        "apache-2.0",
        "371.6",
        "image-classification",
    ]
    assert "call, dislike, fist, four, like, mute, no_gesture, ok" in row
    assert "one" not in row.split("ok")[1].split(",")[0]  # only the first 8 labels
    assert all("authorization" not in {k.lower() for k in h} for h in hub.headers)


def test_search_json_and_task(hub):
    hub.serve_repo(
        _fixture("model_Hand-Gesture-19.json"),
        "search=hand+gesture&pipeline_tag=image-classification&sort=downloads&limit=3",
    )
    result = _run(
        "--json",
        "search",
        "hand",
        "gesture",
        "--task",
        "image-classification",
        "--limit",
        "3",
    )
    assert result.exit_code == 0, result.output
    rows = json.loads(result.stdout)
    assert rows == [
        {
            "ID": REPO,
            "DOWNLOADS": 2717,
            "LICENSE": "apache-2.0",
            "SIZE_MB": 371.6,
            "TASK": "image-classification",
            "LABELS": "call, dislike, fist, four, like, mute, no_gesture, ok",
        }
    ]


def test_search_limit_is_capped_at_twenty(hub):
    result = _run("search", "x", "--limit", "21")
    assert result.exit_code == 2
    assert hub.requests == []


def test_search_license_falls_back_to_the_tag_and_labels_to_a_dash(hub):
    model = _fixture("model_Hand-Gesture-19.json")
    model["cardData"].pop("license")
    hub.serve_repo(model, SEARCH)
    del hub.routes[f"/{REPO}/resolve/main/config.json"]
    result = _run("--json", "search", "hand", "gesture")
    row = json.loads(result.stdout)[0]
    assert (row["LICENSE"], row["LABELS"]) == ("apache-2.0", "-")


def test_search_429_exits_zero_with_an_empty_table(hub):
    hub.routes[f"/api/models?{SEARCH}"] = (429, {"error": "rate limited"})
    result = _run("search", "hand", "gesture")
    assert result.exit_code == 0
    assert (
        result.stderr.strip()
        == "No result: the Hugging Face Hub did not answer (HTTP 429)."
    )
    assert [line.split() for line in result.stdout.splitlines()][0][0] == "ID"
    assert len(result.stdout.splitlines()) == 2  # header and rule, no row


def test_search_429_on_a_detail_call_gives_no_result_too(hub):
    hub.serve_repo(_fixture("model_Hand-Gesture-19.json"), SEARCH)
    hub.routes[f"/api/models/{REPO}?blobs=true"] = (429, {})
    result = _run("--json", "search", "hand", "gesture")
    assert result.exit_code == 0
    assert json.loads(result.stdout) == []
    assert "No result: the Hugging Face Hub did not answer (HTTP 429)." in result.stderr


def test_search_timeout_behaves_the_same(hub, monkeypatch):
    monkeypatch.setenv("HOPS_HF_TIMEOUT", "0.3")
    hub.hanging = True
    result = _run("--json", "search", "hand", "gesture")
    assert result.exit_code == 0
    assert json.loads(result.stdout) == []
    assert result.stderr.startswith("No result: the Hugging Face Hub did not answer (")
    assert hub.requests == [f"/api/models?{SEARCH}"]


def _import(hub, model, *args):
    hub.serve_repo(model)
    registered = mock.MagicMock(
        version=1, framework="PYTHON", description=f"from {REPO} at {SHA}"
    )
    registered.name = "Hand_Gesture_19"
    with mock.patch("hopsworks.cli.session.get_project") as get_project:
        mr = get_project.return_value.get_model_registry.return_value
        mr.hf_download.return_value = registered
        result = _run("--json", "import", REPO, *args)
    return result, mr.hf_download


def test_import_skips_checkpoints_and_unlisted_files(hub):
    result, hf_download = _import(hub, _fixture("model_Hand-Gesture-19.json"))
    assert result.exit_code == 0, result.output
    hf_download.assert_called_once_with(
        REPO,
        selected_filenames=[
            "README.md",
            "config.json",
            "model.safetensors",
            "preprocessor_config.json",
        ],
        revision=None,
        poll_interval=2,
    )
    out = json.loads(result.stdout)[0]
    assert (out["NAME"], out["VERSION"], out["FRAMEWORK"], out["REVISION"]) == (
        "Hand_Gesture_19",
        1,
        "PYTHON",
        SHA,
    )
    assert out["SIZE_MB"] == 371.6
    assert out["SECONDS"] >= 0


def test_import_takes_safetensors_over_bin_and_passes_the_revision(hub):
    model = _with_files(
        {
            "pytorch_model.bin": 5,
            "pytorch_model-00001-of-2.bin": 5,
            "tokenizer.json": 7,
            "vocab.txt": 3,
        }
    )
    result, hf_download = _import(hub, model, "--revision", "abc123")
    assert result.exit_code == 0, result.output
    kwargs = hf_download.call_args.kwargs
    assert kwargs["selected_filenames"] == [
        "README.md",
        "config.json",
        "model.safetensors",
        "preprocessor_config.json",
        "tokenizer.json",
        "vocab.txt",
    ]
    assert kwargs["revision"] == "abc123"


def test_import_falls_back_to_bin_when_there_is_no_safetensors(hub):
    model = _with_files({"pytorch_model.bin": 5}, drop=("model.safetensors",))
    result, hf_download = _import(hub, model)
    assert result.exit_code == 0, result.output
    assert "pytorch_model.bin" in hf_download.call_args.kwargs["selected_filenames"]
    assert not any(
        "safetensors" in f for f in hf_download.call_args.kwargs["selected_filenames"]
    )


def test_import_refuses_over_max_mb(hub):
    result, hf_download = _import(
        hub, _fixture("model_Hand-Gesture-19.json"), "--max-mb", "100"
    )
    assert result.exit_code == 1
    assert "over --max-mb 100" in result.stderr
    hf_download.assert_not_called()


def test_import_file_bypasses_the_cap(hub):
    result, hf_download = _import(
        hub,
        _fixture("model_Hand-Gesture-19.json"),
        "--max-mb",
        "1",
        "--file",
        "config.json",
        "--file",
        "model.safetensors",
    )
    assert result.exit_code == 0, result.output
    assert hf_download.call_args.kwargs["selected_filenames"] == [
        "config.json",
        "model.safetensors",
    ]


def test_import_refuses_a_repo_without_root_weights(hub):
    model = _with_files({}, drop=("model.safetensors",))
    result, hf_download = _import(hub, model)
    assert result.exit_code == 1
    assert "No weight file at the root" in result.stderr
    hf_download.assert_not_called()
