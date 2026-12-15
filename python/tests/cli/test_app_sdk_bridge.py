"""hops-app's Node start reads what Trino cannot through sdk.py, a Python child of server.js."""

import importlib.util
import io
import json
import os
import shutil
import socket
import struct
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


def _start(tmp_path, **more):
    """server.js with one rows route and one live path, its SDK login pointed at a closed port, so the child keeps logging in."""
    app = tmp_path / "app"
    shutil.copytree(TRINO_JS, app)
    (app / "static").mkdir()
    server = (app / "server.js").read_text(encoding="utf-8")
    (app / "server.js").write_text(
        server.replace(
            "const routes = {};",
            'const routes = { "/api/rows": () => rows("missing_group", 1) };',
        ).replace("const live = {};", 'const live = { "/api/live": ["missing_group", 1] };'),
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
        **more,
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


STREAM_SCHEMA = {
    "type": "record",
    "name": "ticks_1",
    "fields": [
        {"name": "symbol", "type": ["null", "string"]},
        {"name": "price", "type": ["null", "double"]},
    ],
}


def _record(row):
    import fastavro

    out = io.BytesIO()
    fastavro.schemaless_writer(out, fastavro.parse_schema(STREAM_SCHEMA), row)
    return out.getvalue()


def _read(headers, value):
    import fastavro

    return _sdk().stream_record(
        headers, value, fastavro.parse_schema(STREAM_SCHEMA), b"7", ["symbol"]
    )


def test_a_stream_record_of_the_group_is_a_row():
    assert _read(
        {"featureGroupId": b"7"}, _record({"symbol": "BTC", "price": 1.5})
    ) == ("row", {"symbol": "BTC", "price": 1.5})


def test_a_stream_record_of_another_group_is_dropped():
    assert (
        _read({"featureGroupId": b"8"}, _record({"symbol": "BTC", "price": 1.5}))
        is None
    )
    assert _read({"featureGroupId": b"7"}, None) is None


def test_a_stream_record_for_the_offline_store_only_is_dropped():
    """kafka_engine._get_headers writes storage: 0 on a record OnlineFS must not ingest."""
    assert (
        _read(
            {"featureGroupId": b"7", "storage": b"0"},
            _record({"symbol": "BTC", "price": 1.5}),
        )
        is None
    )


def test_a_stream_delete_is_a_delete_of_its_key_not_a_row_of_nulls():
    """A delete carries operation: delete and every field but the key null."""
    assert _read(
        {"featureGroupId": b"7", "operation": b"delete"},
        _record({"symbol": "BTC", "price": None}),
    ) == ("delete", {"symbol": "BTC"})


def test_a_stream_record_that_does_not_fit_the_schema_is_skipped():
    assert _read({"featureGroupId": b"7"}, b"\x02") == ("skip", None)


def test_a_stream_row_with_a_missing_number_is_a_line_node_can_parse():
    """A job that writes from pandas leaves a missing float as NaN: json.dumps would write the bare word NaN."""
    found = _read(
        {"featureGroupId": b"7"}, _record({"symbol": "BTC", "price": float("nan")})
    )
    assert found == ("row", {"symbol": "BTC", "price": None})
    assert _sdk()._plain([float("inf"), {"a": float("-inf")}, 1.5]) == [None, {"a": None}, 1.5]

    def refuse(word):
        raise AssertionError(f"{word} in a pushed line")

    json.loads(json.dumps({"rows": [found[1]]}), parse_constant=refuse)


def test_a_stream_row_is_cut_to_the_columns_the_live_path_names():
    """A follower gets only the named columns; a delete still carries its key."""
    import fastavro

    schema = fastavro.parse_schema(STREAM_SCHEMA)
    read = _sdk().stream_record
    row = _record({"symbol": "BTC", "price": 1.5})
    assert read({"featureGroupId": b"7"}, row, schema, b"7", ["symbol"], ["symbol"]) == (
        "row",
        {"symbol": "BTC"},
    )
    assert read(
        {"featureGroupId": b"7", "operation": b"delete"},
        _record({"symbol": "BTC", "price": None}),
        schema,
        b"7",
        ["symbol"],
        ["price"],
    ) == ("delete", {"symbol": "BTC"})


def _upgrade(port, path):
    """A WebSocket handshake on `path`: the status line, and the socket while it stays open."""
    s = socket.create_connection(("127.0.0.1", port), timeout=40)
    s.sendall(
        (
            f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\n"
            "Connection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode()
    )
    head = b""
    while b"\r\n\r\n" not in head:
        got = s.recv(4096)
        if not got:
            break
        head += got
    return head.split(b"\r\n", 1)[0].decode(), s, head.split(b"\r\n\r\n", 1)[-1]


def test_a_live_path_takes_followers_up_to_its_limit_and_closes_them_while_the_reader_cannot_start(
    tmp_path,
):
    """One past LIVE_SOCKETS is refused with 503 before any upgrade; a follower whose reader does not start is closed with 1013."""
    node, port = _start(tmp_path, LIVE_SOCKETS="2")
    held = []
    try:
        status, s, _ = _upgrade(port, "/api/other")
        s.close()
        assert status == "HTTP/1.1 404 Not Found"
        for _ in range(2):
            status, s, rest = _upgrade(port, "/api/live")
            held.append((s, rest))
            assert status == "HTTP/1.1 101 Switching Protocols"
        status, s, _ = _upgrade(port, "/api/live")
        s.close()
        assert status == "HTTP/1.1 503 Service Unavailable"
        # The login never ends: follow fails after its bounded wait and each follower gets a close frame, code 1013.
        for s, rest in held:
            frame = rest
            while len(frame) < 4:
                got = s.recv(4096)
                assert got, "closed without a close frame"
                frame += got
            assert frame[0] == 0x88 and int.from_bytes(frame[2:4], "big") == 1013
        for s, _ in held:
            s.close()
        held.clear()
        # Their places are free again.
        for _ in range(50):
            status, s, _ = _upgrade(port, "/api/live")
            s.close()
            if status.startswith("HTTP/1.1 101"):
                break
            time.sleep(0.1)
        assert status == "HTTP/1.1 101 Switching Protocols"
        assert node.poll() is None
    finally:
        for s, _ in held:
            s.close()
        node.terminate()
        node.communicate(timeout=30)


def _ask_and_reset(port, target, upgrade):
    """One request line for `target`, then a reset instead of a close: what a proxy does when its client leaves."""
    s = socket.create_connection(("127.0.0.1", port), timeout=10)
    more = (
        "Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
        "Sec-WebSocket-Version: 13\r\n"
        if upgrade
        else ""
    )
    s.sendall(f"GET {target} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n{more}\r\n".encode())
    s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    s.close()


def test_a_refused_follower_that_resets_and_a_target_that_is_no_path_leave_the_app_running(
    tmp_path,
):
    """Node gives an upgraded socket no error listener, and new URL("//", base) throws: either ended the process."""
    node, port = _start(tmp_path, LIVE_SOCKETS="1")
    held = None
    try:
        status, held, _ = _upgrade(port, "/api/live")
        assert status == "HTTP/1.1 101 Switching Protocols"
        for _ in range(20):
            _ask_and_reset(port, "/api/other", True)  # refused 404
            _ask_and_reset(port, "/api/live", True)  # refused 503: the one place is held
        status, s, _ = _upgrade(port, "//")
        s.close()
        assert status == "HTTP/1.1 404 Not Found"
        s = socket.create_connection(("127.0.0.1", port), timeout=10)
        s.sendall(f"GET // HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n".encode())
        assert s.recv(4096).split(b"\r\n", 1)[0] == b"HTTP/1.1 404 Not Found"
        s.close()
        time.sleep(1)
        assert _get(f"http://127.0.0.1:{port}/health")[0] == 200
        assert node.poll() is None
    finally:
        if held:
            held.close()
        node.terminate()
        node.communicate(timeout=30)


def test_online_times_are_marked_utc_and_still_filter_by_a_date():
    """The online store returns UTC times with no offset: a page would read them as local time."""
    sdk = _sdk()
    rows = sdk.utc(ROWS.copy())
    out = sdk.query_rows(
        rows,
        columns=["day"],
        filters=[{"column": "day", "op": ">=", "value": "2026-11-02"}],
    )
    assert out == [{"day": "2026-11-02T00:00:00.000Z"}, {"day": "2026-11-03T00:00:00.000Z"}]
