"""hops-app scripts/app_image.py: the slot in a page, and the run without an image source."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest


APP = (
    Path(__file__).resolve().parents[2]
    / "hopsworks"
    / "skills"
    / "dashboards"
    / "hops-app"
)
SCRIPT = APP / "scripts" / "app_image.py"
SLOT_PAGE = (
    '<main><div class="stage" id="stage"><figure class="sheet"></figure></div></main>\n'
    '<footer class="foot"><span class="made">Made in Hopsable</span>'
    '<span class="credit" id="credit" hidden></span></footer>\n'
)


def _module():
    spec = importlib.util.spec_from_file_location("app_image", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_page_slot_takes_the_photo_and_its_credit(tmp_path):
    page = tmp_path / "index.html"
    page.write_text(SLOT_PAGE)
    hit = {"pageURL": "https://pixabay.com/photos/a-b-1/", "user": "<Ann & Bo>"}
    app_image = _module()
    app_image.place(page, hit)
    once = page.read_text()
    assert '<div class="stage photo" id="stage">' in once
    assert ">&lt;Ann &amp; Bo&gt;</a>, Pixabay</span>" in once
    assert 'id="credit" hidden' not in once
    # A second run replaces the photo and its credit in place.
    app_image.place(page, {**hit, "user": "Cy"})
    twice = page.read_text()
    assert twice.count('id="stage"') == 1 and twice.count('id="credit"') == 1
    assert ">Cy</a>, Pixabay" in twice and "Ann" not in twice


def test_no_key_leaves_the_app_unchanged(tmp_path):
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text(SLOT_PAGE)
    before = (static / "index.html").read_text()
    env = {k: v for k, v in os.environ.items() if k != "PIXABAY_API_KEY"}
    done = subprocess.run(
        [sys.executable, str(SCRIPT), "vineyard rows", str(static)],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert done.returncode == 3, done.stderr
    assert "PIXABAY_API_KEY" in done.stderr
    assert (static / "index.html").read_text() == before
    assert not (static / "img").exists()


def test_a_page_without_the_slot_is_refused(tmp_path):
    page = tmp_path / "index.html"
    page.write_text("<main><section></section></main>\n")
    before = page.read_text()
    with pytest.raises(SystemExit) as stop:
        _module().place(
            page, {"pageURL": "https://pixabay.com/photos/a-1/", "user": "A"}
        )
    assert stop.value.code == 5
    assert page.read_text() == before


@pytest.mark.parametrize(
    "hit",
    [
        {
            "pageURL": "javascript:alert(1)",
            "largeImageURL": "https://cdn.pixabay.com/a.jpg",
        },
        {
            "pageURL": "https://pixabay.com.evil.test/a/",
            "largeImageURL": "https://cdn.pixabay.com/a.jpg",
        },
        {
            "pageURL": "https://pixabay.com/photos/a-1/",
            "largeImageURL": "http://cdn.pixabay.com/a.jpg",
        },
        {"pageURL": "https://pixabay.com/photos/a-1/"},
    ],
)
def test_an_answer_outside_pixabay_https_is_refused(hit):
    with pytest.raises(SystemExit) as stop:
        _module().checked(hit)
    assert stop.value.code == 5


def test_a_pixabay_answer_passes():
    hit = {
        "pageURL": "https://pixabay.com/photos/a-1/",
        "largeImageURL": "https://pixabay.com/get/a.jpg",
    }
    assert _module().checked(hit) == hit
