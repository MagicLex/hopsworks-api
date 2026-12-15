# ruff: noqa: INP001
"""Customer lookup.

Shows a customer's latest features and churn score. A person types a customer
id and sees the feature values and the score, and the ten highest-risk
customers are listed on load, with the average risk per day over the last 30
days and the number of customers per risk band. Reads the
telco_churn_predictions feature group through Trino, which picks each
customer's latest prediction, the top ten and the aggregates.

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

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

STATIC = Path(__file__).resolve().parent / "static"
# The feature group's Trino catalog follows its table format: delta, hudi or iceberg.
PREDICTIONS = {"name": "telco_churn_predictions", "version": 1, "catalog": "delta"}
MAX_LIMIT = 100
CACHE_SECONDS = 30
TREND_DAYS = 30
# Score at or above each bound, highest first; the UI colors the first band.
BANDS = (("high", 0.6), ("mid", 0.3), ("low", 0.0))
LOGIN_TRIES = 3  # 1 s, then 2 s between tries; the page retries on top

log = logging.getLogger("app")
_login_lock = threading.Lock()
_project: list = []

# Trino picks each customer's latest prediction and the top k, so a request reads k rows,
# not the prediction history.
TOP = """
SELECT customer_id, score FROM (
  SELECT customer_id, score,
         ROW_NUMBER() OVER (PARTITION BY customer_id ORDER BY predicted_at DESC) AS newest
  FROM {table}
) AS latest WHERE newest = 1
ORDER BY score DESC
LIMIT ?
"""
TREND = """
SELECT CAST(date_trunc('day', predicted_at) AS date) AS day, avg(score) AS score
FROM {table}
WHERE predicted_at >= date_add('day', -?, current_timestamp)
GROUP BY 1
ORDER BY 1
"""
BAND_COUNTS = """
SELECT CASE WHEN score >= ? THEN 'high' WHEN score >= ? THEN 'mid' ELSE 'low' END AS band,
       count(*) AS customers
FROM (
  SELECT score,
         ROW_NUMBER() OVER (PARTITION BY customer_id ORDER BY predicted_at DESC) AS newest
  FROM {table}
) AS latest WHERE newest = 1
GROUP BY 1
"""
CUSTOMER = """
SELECT score, predicted_at FROM {table}
WHERE customer_id = ?
ORDER BY predicted_at DESC
LIMIT 1
"""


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


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Log in while the page loads, so its first data request does not wait for it."""

    def warm() -> None:
        # Logged by project(); the first route that needs it tries again.
        with suppress(Exception):
            project()

    threading.Thread(target=warm, daemon=True).start()
    yield


app = FastAPI(title="Customer lookup", docs_url=None, redoc_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
_cache: dict[tuple, tuple[float, list]] = {}
_cache_lock = threading.Lock()


@lru_cache(maxsize=1)
def _connection():
    current = project()
    # Off only where the client turns it off: run outside the cluster (a laptop, a build
    # sandbox), Trino answers on an IP its certificate does not name. The app's pod
    # leaves the variable unset and verifies.
    verify = os.environ.get("HOPSWORKS_HOSTNAME_VERIFICATION", "true").lower() != "false"
    return current.get_trino_api().connect(
        catalog=PREDICTIONS["catalog"],
        schema=f"{getattr(current, 'backing_name', current.name).lower()}_featurestore",
        verify=verify,
    )


def _table() -> str:
    return f'"{PREDICTIONS["name"]}_{PREDICTIONS["version"]}"'


def _query(sql: str, params: tuple) -> list[tuple]:
    """Rows of `sql`, its values bound as parameters, from a cache of CACHE_SECONDS."""
    key = (sql, params)
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
    try:
        cursor = _connection().cursor()
        cursor.execute(sql.format(table=_table()), params)
        rows = cursor.fetchall()
    except Exception as exc:  # noqa: BLE001
        _connection.cache_clear()  # a broken Trino session is opened again; the login stays
        raise unavailable("The predictions are not ready yet.", exc) from exc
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


@app.get("/api/top")
def top(limit: int = Query(10, ge=1, le=MAX_LIMIT)) -> list[dict]:
    """The customers with the highest score, each by its latest prediction."""
    return [
        {"customer_id": customer_id, "score": float(score)}
        for customer_id, score in _query(TOP, (limit,))
    ]


@app.get("/api/trend")
def trend() -> list[dict]:
    """Average score per day over the last TREND_DAYS days."""
    return [{"day": str(day), "score": float(score)} for day, score in _query(TREND, (TREND_DAYS,))]


@app.get("/api/bands")
def bands() -> list[dict]:
    """Customers per risk band, each by its latest prediction, every band listed."""
    counts = dict(_query(BAND_COUNTS, (BANDS[0][1], BANDS[1][1])))
    return [{"band": band, "customers": int(counts.get(band, 0))} for band, _ in BANDS]


@app.get("/api/customers/{customer_id}")
def customer(customer_id: int) -> dict:
    """One customer's latest score."""
    rows = _query(CUSTOMER, (customer_id,))
    if not rows:
        raise HTTPException(status_code=404, detail=f"no predictions for customer {customer_id}")
    score, predicted_at = rows[0]
    return {"customer_id": customer_id, "score": float(score), "predicted_at": str(predicted_at)}


if __name__ == "__main__":
    import uvicorn

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("APP_PORT", "8080")))
