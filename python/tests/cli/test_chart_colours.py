"""The hops-design chart colours meet the rules hops-design states for them.

Every chart colour reaches 3:1 on its background (WCAG 2.2, SC 1.4.11), and each pair differs
by OKLab deltaE 8 or more (x100 scale) in normal, protan and deutan vision, simulated with the
severity 1.0 matrices of Machado, Oliveira, Fernandes (IEEE TVCG 15(6), 2009). The skeleton's
app.css and the hops-design table hold the same values, and chart-theme.js reads them from CSS.
Every app theme (static/themes/) passes the checks hops-design references/themes.md states.
"""

from __future__ import annotations

import itertools
import json
import re
import subprocess
from pathlib import Path

import pytest


SKILLS = Path(__file__).resolve().parents[2] / "hopsworks" / "skills" / "dashboards"
THEME = (
    SKILLS / "hops-app" / "references" / "app_skeleton" / "static" / "chart-theme.js"
)
CSS = SKILLS / "hops-app" / "references" / "app_skeleton" / "static" / "app.css"
DESIGN = SKILLS / "hops-design" / "SKILL.md"

CVD = {
    "normal": None,
    "protan": [
        [0.152286, 1.052583, -0.204868],
        [0.114503, 0.786281, 0.099216],
        [-0.003882, -0.048116, 1.051998],
    ],
    "deutan": [
        [0.367322, 0.860646, -0.227968],
        [0.280085, 0.672501, 0.047413],
        [-0.011820, 0.042940, 0.968881],
    ],
}


def _linear(hex_colour: str) -> list[float]:
    out = []
    for i in (1, 3, 5):
        c = int(hex_colour[i : i + 2], 16) / 255
        out.append(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
    return out


def _contrast(a: str, b: str) -> float:
    la, lb = (
        sum(w * c for w, c in zip((0.2126, 0.7152, 0.0722), _linear(x), strict=True))
        for x in (a, b)
    )
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def _oklab(rgb: list[float]) -> tuple[float, float, float]:
    r, g, b = rgb
    lms = (
        0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b,
        0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b,
        0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b,
    )
    lc, mc, sc = (x ** (1 / 3) for x in lms)
    return (
        0.2104542553 * lc + 0.7936177850 * mc - 0.0040720468 * sc,
        1.9779984951 * lc - 2.4285922050 * mc + 0.4505937099 * sc,
        0.0259040371 * lc + 0.7827717662 * mc - 0.8086757660 * sc,
    )


def _delta_e(a: str, b: str, matrix) -> float:
    def seen(hex_colour):
        rgb = _linear(hex_colour)
        if matrix is None:
            return _oklab(rgb)
        return _oklab(
            [
                min(1.0, max(0.0, sum(matrix[i][j] * rgb[j] for j in range(3))))
                for i in range(3)
            ]
        )

    return 100 * sum((x - y) ** 2 for x, y in zip(seen(a), seen(b), strict=True)) ** 0.5


def _design_table() -> dict[str, tuple[str, str]]:
    """Token name to (light, dark) from the hops-design "Chart colours" table."""
    rows = re.findall(
        r"^\| (chart [a-z0-9 ]+|danger) \| `(#[0-9a-f]{6})` \| `(#[0-9a-f]{6})` \|",
        DESIGN.read_text(),
        re.M,
    )
    return {name: (light, dark) for name, light, dark in rows}


def test_design_table_lists_every_chart_colour():
    assert set(_design_table()) == {
        "chart focus",
        "chart context",
        "chart series 1",
        "chart series 2",
        "danger",
    }


@pytest.mark.parametrize(
    ("column", "background"),
    [
        (0, "#ffffff"),
        (0, "#f5f5f5"),
        (1, "#171717"),
        (1, "#262626"),
        (1, "#0b0d10"),
        (1, "#14171b"),
        (1, "#1c2026"),
    ],
)
def test_chart_colours_reach_3_to_1(column, background):
    for name, values in _design_table().items():
        assert _contrast(values[column], background) >= 3.0, name


@pytest.mark.parametrize("column", [0, 1])
def test_chart_colour_pairs_stay_apart_in_colour_blind_vision(column):
    colours = {name: values[column] for name, values in _design_table().items()}
    for (a, ca), (b, cb) in itertools.combinations(colours.items(), 2):
        for vision, matrix in CVD.items():
            assert _delta_e(ca, cb, matrix) >= 8.0, f"{a} and {b} in {vision} vision"


def test_skeleton_uses_the_design_values():
    table = {name: light for name, (light, _) in _design_table().items()}
    theme = THEME.read_text()
    for var in (
        "--chart-focus",
        "--chart-context",
        "--chart-series-1",
        "--chart-series-2",
        "--danger",
    ):
        assert f'v("{var}")' in theme
    css = CSS.read_text()
    for var, name in [
        ("focus", "chart focus"),
        ("context", "chart context"),
        ("series-1", "chart series 1"),
        ("series-2", "chart series 2"),
    ]:
        assert f"--chart-{var}: {table[name]};" in css


def test_semantic_blueprint_uses_the_design_values():
    """The ecommerce_semantic blueprint draws its own charts; its colours are the design table's, and no palette is left."""
    table = {name: light for name, (light, _) in _design_table().items()}
    app = (
        SKILLS.parent
        / "data"
        / "hops-analytics"
        / "references"
        / "ecommerce_semantic"
        / "app"
        / "static"
        / "app.js"
    ).read_text()
    expected = (
        f'const CHART = {{ focus: "{table["chart focus"]}", context: "{table["chart context"]}", '
        f'series: ["{table["chart series 1"]}", "{table["chart series 2"]}"] }};'
    )
    assert expected in app
    assert "PALETTE" not in app


VENDOR = THEME.parent / "vendor" / "chart.umd.min.js"

# Loads the vendored Chart.js and the theme as a page does, then ticks one colour animation,
# which is what a hover on a bar or a point runs.
_HOVER = """
global.window = global; global.self = global;
window.matchMedia = () => ({ matches: %s, addEventListener() {} });
const tokens = JSON.parse(process.argv[3]);
global.document = { documentElement: {} };
window.getComputedStyle = () => ({ getPropertyValue: (name) => tokens[name] ?? "" });
const Chart = require(process.argv[1]);
window.Chart = Chart;
require(process.argv[2]);
const animations = new Chart.Animations({}, Chart.defaults.animations);
const cfg = animations._properties.get("backgroundColor");
const target = { backgroundColor: "#ff0000" };
const animation = new Chart.Animation(cfg, target, "backgroundColor", "#0000ff");
animation.tick(animation._start + 100);
console.log(JSON.stringify({ type: cfg.type, colour: target.backgroundColor }));
"""


def _hover(reduce_motion: bool) -> subprocess.CompletedProcess:
    script = _HOVER % ("true" if reduce_motion else "false")
    return subprocess.run(
        [
            "node",
            "-e",
            script,
            str(VENDOR),
            str(THEME),
            json.dumps(_root_tokens(CSS.read_text())),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize("reduce_motion", [False, True])
def test_a_colour_animation_runs_under_the_theme(reduce_motion):
    done = _hover(reduce_motion)

    assert done.returncode == 0, done.stderr[-400:]
    assert "#ff0000" not in done.stdout
    # With motion on, the colour is interpolated, which needs the animation's type.
    assert ('"type":"color"' in done.stdout) is not reduce_motion


THEMES = sorted((THEME.parent / "themes").glob("*.css"))


def _block(css: str, selector: str) -> str:
    start = css.index(selector + " {") + len(selector) + 2
    return css[start : css.index("}", start)]


def _vars(block: str) -> dict[str, str]:
    return dict(re.findall(r"(--[a-z0-9-]+):\s*([^;]+);", block))


def _root_tokens(css: str) -> dict[str, str]:
    return _vars(_block(css, ":root"))


def test_there_are_five_themes():
    assert [t.stem for t in THEMES] == [
        "editorial-serif",
        "manrope-soft",
        "plex-instrument",
        "warm-stone",
        "warm-terminal",
    ]


@pytest.mark.parametrize("theme", THEMES, ids=lambda t: t.stem)
def test_a_theme_passes_its_checks_in_both_modes(theme):
    css = theme.read_text()
    dark = _vars(_block(css, ':root[data-theme="dark"]'))
    assert dark == _vars(_block(css, ':root:not([data-theme="light"])')), (
        "the two dark blocks differ"
    )
    for mode, t in (("light", _root_tokens(css)), ("dark", dark)):
        grounds = [t["--bg"], t["--tint"], t["--paper"]]
        for ground in grounds:
            assert _contrast(t["--text"], ground) >= 4.5, (mode, "text", ground)
            assert _contrast(t["--muted"], ground) >= 4.5, (mode, "muted", ground)
            for mark in (
                "--chart-focus",
                "--chart-context",
                "--chart-series-1",
                "--chart-series-2",
                "--danger",
            ):
                assert _contrast(t[mark], ground) >= 3.0, (mode, mark, ground)
        for ground in grounds[:2]:
            assert _contrast(t["--danger"], ground) >= 4.5, (
                mode,
                "danger text",
                ground,
            )
        assert _contrast(t["--on-accent"], t["--accent"]) >= 4.5, (mode, "button label")
        pairs = [
            ("--chart-focus", "--chart-context"),
            ("--chart-series-1", "--chart-series-2"),
            ("--chart-focus", "--danger"),
            ("--chart-context", "--danger"),
        ]
        for a, b in pairs:
            for vision, matrix in CVD.items():
                assert _delta_e(t[a], t[b], matrix) >= 8.0, (mode, a, b, vision)


@pytest.mark.parametrize("theme", THEMES, ids=lambda t: t.stem)
def test_a_theme_ships_its_fonts(theme):
    css = theme.read_text()
    for font in re.findall(r'url\("fonts/([^"]+)"\)', css):
        path = theme.parent / "fonts" / font
        assert path.read_bytes()[:4] == b"wOF2", font


def _luminance(colour: str) -> float:
    return sum(
        w * c for w, c in zip((0.2126, 0.7152, 0.0722), _linear(colour), strict=True)
    )


@pytest.mark.parametrize("theme", THEMES, ids=lambda t: t.stem)
def test_the_paper_sits_above_its_stage_in_dark(theme):
    # hops-design: the output object is one step above the stage in dark, never sunk into it.
    dark = _vars(_block(theme.read_text(), ':root[data-theme="dark"]'))
    assert _luminance(dark["--paper"]) > _luminance(dark["--tint"])


def _mix(a: str, b: str) -> str:
    # app.css's zebra: color-mix(in srgb, var(--tint) 50%, transparent) over the page.
    pa, pb = (
        (int(a[i : i + 2], 16) for i in (1, 3, 5)),
        (int(b[i : i + 2], 16) for i in (1, 3, 5)),
    )
    return "#" + "".join(
        f"{round((x + y) / 2):02x}" for x, y in zip(pa, pb, strict=True)
    )


@pytest.mark.parametrize("theme", THEMES, ids=lambda t: t.stem)
def test_text_holds_on_the_table_zebra(theme):
    css = theme.read_text()
    for mode, t in (
        ("light", _root_tokens(css)),
        ("dark", _vars(_block(css, ':root[data-theme="dark"]'))),
    ):
        zebra = _mix(t["--tint"], t["--bg"])
        assert _contrast(t["--text"], zebra) >= 4.5, (mode, "text")
        assert _contrast(t["--muted"], zebra) >= 4.5, (mode, "muted")


# Loads Chart.js and the theme, then runs the theme's update hook on a line chart that asked for curves.
_LINES = """
global.window = global; global.self = global;
window.matchMedia = () => ({ matches: false, addEventListener() {} });
const tokens = JSON.parse(process.argv[3]);
global.document = { documentElement: {} };
window.getComputedStyle = () => ({ getPropertyValue: (name) => tokens[name] ?? "" });
const Chart = require(process.argv[1]);
window.Chart = Chart;
require(process.argv[2]);
const chart = { config: { type: "bar", data: { datasets: [
  { type: "line", tension: 0.4 }, { type: "line", cubicInterpolationMode: "monotone" }, { tension: 0.4 },
] } } };
Chart.registry.plugins.get("hopsStraight").beforeUpdate(chart);
const line = Chart.defaults.elements.line;
console.log(JSON.stringify({ defaults: [line.tension, line.cubicInterpolationMode],
  datasets: chart.config.data.datasets.map((d) => [d.tension, d.cubicInterpolationMode ?? null]) }));
"""


def test_a_line_is_drawn_straight_between_its_points():
    """hops-design: a line is never a curve; a dataset that asks for one is drawn straight."""
    done = subprocess.run(
        ["node", "-e", _LINES, str(VENDOR), str(THEME), json.dumps(_root_tokens(CSS.read_text()))],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-400:]
    assert json.loads(done.stdout) == {
        "defaults": [0, "default"],
        "datasets": [[0, "default"], [0, "default"], [0.4, None]],
    }


# Loads Chart.js and the theme, then runs the label plugin's draw on a chart given as argv[4]:
# the canvas records each label drawn, and measures text at 6px a character.
_LABELS = """
global.window = global; global.self = global;
window.matchMedia = () => ({ matches: false, addEventListener() {} });
const tokens = JSON.parse(process.argv[3]);
global.document = { documentElement: {} };
window.getComputedStyle = () => ({ getPropertyValue: (name) => tokens[name] ?? "" });
const Chart = require(process.argv[1]);
window.Chart = Chart;
require(process.argv[2]);
const spec = JSON.parse(process.argv[4]);
const drawn = [];
const ctx = { save() {}, restore() {}, measureText: (t) => ({ width: 6 * t.length }),
  fillText: (text, x, y) => drawn.push(text) };
const chart = {
  ctx, options: { indexAxis: spec.indexAxis, plugins: {} },
  data: { datasets: spec.datasets.map((d) => ({ data: d.data })) },
  getDatasetMeta: (i) => ({ type: "bar", hidden: false, vScale: { options: { stacked: spec.stacked } },
    data: spec.datasets[i].bars }),
};
Chart.registry.plugins.get("hopsLabels").afterDatasetsDraw(chart, {}, {});
console.log(JSON.stringify(drawn));
"""


def _labels(spec: dict) -> list[str]:
    done = subprocess.run(
        [
            "node",
            "-e",
            _LABELS,
            str(VENDOR),
            str(THEME),
            json.dumps(_root_tokens(CSS.read_text())),
            json.dumps(spec),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-400:]
    return json.loads(done.stdout)


def test_bar_labels_that_would_collide_keep_the_larger_value():
    """hops-design Direct labels: labels 18px apart, the less important one dropped."""
    # Two bars 12px apart with their ends 4px apart: their labels overlap; the third is clear.
    spec = {
        "stacked": False,
        "datasets": [
            {
                "data": [120, 130, 40],
                "bars": [
                    {"x": 100, "y": 54},
                    {"x": 112, "y": 50},
                    {"x": 300, "y": 150},
                ],
            }
        ],
    }
    assert _labels(spec) == ["130", "40"]


def test_bar_labels_far_apart_are_all_drawn():
    spec = {
        "stacked": False,
        "datasets": [
            {
                "data": [5, 7, 9],
                "bars": [{"x": 50, "y": 90}, {"x": 150, "y": 80}, {"x": 250, "y": 70}],
            }
        ],
    }
    assert sorted(_labels(spec)) == ["5", "7", "9"]


def test_stacked_segments_carry_no_value_label():
    """hops-design Direct labels: a stacked segment's end is not its value."""
    spec = {
        "stacked": True,
        "datasets": [
            {"data": [5, 7], "bars": [{"x": 50, "y": 90}, {"x": 150, "y": 80}]},
            {"data": [3, 4], "bars": [{"x": 50, "y": 60}, {"x": 150, "y": 40}]},
        ],
    }
    assert _labels(spec) == []


def test_a_requested_stack_takes_the_four_checked_tokens_and_folds_the_rest():
    # r73 sim: a user asked for a stack of five categories and the skill named no colours for it.
    text = " ".join(DESIGN.read_text(encoding="utf-8").split())
    assert (
        "up to four take `chart series 1`, `chart series 2`, `chart focus` and `chart context`"
        in text
    )
    assert "the rest are one `Other` in `chart context`" in text
