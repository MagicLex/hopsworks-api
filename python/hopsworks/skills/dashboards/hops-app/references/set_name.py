# ruff: noqa: INP001
"""Name a new app's copy of the start, run from its folder: `python3 set_name.py <name>`.

Reads the app's title on stdin's first line and its description on the rest, and writes them where
the start holds its placeholders: package.json's name and description, the description at the top
of server.js or app.py, and the page's title, head and heading in static/index.html, the
description as one muted line under the heading, the two in one hgroup. A file the app kind does not have is skipped.
"""

from __future__ import annotations

import html
import json
import sys
from pathlib import Path


def put(path: Path, *pairs: tuple[str, str]) -> None:
    if not path.is_file():
        return
    text = path.read_text()
    for old, new in pairs:
        text = text.replace(old, new, 1)
    path.write_text(text)


def main() -> None:
    name = sys.argv[1]
    title, _, about = sys.stdin.read().strip().partition("\n")
    title, about = title.strip(), " ".join(about.split())
    package = Path("package.json")
    if package.is_file():
        data = json.loads(package.read_text())
        package.write_text(
            json.dumps(
                {**data, "name": name, "description": about},
                indent=2,
                ensure_ascii=False,
            )
            + "\n"
        )
    # server.js holds the description in a /* */ comment and app.py in a """ docstring: neither may end early.
    put(Path("server.js"), ("App description.", about.replace("*/", "* /")))
    put(
        Path("app.py"),
        ("App description.", about.replace("\\", "\\\\").replace('"""', '\\"\\"\\"')),
    )
    t, a = html.escape(title), html.escape(about)
    put(
        Path("static/index.html"),
        ("<title>App</title>", f"<title>{t}</title>"),
        (
            '<meta name="description" content="App">',
            f'<meta name="description" content="{a}">',
        ),
        (
            '<meta property="og:title" content="App">',
            f'<meta property="og:title" content="{t}">',
        ),
        (
            '<meta property="og:description" content="App">',
            f'<meta property="og:description" content="{a}">',
        ),
        ("<h1>App</h1>", f'<hgroup><h1>{t}</h1><p class="muted">{a}</p></hgroup>'),
    )


if __name__ == "__main__":
    main()
