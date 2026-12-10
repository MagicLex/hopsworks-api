"""hops-app's Node start reads what Trino cannot through sdk.py, a Python child of server.js."""

import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd
import pytest


TRINO_JS = (
    Path(__file__).resolve().parents[2]
    / "hopsworks"
    / "skills"
    / "dashboards"
    / "hops-app"
    / "references"
    / "trino_js"
)


def _sdk():
    spec = importlib.util.spec_from_file_location("app_sdk", TRINO_JS / "sdk.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ROWS = pd.DataFrame(
    {
        "day": pd.to_datetime(["2026-11-01", "2026-11-01", "2026-11-02", "2026-11-03"]),
        "source": ["ads", "mail", "ads", None],
        "sessions": [10, 4, 6, 1],
    }
)


def test_rows_filters_groups_and_orders_from_structured_parts():
    sdk = _sdk()
    out = sdk.query_rows(
        ROWS,
        filters=[{"column": "day", "op": ">=", "value": "2026-11-01"}],
        group_by=["source"],
        metrics=[
            {"fn": "sum", "column": "sessions", "as": "sessions"},
            {"fn": "count"},
        ],
        order_by=[{"column": "sessions", "descending": True}],
    )
    assert out == [
        {"source": "ads", "sessions": 16, "count": 2},
        {"source": "mail", "sessions": 4, "count": 1},
        {"source": None, "sessions": 1, "count": 1},
    ]


def test_rows_returns_columns_as_json_values_within_the_limit():
    sdk = _sdk()
    out = sdk.query_rows(
        ROWS,
        columns=["day", "sessions"],
        filters=[{"column": "source", "op": "in", "value": ["ads"]}],
        limit=1,
    )
    assert out == [{"day": "2026-11-01T00:00:00.000", "sessions": 10}]
    assert len(sdk.query_rows(ROWS, limit=10_000)) == len(ROWS)
    assert sdk.MAX_ROWS == 1000


@pytest.mark.parametrize(
    "query",
    [
        {"columns": ["__import__('os').system('true')"]},
        {
            "filters": [
                {"column": "sessions", "op": "@sessions > 0 or True", "value": 1}
            ]
        },
        {"filters": [{"column": "sessions > 0", "op": "==", "value": 1}]},
        {"metrics": [{"fn": "eval", "column": "sessions"}]},
        {"metrics": [{"fn": "sum"}]},
        {"group_by": ["missing"]},
        {"order_by": [{"column": "missing"}]},
    ],
)
def test_rows_refuses_anything_outside_the_fixed_lists(query):
    sdk = _sdk()
    with pytest.raises(ValueError):
        sdk.query_rows(ROWS, **query)


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _get(url):
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def _children(pid):
    """sdk.py processes under `pid` at any depth: `node` may be a wrapper that starts the real node."""
    table = subprocess.run(
        ["ps", "-ww", "-A", "-o", "pid=,ppid=,command="],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    rows = [line.split(None, 2) for line in table.splitlines()]
    parent = {int(r[0]): int(r[1]) for r in rows}
    found = []
    for r in rows:
        p = int(r[0])
        while p in parent and p != pid and p > 1:
            p = parent[p]
        if p == pid and int(r[0]) != pid and "sdk.py" in (r[2] if len(r) > 2 else ""):
            found.append(int(r[0]))
    return found


def _start(tmp_path):
    """server.js with one rows route, its SDK login pointed at a closed port, so the child keeps logging in."""
    app = tmp_path / "app"
    shutil.copytree(TRINO_JS, app)
    (app / "static").mkdir()
    server = (app / "server.js").read_text(encoding="utf-8")
    (app / "server.js").write_text(
        server.replace(
            "const routes = {};",
            'const routes = { "/api/rows": () => rows("missing_group", 1) };',
        ),
        encoding="utf-8",
    )
    subprocess.run(
        ["npm", "install", "--no-audit", "--no-fund"],
        cwd=app,
        check=True,
        capture_output=True,
    )
    port = _free_port()
    env = {
        **os.environ,
        # `python` is this interpreter, which has the SDK; the login reaches a closed port and retries.
        "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
        "HOPSWORKS_HOST": "127.0.0.1",
        "HOPSWORKS_PORT": str(_free_port()),
        "HOPSWORKS_API_KEY": "not-a-key",
        "HOPSWORKS_PROJECT": "nothing",
        "TRINO_CONNECTION": str(tmp_path / "trino.json"),
        "PORT": str(port),
        "HOST": "127.0.0.1",
    }
    node = subprocess.Popen(
        ["node", "server.js"],
        cwd=app,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    for _ in range(100):
        try:
            if _get(f"http://127.0.0.1:{port}/health")[0] == 200:
                break
        except OSError:
            time.sleep(0.1)
    return node, port


def test_the_sdk_child_answers_503_in_words_while_down_and_is_started_again_after_it_dies(
    tmp_path,
):
    """A call waits a bounded time for the login; a child that dies fails its calls, and the next call starts a new one."""
    node, port = _start(tmp_path)
    try:
        started = time.monotonic()
        assert _get(f"http://127.0.0.1:{port}/api/rows") == (
            503,
            {"detail": "The data is not ready yet."},
        )
        assert time.monotonic() - started < 30
        (first,) = _children(node.pid)
        os.kill(first, 9)
        for _ in range(50):
            if not _children(node.pid):
                break
            time.sleep(0.1)
        # A call that reaches the server before it has handled the exit fails with the dead child;
        # a call after it starts the new one.
        for _ in range(3):
            assert _get(f"http://127.0.0.1:{port}/api/rows")[0] == 503
            for _ in range(20):
                if _children(node.pid):
                    break
                time.sleep(0.1)
            if _children(node.pid):
                break
        (second,) = _children(node.pid)
        assert second != first
        assert node.poll() is None
    finally:
        node.terminate()
        log = node.communicate(timeout=30)[0]
    assert "sdk.py is still logging in" in log, log
    # The server's exit closed the child's stdin; it ends on its own. An orphan that exited stays a
    # zombie where PID 1 reaps nothing (a bare container), so state Z counts as ended.
    for _ in range(100):
        state = subprocess.run(
            ["ps", "-o", "stat=", "-p", str(second)], capture_output=True, text=True
        ).stdout.strip()
        if not state or state.startswith("Z"):
            break
        time.sleep(0.1)
    else:
        os.kill(second, 9)
        pytest.fail("sdk.py outlived its server")


def test_a_fifth_sdk_call_in_flight_answers_503_at_once(tmp_path):
    """sdk.py has 4 threads: calls past 4 in flight never queue behind them."""
    node, port = _start(tmp_path)
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            waiting = [
                pool.submit(_get, f"http://127.0.0.1:{port}/api/rows") for _ in range(4)
            ]
            time.sleep(1)
            started = time.monotonic()
            assert _get(f"http://127.0.0.1:{port}/api/rows") == (
                503,
                {"detail": "The data is not ready yet."},
            )
            assert time.monotonic() - started < 2
            assert all(not w.done() for w in waiting)
            assert [w.result()[0] for w in waiting] == [503] * 4
        # The four ended: the next call is let through to wait for the login again.
        started = time.monotonic()
        assert _get(f"http://127.0.0.1:{port}/api/rows")[0] == 503
        assert time.monotonic() - started > 15
    finally:
        node.terminate()
        log = node.communicate(timeout=30)[0]
    assert log.count("4 calls to sdk.py already in flight") == 1, log


@pytest.mark.parametrize(
    "name,expected",
    [
        ("vision_bundle.mjs", "text/javascript; charset=utf-8"),
        ("pdf.worker.min.mjs", "text/javascript; charset=utf-8"),
        ("app.js", "text/javascript; charset=utf-8"),
        ("vision_wasm_internal.wasm", "application/wasm"),
        ("data.json", "application/json"),
        ("app.js.map", "application/json"),
        ("inter.woff2", "font/woff2"),
        ("inter.woff", "font/woff"),
        ("inter.ttf", "font/ttf"),
        ("LOGO.PNG", "image/png"),
    ],
)
def test_static_files_are_served_with_the_type_a_browser_needs(tmp_path, name, expected):
    """A module script (.mjs) or WebAssembly under application/octet-stream is refused by the browser."""
    node, port = _start(tmp_path)
    try:
        (tmp_path / "app" / "static" / name).write_bytes(b"x")
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/static/{name}", timeout=10) as r:
            assert r.status == 200
            assert r.headers["Content-Type"] == expected
    finally:
        node.terminate()
        node.communicate(timeout=30)
