"""hops-design states the layout rules the app builder follows."""

from __future__ import annotations

from pathlib import Path


DESIGN = " ".join(
    (
        Path(__file__).resolve().parents[2]
        / "hopsworks"
        / "skills"
        / "dashboards"
        / "hops-design"
        / "SKILL.md"
    )
    .read_text(encoding="utf-8")
    .split()
)


def test_one_filled_accent_button_per_view_and_every_other_button_secondary():
    assert "one filled accent button per view, its primary action; every other button in that view is secondary" in DESIGN


def test_everything_aligns_on_one_grid_and_one_scale():
    assert "**Everything aligns (Contrast, Repetition, Alignment, Proximity).**" in DESIGN
    assert "Widths, heights and gaps come from one scale" in DESIGN
    assert "inner padding too, the same on matching sides" in DESIGN
    assert "Siblings in a row share their top and bottom edges" in DESIGN
