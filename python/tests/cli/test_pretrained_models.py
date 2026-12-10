"""hops-app's pretrained.md fetches the model file of every MediaPipe task it offers."""

from __future__ import annotations

import re
from pathlib import Path


PRETRAINED = (
    Path(__file__).resolve().parents[2]
    / "hopsworks"
    / "skills"
    / "dashboards"
    / "hops-app"
    / "references"
    / "pretrained.md"
).read_text(encoding="utf-8")


def _vendor_block() -> str:
    section = PRETRAINED.split("## Vendor MediaPipe", 1)[1]
    return section.split("```bash", 1)[1].split("```", 1)[0]


def test_every_mediapipe_model_in_the_table_is_fetched_by_the_vendor_snippet():
    paths = re.findall(r"\| same \| `([^`]+)`|\| `@mediapipe/[^|]+\| `([^`]+)`", PRETRAINED)
    paths = [a or b for a, b in paths]
    assert "gesture_recognizer/gesture_recognizer/float16/1/gesture_recognizer.task" in paths
    block = _vendor_block()
    for path in paths:
        name = path.rsplit("/", 1)[1]
        assert f"-o models/{name} $M/{path}" in block, path
    assert "M=https://storage.googleapis.com/mediapipe-models" in block


def test_each_task_in_the_code_loads_its_own_model_file():
    loads = re.findall(
        r"(\w+)\.createFromOptions\(files, \{\s*baseOptions: \{ modelAssetPath: new URL\(\"\./models/([\w.]+)\"",
        PRETRAINED,
    )
    assert dict(loads) == {
        "HandLandmarker": "hand_landmarker.task",
        "GestureRecognizer": "gesture_recognizer.task",
    }
    for _, name in loads:
        assert f"-o models/{name} " in _vendor_block()
