# ruff: noqa: INP001
"""App description.

The description above is the app's record: `/hops app` writes it from the
user's words and updates it on every edit, so the next edit starts from what
the app is now.

A custom Hopsworks app: one process serving a JSON API under /api and a static
JavaScript UI, bound to 0.0.0.0:$APP_PORT, with /health for the readiness probe.
The UI calls the API with relative URLs, so the Hopsworks proxy mount
(/hopsworks-api/pythonapp/<backing name>/<app>/) works without the app knowing it.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from contextlib import asynccontextmanager, suppress
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

STATIC = Path(__file__).resolve().parent / "static"
CACHE_SECONDS = 30
LOGIN_TRIES = 3  # 1 s, then 2 s between tries; the page retries on top

log = logging.getLogger("app")
_cache: dict[tuple, tuple[float, list]] = {}
_cache_lock = threading.Lock()
_login_lock = threading.Lock()
_project: list = []


def project():
    """The logged-in project, made once for every route: the only place the app logs in.

    Routes call this and nothing else to reach Hopsworks, and nothing resets it: a second
    `hopsworks.login()` replaces the process's client while other requests still use it.
    """
    with _login_lock:
        if not _project:
            # Deferred so the app starts and answers /health before the SDK connects.
            import hopsworks

            for attempt in range(1, LOGIN_TRIES + 1):
                try:
                    _project.append(hopsworks.login())
                    break
                except Exception:
                    log.exception("Login failed, try %d of %d", attempt, LOGIN_TRIES)
                    if attempt == LOGIN_TRIES:
                        raise
                    time.sleep(2 ** (attempt - 1))
        return _project[0]


def unavailable(what: str, cause: Exception | None = None) -> HTTPException:
    """A 503 the page retries, then shows: `what` in words for the user, the cause in the log only."""
    if cause is not None:
        log.warning("%s (%s)", what, cause, exc_info=cause)
    return HTTPException(503, what, headers={"Retry-After": "3"})


def deployment(name: str):
    """A model deployment that is running, else a 503 in words while it is made or starts."""
    try:
        found = project().get_model_serving().get_deployment(name)
        running = found is not None and found.is_running()
    except Exception as exc:  # noqa: BLE001
        raise unavailable(f"The model {name} is starting.", exc) from exc
    if found is None:
        raise unavailable(f"The model {name} is not deployed yet.")
    if not running:
        raise unavailable(f"The model {name} is starting.")
    return found


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Log in while the page loads, so its first data request does not wait for it."""

    def warm() -> None:
        # Logged by project(); the first route that needs it tries again.
        with suppress(Exception):
            project()

    threading.Thread(target=warm, daemon=True).start()
    yield


app = FastAPI(title="App", docs_url=None, redoc_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@lru_cache(maxsize=4)
def _connection(catalog: str = "delta"):
    """Trino on the project's feature store; `catalog` follows the table format: delta, hudi or iceberg."""
    current = project()
    # Off only where the client turns it off: run outside the cluster (a laptop, a build
    # sandbox), Trino answers on an IP its certificate does not name. The app's pod
    # leaves the variable unset and verifies.
    verify = os.environ.get("HOPSWORKS_HOSTNAME_VERIFICATION", "true").lower() != "false"
    return current.get_trino_api().connect(
        catalog=catalog,
        schema=f"{getattr(current, 'backing_name', current.name).lower()}_featurestore",
        verify=verify,
    )


def _query(
    sql: str, params: tuple, catalog: str = "delta", missing_ok: bool = False
) -> list[tuple]:
    """Rows of `sql`, its values bound as parameters, from a cache of CACHE_SECONDS.

    A failed read is a 503 the page retries; with `missing_ok`, a table not made yet
    (a feature group the app creates on its first write) reads as no rows.
    """
    key = (sql, params, catalog)
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
    try:
        cursor = _connection(catalog).cursor()
        cursor.execute(sql, params)
        rows = cursor.fetchall()
    except Exception as exc:  # noqa: BLE001
        if missing_ok and ("TABLE_NOT_FOUND" in str(exc) or "does not exist" in str(exc)):
            return []
        _connection.cache_clear()  # a broken Trino session is opened again; the login stays
        raise unavailable("The data is not ready yet.", exc) from exc
    with _cache_lock:
        _cache[key] = (now + CACHE_SECONDS, rows)
        for stale in [k for k, (until, _) in _cache.items() if until <= now]:
            del _cache[stale]
    return rows


@app.get("/health")
def health() -> dict:
    """Readiness: the process serves; the data connection is checked by the API routes."""
    return {"status": "ok"}


@app.get("/")
def index() -> FileResponse:
    """The UI."""
    return FileResponse(STATIC / "index.html")


if __name__ == "__main__":
    import uvicorn

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("APP_PORT", "8080")))
