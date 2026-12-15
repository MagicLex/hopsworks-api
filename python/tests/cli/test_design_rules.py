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


def test_professional_by_default_with_playful_only_on_request():
    assert "### Professional by default" in DESIGN
    assert "Every app is a real product for real work, never a toy." in DESIGN
    assert "Fast and efficient, yes; jolly or toy styling, no." in DESIGN
    assert "A playful look (emoji, large type, loud colour) is built only when the user asks for it" in DESIGN
    assert "**Icons, not emoji.** No emoji as an icon, bullet, status or decoration" in DESIGN
    assert "The display size is for one figure, a number." in DESIGN
    assert "A monospace face (the heading face of themes D and I) never sets a word at display size." in DESIGN
    assert "**A label and its value never touch.**" in DESIGN
    assert "An icon is a Lucide glyph (lucide.dev, ISC licence; the skeleton carries none)" in DESIGN
    assert "**Focus rings on keyboard focus only** (`:focus-visible`)" in DESIGN


def test_what_reads_as_amateur_list():
    assert "What reads as amateur, never in the default look:" in DESIGN
    for line in (
        "an emoji as an icon, or a large emoji above or beside a result;",
        "a word at display size, in any face;",
        'a number glued to its label ("Confidence64.7%");',
        "a focus ring or a glow on a control at rest;",
    ):
        assert line in DESIGN


def test_chart_research_moved_to_its_reference():
    research = (
        Path(__file__).resolve().parents[2]
        / "hopsworks/skills/dashboards/hops-design/references/chart-research.md"
    ).read_text(encoding="utf-8")
    assert "Cleveland and McGill" in research
    assert "[references/chart-research.md](references/chart-research.md)" in DESIGN
