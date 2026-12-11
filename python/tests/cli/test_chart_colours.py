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


# Loads Chart.js and the theme, then prepares a line over time with `hopsChart.timed` (what
# `draw` runs for a config with `time`) and reads its axis, ticks, numbers table and end label.
_TIMED = """
global.window = global; global.self = global;
window.matchMedia = () => ({ matches: false, addEventListener() {} });
const tokens = JSON.parse(process.argv[3]);
const cell = () => ({ textContent: "", className: "" });
const rows = [];
const row = () => { const cells = []; rows.push(cells); return { insertCell: () => { const c = cell(); cells.push(c); return c; } }; };
global.document = { documentElement: {}, createElement: (tag) => tag === "table"
  ? { createTHead: () => ({ insertRow: () => ({ append() {} }) }), createTBody: () => ({ insertRow: row }) }
  : cell() };
window.getComputedStyle = () => ({ getPropertyValue: (name) => tokens[name] ?? "" });
const Chart = require(process.argv[1]);
window.Chart = Chart;
require(process.argv[2]);
const spec = JSON.parse(process.argv[4]);
const config = { type: "line", time: spec.time, data: { datasets: [{ data: spec.points }] }, options: spec.options };
const drawn = hopsChart.timed(config);
const x = config.options.scales.x;
const ticks = spec.axes.map(([min, max, width]) => {
  const scale = { min: min ?? x.min, max: max ?? x.max, width };
  x.afterBuildTicks(scale);
  return scale.ticks.map((t) => x.ticks.callback.call(scale, t.value));
});
const dataset = config.data.datasets[0];
const chart = { hopsTime: drawn, data: config.data, options: { plugins: {} }, ctx: { save() {}, restore() {},
  measureText: (t) => ({ width: 6 * t.length }), fillText: (text) => labels.push(text) },
  getDatasetMeta: () => ({ type: "line", hidden: false, data: dataset.data.map(() => ({ x: 10, y: 10 })) }) };
const labels = [];
Chart.registry.plugins.get("hopsLabels").afterDatasetsDraw(chart, {}, {});
hopsChart.table(chart, "Time");
console.log(JSON.stringify({ drawn, data: dataset.data, type: x.type, min: x.min, max: x.max, ticks, labels,
  radius: dataset.data.map((_p, dataIndex) => dataset.pointRadius({ dataset, dataIndex })),
  rows: rows.map((cells) => cells.map((c) => c.textContent)),
  title: config.options.plugins.tooltip.callbacks.title([{ parsed: { x: x.max } }]),
  kept: [x.grid, x.ticks.maxTicksLimit ?? null, config.options.scales.y ?? null] }));
"""

# 2026-12-11 22:44:34 UTC, the last tick of the prod chart this was found on.
_T = 1797029074000


def _timed(spec: dict) -> dict:
    done = subprocess.run(
        [
            "node",
            "-e",
            _TIMED,
            str(VENDOR),
            str(THEME),
            json.dumps(_root_tokens(CSS.read_text())),
            json.dumps({"axes": [], "options": None, **spec}),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-600:]
    return json.loads(done.stdout)


def test_a_line_over_time_sits_on_an_axis_scaled_by_time_and_breaks_at_a_gap():
    """hops-design Time: one stale point six minutes back, then uneven ticks, given newest first."""
    ticks = [{"x": _T - s * 1000 - (s % 3) * 137, "y": 46790 - s} for s in range(4)]
    stale = {"x": _T - 362000, "y": 46727.8}
    out = _timed(
        {
            "time": {"window": 900000, "gap": 5000, "utc": True},
            "points": [*ticks, stale],
            "axes": [[_T - 362000, _T, 900], [_T - 60000, _T, 900], [_T - 60000, _T, 300]],
        }
    )

    xs = [p["x"] for p in out["data"]]
    assert xs == sorted(xs)
    assert out["type"] == "linear"
    assert (out["min"], out["max"]) == (_T - 362000, _T)
    # The line is not drawn from the stale point to the next one: a null point sits between them.
    assert out["data"][0] == stale
    assert out["data"][1]["y"] is None
    assert stale["x"] < out["data"][1]["x"] < out["data"][2]["x"]
    assert [p["y"] for p in out["data"][2:]] == [46787, 46788, 46789, 46790]
    # The stale point has a break on both sides of it: a dot, and no dot on the line's points.
    assert out["radius"] == [2, 0, 0, 0, 0, 0]
    assert out["drawn"] == {
        "from": _T - 362000,
        "to": _T,
        "first": stale,
        "last": ticks[0],
        "utc": True,
        "stamp": {"hour": "2-digit", "minute": "2-digit", "second": "2-digit"},
        "years": False,
    }
    # Ticks at round clock times, fewer on a narrow chart, seconds only below a minute's step.
    assert out["ticks"] == [
        ["22:39", "22:40", "22:41", "22:42", "22:43", "22:44"],
        ["22:43:40", "22:43:50", "22:44:00", "22:44:10", "22:44:20", "22:44:30"],
        ["22:43:45", "22:44:00", "22:44:15", "22:44:30"],
    ]
    # The end label and the numbers table read a point's value, one row per time, the gap none.
    assert out["labels"] == ["46,790"]
    assert [r[1] for r in out["rows"]] == ["46,727.8", "46,787", "46,788", "46,789", "46,790"]
    assert out["rows"][0][0] == "22:38:32"
    assert out["title"].endswith("22:44:34")


def test_a_line_over_time_keeps_its_window_and_finds_its_own_gap():
    # One point a second for 20 s, a silence of 60 s, then 5 more; the first 10 are past the window.
    early = [{"x": _T - 85000 + s * 1000, "y": s} for s in range(20)]
    late = [{"x": _T - 4000 + s * 1000, "y": 50 + s} for s in range(5)]
    out = _timed({"time": {"window": 75000}, "points": [*early, *late]})

    assert out["drawn"]["from"] == _T - 75000
    assert out["drawn"]["first"] == early[10]
    assert out["drawn"]["last"] == late[-1]
    assert [p["y"] for p in out["data"]] == [*range(10, 20), None, *range(50, 55)]


def test_a_line_over_time_keeps_the_charts_own_options():
    out = _timed(
        {
            "time": True,
            "points": [{"x": _T, "y": 1}],
            "options": {
                "scales": {
                    "x": {"grid": {"display": True}, "ticks": {"maxTicksLimit": 4}},
                    "y": {"beginAtZero": False},
                }
            },
        }
    )

    assert out["kept"] == [{"display": True}, 4, {"beginAtZero": False}]
    # One point has no span: the axis still has a width, and the point is a dot.
    assert (out["min"], out["max"]) == (_T - 1000, _T)
    assert out["radius"] == [2]


def test_a_line_over_time_with_no_point_yet_is_still_on_the_time_axis():
    out = _timed({"time": True, "points": []})

    assert out["type"] == "linear"
    assert out["drawn"] == {
        "from": None,
        "to": None,
        "first": None,
        "last": None,
        "utc": False,
        "stamp": {},
        "years": False,
    }
    assert out["rows"] == []


_DAY = 86400000
_MIDNIGHT = 1797033600000  # 2026-12-12 00:00:00 UTC


def _back(count: int, step: int) -> list[dict]:
    return [{"x": _MIDNIGHT - (count - 1 - i) * step, "y": i} for i in range(count)]


def _month(i: int) -> int:
    # The first of the month i months after December 2021, UTC, in ms.
    import calendar

    return calendar.timegm((2021 + (11 + i) // 12, (11 + i) % 12 + 1, 1, 0, 0, 0)) * 1000


@pytest.mark.parametrize(
    ("points", "ticks", "last_row"),
    [
        # Five years of monthly points, two years of daily ones: the year is on every tick.
        (
            [{"x": _month(i), "y": i} for i in range(61)],
            ["2022", "2023", "2024", "2025", "2026"],
            "Dec 1, 2026",
        ),
        (_back(731, _DAY), ["Jan 2025", "Jul 2025", "Jan 2026", "Jul 2026"], "Dec 12, 2026"),
        # 45 days: weeks that restart on the first of the month.
        (_back(45, _DAY), ["Nov 1", "Nov 8", "Nov 15", "Nov 22", "Dec 1", "Dec 8"], "Dec 12"),
        # Two days of hourly points: a tick at midnight is its date, and the others carry theirs.
        (
            _back(49, 3600000),
            ["Dec 10", "Dec 10, 12:00", "Dec 11", "Dec 11, 12:00", "Dec 12"],
            "Dec 12, 00:00",
        ),
        (_back(20, _DAY), ["Nov 25", "Dec 1", "Dec 5", "Dec 9"], "Dec 12"),
    ],
    ids=["5 years monthly", "2 years daily", "45 days", "2 days hourly", "20 days"],
)
def test_a_line_over_days_or_years_names_the_part_that_changes(points, ticks, last_row):
    """Gate btc-chart-time-b9ea73db7 MED 1: no two ticks alike, three to six, the year past a year."""
    out = _timed({"time": {"utc": True}, "points": points, "axes": [[None, None, 900]]})

    assert out["ticks"] == [ticks]
    assert len(set(ticks)) == len(ticks)
    assert 3 <= len(ticks) <= 6
    # The numbers table and the tooltip tell every point from the next.
    stamps = [r[0] for r in out["rows"]]
    assert len(set(stamps)) == len(points)
    assert stamps[-1] == last_row == out["title"]


# Draws on one canvas several times through `hopsChart.draw`, with a stand-in for the Chart object
# that keeps the options of its first draw, as Chart.js does on a redraw in place; after each
# draw the tick labels at 900px and the tooltip title of the newest point are read.
_REDRAWS = """
global.window = global; global.self = global;
window.matchMedia = () => ({ matches: false, addEventListener() {} });
const tokens = JSON.parse(process.argv[3]);
global.document = { documentElement: {} };
window.getComputedStyle = () => ({ getPropertyValue: (name) => tokens[name] ?? "" });
const Real = require(process.argv[1]);
let made = 0;
function Kept(canvas, config) {
  made += 1;
  Object.assign(this, { data: config.data, options: config.options, update() {}, destroy() {} });
}
Object.assign(Kept, { defaults: Real.defaults, register: Real.register.bind(Real), registry: Real.registry, helpers: Real.helpers });
window.Chart = Kept;
require(process.argv[2]);
const canvas = { closest: () => null };
const out = JSON.parse(process.argv[4]).map((points) => {
  const chart = hopsChart.draw(canvas, { type: "line", time: { utc: true }, data: { datasets: [{ data: points }] } });
  const x = chart.options.scales.x;
  if (!points.length) return { ticks: [], title: null };
  const scale = { chart, min: x.min, max: x.max, width: 900 };
  x.afterBuildTicks(scale);
  return { ticks: scale.ticks.map((t) => x.ticks.callback.call(scale, t.value)),
    title: chart.options.plugins.tooltip.callbacks.title([{ chart, parsed: { x: x.max } }]) };
});
console.log(JSON.stringify({ made, out }));
"""


def _redraws(draws: list[list[dict]]) -> dict:
    done = subprocess.run(
        [
            "node",
            "-e",
            _REDRAWS,
            str(VENDOR),
            str(THEME),
            json.dumps(_root_tokens(CSS.read_text())),
            json.dumps(draws),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-600:]
    return json.loads(done.stdout)


def test_a_live_chart_drawn_empty_first_shows_the_time_of_its_ticks():
    """Gate btc-chart-time-a7b9d251e-r2 MED 1: a redraw in place keeps the first draw's options."""
    ticks = [{"x": _T - 360000 + s * 1500, "y": s} for s in range(241)]
    out = _redraws([[], ticks])

    assert out["made"] == 1
    assert out["out"][1] == {
        "ticks": ["22:39", "22:40", "22:41", "22:42", "22:43", "22:44"],
        "title": "22:44:34",
    }


def test_a_range_switch_on_one_canvas_names_the_year_it_now_spans():
    stamp = _MIDNIGHT + 52205000  # 14:30:05
    hours = [{"x": stamp - (720 - i) * 60000, "y": i} for i in range(721)]
    years = [{"x": stamp - (730 - i) * _DAY, "y": i} for i in range(731)]
    out = _redraws([hours, years, hours])

    assert out["made"] == 1
    assert out["out"][0]["title"] == "14:30:05"
    assert out["out"][1] == {
        "ticks": ["Jan 2025", "Jul 2025", "Jan 2026", "Jul 2026"],
        "title": "Dec 12, 2026, 14:30:05",
    }
    assert out["out"][2] == out["out"][0]


def test_the_charts_rules_name_the_time_axis():
    text = " ".join(DESIGN.read_text(encoding="utf-8").split())
    assert "A line over time has an x axis scaled by time, never one step per point" in text
    assert "never drawn across the gap" in text
    assert "computed from the points drawn" in text
    look = " ".join((SKILLS / "hops-app" / "references" / "look.md").read_text(encoding="utf-8").split())
    assert "time: { window: 15 * 60 * 1000, gap: 5000 }" in look
    assert "chart.hopsTime" in look
