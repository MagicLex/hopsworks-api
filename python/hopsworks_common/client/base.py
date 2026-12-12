#
#   Copyright 2020 Logical Clocks AB
#
#   Licensed under the Apache License, Version 2.0 (the "License");
#   you may not use this file except in compliance with the License.
#   You may obtain a copy of the License at
#
#       http://www.apache.org/licenses/LICENSE-2.0
#
#   Unless required by applicable law or agreed to in writing, software
#   distributed under the License is distributed on an "AS IS" BASIS,
#   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#   See the License for the specific language governing permissions and
#   limitations under the License.
#

from __future__ import annotations

import base64
import contextlib
import contextvars
import hashlib
import logging
import os
import random
import re
import socket
import struct
import tempfile
import threading
import time
from urllib.parse import urlsplit

import furl
import requests
import requests.adapters
import urllib3
import urllib3.connection
import urllib3.connectionpool
from hopsworks_apigen import also_available_as
from hopsworks_common.client import auth, exceptions, session_cache
from hopsworks_common.constants import _temp_dir
from hopsworks_common.decorators import _connected


_logger = logging.getLogger(__name__)

# A Hopsable sandbox's HopsFS mount uploads files behind close. Every request drains it first, so
# a job, an app or a model the request points at reads what the sandbox wrote.
MOUNT_CONTROL = "/run/hopsfs/agent/control.sock"
MOUNT_DRAIN_SECONDS = 30


def _drain_mount() -> None:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as c:
        c.settimeout(MOUNT_DRAIN_SECONDS + 5)
        try:
            c.connect(MOUNT_CONTROL)
        except (FileNotFoundError, ConnectionRefusedError):
            return  # no mount serving: none, or a dead one whose socket file stayed
        c.sendall(f"drain {MOUNT_DRAIN_SECONDS}\n".encode())
        lines = c.makefile("r", encoding="utf-8", errors="replace").read().splitlines()
    if lines[-1:] == ["exit 0"]:
        return
    if lines[-1:] == ["exit 2"]:
        raise RuntimeError(
            f"Files written in /Projects are still uploading to HopsFS after {MOUNT_DRAIN_SECONDS} s; run the command again."
        )
    failed = "; ".join(
        line[len("unresolved ") :].replace("\t", ": ")
        for line in lines
        if line.startswith("unresolved ")
    )
    raise RuntimeError(
        f"Files written in /Projects are not on HopsFS, so Hopsworks would not see them: {failed or lines[-3:]}"
    )


urllib3.disable_warnings(urllib3.exceptions.SecurityWarning)
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


_request_deadline: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "hopsworks_request_deadline", default=None
)


@contextlib.contextmanager
def request_deadline(deadline: float):
    """Bound every request sent inside the block by a monotonic deadline.

    A request that names its own `deadline` keeps the earlier of the two; a nested block can only shorten it.
    The calls the SDK makes on the caller's behalf (reads, saves, polls) get the same bound without a parameter of their own.

    Parameters:
        deadline: Monotonic time (`time.monotonic()`) after which no request starts and no socket wait continues.
    """
    outer = _request_deadline.get()
    token = _request_deadline.set(deadline if outer is None else min(outer, deadline))
    try:
        yield
    finally:
        _request_deadline.reset(token)


# The sockets of the request running under a deadline, for its timer to shut down.
_watched_sockets: contextvars.ContextVar[list | None] = contextvars.ContextVar(
    "hopsworks_watched_sockets", default=None
)


def _watch(sock) -> None:
    sockets = _watched_sockets.get()
    if sock is not None and sockets is not None:
        sockets.append(sock)


class _WatchedConnection:
    """Registers the connection's socket as it connects, and again on each request over a kept-alive one."""

    def _new_conn(self):
        sock = super()._new_conn()
        _watch(sock)
        return sock

    def request(self, *args, **kwargs):
        _watch(self.sock)
        return super().request(*args, **kwargs)


class _WatchedHTTPConnection(_WatchedConnection, urllib3.connection.HTTPConnection):
    pass


class _WatchedHTTPSConnection(_WatchedConnection, urllib3.connection.HTTPSConnection):
    pass


class _WatchedHTTPConnectionPool(urllib3.connectionpool.HTTPConnectionPool):
    ConnectionCls = _WatchedHTTPConnection


class _WatchedHTTPSConnectionPool(urllib3.connectionpool.HTTPSConnectionPool):
    ConnectionCls = _WatchedHTTPSConnection


_WATCHED_POOLS = {
    "http": _WatchedHTTPConnectionPool,
    "https": _WatchedHTTPSConnectionPool,
}


class _WatchedAdapter(requests.adapters.HTTPAdapter):
    """A requests adapter whose connections register their sockets with the request running under a deadline."""

    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = _WATCHED_POOLS

    def proxy_manager_for(self, proxy, **proxy_kwargs):
        manager = super().proxy_manager_for(proxy, **proxy_kwargs)
        manager.pool_classes_by_scheme = _WATCHED_POOLS
        return manager


@also_available_as(
    "hopsworks.client.base.Client", "hsfs.client.base.Client", "hsml.client.base.Client"
)
class Client:
    TOKEN_FILE = "token.jwt"
    TOKEN_EXPIRED_RETRY_INTERVAL = 0.6
    TOKEN_EXPIRED_MAX_RETRIES = 10
    # GenericErrorCode.TOO_MANY_REQUESTS: the backend's rate limiter refused the request before any resource ran, so it is safe to resend.
    RATE_LIMITED_ERROR_CODE = 120015
    # PROJECT_COMPUTE_BUSY of the Project, Job, Service, Serving and Kube error families (family range + code): the project's workload start is refused while another start or an ending workload holds its compute quota. Nothing was started, so it is safe to resend.
    # Job, Service and Serving have two codes each, before and after upstream took the first (130106, 100087, 240080); upstream's errors on those are never a 429, the only status read here.
    COMPUTE_BUSY_ERROR_CODES = frozenset(
        {150138, 130106, 130125, 100087, 100092, 240080, 240118, 510032}
    )
    RATE_LIMITED_RETRY_BUDGET_SECONDS = 60

    APIKEY_FILE = "api.key"
    REST_ENDPOINT = "REST_ENDPOINT"
    DEFAULT_DATABRICKS_ROOT_VIRTUALENV_ENV = "DEFAULT_DATABRICKS_ROOT_VIRTUALENV_ENV"
    HOPSWORKS_PUBLIC_HOST = "HOPSWORKS_PUBLIC_HOST"

    # `on` (default) or `off`: whether a call retries while the backend is unavailable.
    RETRY_ENV = "HOPSWORKS_REQUEST_RETRY"
    # Positive number of seconds a call keeps retrying.
    RETRY_SECONDS_ENV = "HOPSWORKS_REQUEST_RETRY_SECONDS"
    RETRY_SECONDS_DEFAULT = 600
    RETRY_CONNECT_TIMEOUT = 10
    # Off for a client whose callers need the backend's own answer; the env var cannot turn it on.
    RETRY_WHILE_UNAVAILABLE = True
    RETRY_FIRST_DELAY = 1
    RETRY_MAX_DELAY = 60
    RETRY_REPORT_EVERY = 60
    # Seconds of retry window, or None when retrying is off. Set at client init.
    _retry_window: float | None = None

    def _get_verify(self, verify: bool, trust_store_path: str | None) -> str | bool:
        """Get verification method for sending HTTP requests to Hopsworks.

        Credit to https://gist.github.com/gdamjan/55a8b9eec6cf7b771f92021d93b87b2c

        Parameters:
            verify: perform hostname verification
            trust_store_path: path of the truststore locally if it was uploaded manually to the external environment such as AWS Sagemaker

        Returns:
            if verify is true and the truststore is provided, then return the trust store location if verify is true but the truststore wasn't provided, then return true if verify is false, then return false
        """
        if verify:
            if trust_store_path is not None:
                return trust_store_path
            return True

        return False

    def _get_host_port_pair(self) -> tuple[str, str]:
        """Removes "http or https" from the rest endpoint and returns a list [endpoint, port], where endpoint is on the format /path.. without http://.

        Returns:
            a tuple (endpoint, port)
        """
        endpoint = self._base_url
        if "http" in endpoint:
            last_index = endpoint.rfind("/")
            endpoint = endpoint[last_index + 1 :]
        host, port = endpoint.split(":")
        return host, port

    def _read_jwt(self):
        """Retrieve jwt from local container."""
        return self._read_file(self.TOKEN_FILE)

    def _read_apikey(self):
        """Retrieve apikey from local container."""
        return self._read_file(self.APIKEY_FILE)

    def _read_file(self, secret_file):
        """Retrieve secret from local container."""
        with open(os.path.join(self._secrets_dir, secret_file)) as secret:
            return secret.read()

    def _get_credentials(self, project_id: int) -> dict:
        """Makes a REST call to hopsworks for getting the project user certificates needed to connect to services such as Hive.

        Parameters:
            project_id: id of the project

        Returns:
            JSON response with credentials
        """
        return self._send_request("GET", ["project", project_id, "credentials"])

    def _write_pem_file(self, content: str, path: str) -> None:
        with open(path, "w") as f:
            f.write(content)

    @_connected
    def _send_request(
        self,
        method: str,
        path_params: list,
        query_params: dict | None = None,
        headers: dict | None = None,
        data: str | None = None,
        stream: bool = False,
        files: dict | None = None,
        with_base_path_params: bool = True,
        timeout: float | tuple[float, float] | None = None,
        deadline: float | None = None,
        retry_while_unavailable: bool = True,
    ) -> dict:
        """Send REST request to Hopsworks.

        Uses the client it is executed from. Path parameters are url encoded automatically.
        A request refused by the backend's per-user rate limiter, or because the project's compute quota is busy with another start, is resent after the advertised `Retry-After`, for up to 60 seconds in total, as long as its body can be resent.

        Parameters:
            method: 'GET', 'PUT' or 'POST'
            path_params: a list of path params to build the query url from starting after the api resource, for example `["project", 119, "featurestores", 67]`.
            query_params: A dictionary of key/value pairs to be added as query parameters, defaults to None
            headers: Additional header information, defaults to None
            data: The payload as a python dictionary to be sent as json, defaults to None
            stream: Set if response should be a stream, defaults to False
            files: dictionary for multipart encoding upload
            with_base_path_params: Whether to include the base path parameters (hopsworks-api/api) in the request URL.
            timeout: How long to wait for the connection and for each block of the response, in seconds, passed straight through to `requests`.
                Without it a stalled connection blocks the caller indefinitely, so pass one wherever the caller has its own deadline to honour.
            deadline: Monotonic time after which no request, token refresh or rate-limit retry starts.
                Each socket wait is clipped to the time left, and at the deadline the request's sockets are shut down, whatever phase it is in (connect, status and headers, body, rate-limit and token retries): it raises `Timeout`.
                With `stream`, the caller's reading of the returned body is not bounded.
                Under it a cached session is not refreshed. With `stream`, a `deadline` argument also makes an error answer close unread
                and raise as `requests.HTTPError` with its status and reason. Without `stream` the body is already read, so an error
                answer raises `RestAPIError`, as does one under an enclosing `request_deadline` block.
                An enclosing `request_deadline` block applies when it is earlier.
            retry_while_unavailable: False sends the call once, for a caller that needs the backend's own answer to a gateway error.

        Returns:
            Response json

        Raises:
            RestAPIError: Raised when request wasn't correctly received, understood or accepted
            BackendUnavailableError: Raised when the backend stays unavailable for the whole retry window (`HOPSWORKS_REQUEST_RETRY_SECONDS`, default 600),
                or when it may have received a call that is not safe to resend (any PUT, DELETE or non-read-only POST).
                A call with its own `timeout` or `deadline`, or with `retry_while_unavailable=False`, is never retried.
        """
        _drain_mount()
        # Only a streamed error body is still unread; a read one costs nothing and carries the error code callers key on.
        bounded_error = deadline is not None and stream
        ambient = _request_deadline.get()
        if ambient is not None:
            deadline = ambient if deadline is None else min(deadline, ambient)
        if deadline is None:
            return self._send_request_body(
                method,
                path_params,
                query_params,
                headers,
                data,
                stream,
                files,
                with_base_path_params,
                timeout,
                None,
                retry_while_unavailable,
                False,
            )
        return self._send_within(
            method,
            path_params,
            query_params,
            headers,
            data,
            stream,
            files,
            with_base_path_params,
            timeout,
            deadline,
            retry_while_unavailable,
            bounded_error,
        )

    def _send_within(self, *args):
        """Run the request with every socket it opens or reuses shut down at the deadline.

        A socket timeout bounds each wait for the next bytes, not a status line, headers or body that arrive one byte a second.
        The connections register their sockets as they connect or are reused (`_WatchedAdapter`), so the timer cuts the request in any phase:
        connect, status and headers, a body read for the result, a rate-limit check or a token retry.
        With `stream=True` the caller's own reading of the body comes after this returns and is not bounded.
        """
        deadline, stream = args[9], args[5]
        self._watch_session()
        sockets = []
        fired = threading.Event()

        def cut() -> None:
            fired.set()
            for sock in list(sockets):
                with contextlib.suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)

        timer = threading.Timer(max(0.0, deadline - time.monotonic()), cut)
        timer.daemon = True
        token = _watched_sockets.set(sockets)
        timer.start()
        try:
            result = self._send_request_body(*args)
        except Exception as e:
            if fired.is_set():
                raise requests.exceptions.Timeout(
                    "HTTP request still running at its deadline"
                ) from e
            raise
        finally:
            timer.cancel()
            _watched_sockets.reset(token)
        if fired.is_set():
            # The cut may have ended a body early without an error.
            if stream:
                result.close()
            raise requests.exceptions.Timeout(
                "HTTP request still running at its deadline"
            )
        return result

    def _watch_session(self) -> None:
        for prefix in ("https://", "http://"):
            adapter = self._session.adapters.get(prefix)
            if type(adapter) is requests.adapters.HTTPAdapter:
                self._session.mount(prefix, _WatchedAdapter())
                adapter.close()

    def _send_request_body(
        self,
        method,
        path_params,
        query_params,
        headers,
        data,
        stream,
        files,
        with_base_path_params,
        timeout,
        deadline,
        retry_while_unavailable,
        bounded_error,
    ):
        f_url = furl.furl(self._base_url)
        if with_base_path_params:
            base_path_params = ["hopsworks-api", "api"]
            f_url.path.segments = base_path_params + path_params
        else:
            f_url.path.segments = path_params
        url = str(f_url)

        request = requests.Request(
            method,
            url=url,
            headers=headers,
            data=data,
            params=query_params,
            auth=self._auth,
            files=files,
        )

        _logger.debug(f"url:{url} hostname_verification:{self._verify}")

        replayable = self._is_replayable(data, files) and self._is_replayable(
            query_params, None
        )
        retry_deadline = time.monotonic() + self.RATE_LIMITED_RETRY_BUDGET_SECONDS
        if deadline is not None:
            retry_deadline = min(retry_deadline, deadline)
        rate_limited = False
        while True:
            prepped = self._session.prepare_request(request)
            try:
                response = self._send_until_available(
                    method,
                    url,
                    prepped,
                    stream,
                    self._deadline_timeout(timeout, deadline),
                    retry_while_unavailable,
                )
            except requests.exceptions.SSLError:
                # Under a deadline a cached session is not refreshed: the refresh's own calls carry no budget.
                if not session_cache.used() or deadline is not None:
                    raise
                response = None
            if (
                session_cache.used()
                and deadline is None
                and _session_went_stale(response)
            ):
                # A session an earlier process cached is refused: log in again and repeat the call once.
                # Refused this way the server did nothing, so a write repeats safely. Not under a
                # deadline: the refusal's body is not read, and the refresh's calls carry no budget.
                return self._send_request(
                    method,
                    self._refresh_session(path_params),
                    query_params=query_params,
                    headers=headers,
                    data=data,
                    stream=stream,
                    files=files,
                    with_base_path_params=with_base_path_params,
                    timeout=timeout,
                    deadline=deadline,
                    retry_while_unavailable=retry_while_unavailable,
                )

            if (
                response.status_code == 401
                and self.REST_ENDPOINT in os.environ
                and isinstance(self._auth, auth.BearerAuth)
            ):
                # refresh token and retry request - only on hopsworks. An API key does not expire into a
                # new token.jwt, so its 401 (a deleted key, for one) is raised as the backend reports it.
                refreshed = self._retry_token_expired(
                    request,
                    stream,
                    self.TOKEN_EXPIRED_RETRY_INTERVAL,
                    1,
                    timeout,
                    retry_deadline if rate_limited or deadline is not None else None,
                )
                # A requests.Response is falsy for any 4xx or 5xx, so `or` would drop a refreshed 429.
                if refreshed is not None:
                    # The 401 is replaced: release its connection, which a streamed answer holds until read.
                    response.close()
                    response = refreshed

            wait = self._rate_limited_wait(response) if replayable else None
            if wait is None or wait > retry_deadline - time.monotonic():
                break
            _logger.info("Rate limited by Hopsworks, retrying in %s s: %s", wait, url)
            response.close()
            time.sleep(wait)
            if time.monotonic() > retry_deadline:
                break
            rate_limited = True

        if (
            deadline is not None
            and time.monotonic() >= deadline
            and response.status_code // 100 != 2
        ):
            response.close()
            raise requests.exceptions.Timeout("HTTP request exceeded its deadline")
        if response.status_code // 100 != 2:
            if bounded_error:
                # Reading a streamed error body could outlast the deadline: status and reason only.
                response.close()
                raise requests.HTTPError(
                    f"HTTP {response.status_code} {response.reason} from {url}",
                    response=response,
                )
            raise exceptions.RestAPIError(url, response)

        if stream:
            return response
        # handle different success response codes
        if len(response.content) == 0:
            return None
        return response.json()

    @staticmethod
    def _deadline_timeout(timeout, deadline):
        """Share the remaining budget between connection and response waits."""
        if deadline is None:
            return timeout
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise requests.exceptions.Timeout("HTTP request deadline expired")
        connect, read = timeout if isinstance(timeout, tuple) else (timeout, timeout)
        return urllib3.util.Timeout(
            total=remaining,
            connect=min(connect, remaining) if connect is not None else remaining,
            read=min(read, remaining) if read is not None else remaining,
        )

    @staticmethod
    def _is_replayable(data, files) -> bool:
        """Whether the request body can be sent again, which a stream or generator already read cannot."""
        if isinstance(data, dict):
            # requests reads each value once; an iterator value would be empty on the retry.
            for value in data.values():
                items = value if isinstance(value, (list, tuple)) else [value]
                if not all(
                    item is None or isinstance(item, (str, bytes, int, float))
                    for item in items
                ):
                    return False
        elif not (data is None or isinstance(data, (str, bytes))):
            return False
        if files is None:
            return True
        if not isinstance(files, dict):
            return False
        for value in files.values():
            # A value is the content itself or a (filename, content, ...) tuple.
            content = value[1] if isinstance(value, tuple) else value
            if not isinstance(content, (str, bytes)):
                return False
        return True

    def _rate_limited_wait(self, response) -> int | None:
        """Seconds the backend asks the client to wait, or None if the response is not a rate-limit or compute-busy refusal."""
        if (
            response.status_code
            != exceptions.RestAPIError.STATUS_CODE_TOO_MANY_REQUESTS
        ):
            return None
        try:
            wait = int(response.headers.get("Retry-After"))
            error_code = response.json().get("errorCode")
        except (TypeError, ValueError, AttributeError):
            return None
        if (
            error_code != self.RATE_LIMITED_ERROR_CODE
            and error_code not in self.COMPUTE_BUSY_ERROR_CODES
        ) or wait < 0:
            return None
        return wait

    def _send_until_available(
        self, method, url, prepped, stream, timeout, retry_while_unavailable=True
    ):
        """Send `prepped`, retrying with backoff while the backend is unavailable, within the retry window.

        This is a retry window, not a hard deadline on the call: no try starts after the window.
        A try against a silent backend ends after its connect timeout (at most `RETRY_CONNECT_TIMEOUT`)
        plus a read timeout of what was left of the window, so up to that connect timeout past it;
        a peer that trickles bytes can extend one try further.

        A call that never reached the backend (DNS failure, refused connection, connect timeout) is
        retried whatever its method. A call the backend may have received (a 502/503/504, a Payara
        error page, a read timeout, a dropped connection) is retried only when it is a GET, a HEAD or
        a read-only POST; any other raises `BackendUnavailableError`, so a write is never applied twice.
        A call with its own `timeout`, with `retry_while_unavailable` off, from a client with
        `RETRY_WHILE_UNAVAILABLE` off, or with `HOPSWORKS_REQUEST_RETRY=off`, is sent once.
        """
        window = self._retry_window
        if (
            window is None
            or timeout is not None
            or not retry_while_unavailable
            or not self.RETRY_WHILE_UNAVAILABLE
        ):
            # A caller with its own timeout runs its own deadline and expects the raw timeout,
            # connection error or status back fast: a route probe, a poll loop, a best-effort POST.
            return self._session.send(
                prepped, verify=self._verify, stream=stream, timeout=timeout
            )
        method = method.upper()
        path = urlsplit(url).path
        resendable = _is_resendable(method, path)
        start = time.monotonic()
        deadline = start + window
        next_report = self.RETRY_REPORT_EVERY
        tries = 0
        reason, error, last_response = None, None, None
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                detail = f"gave up after {tries} tries in {window:g} s ({reason})"
                _logger.warning(
                    f"Backend unavailable during {method} {path}: {detail}."
                )
                raise exceptions.BackendUnavailableError(
                    method, path, detail, response=last_response
                ) from error
            tries += 1
            try:
                response = self._session.send(
                    prepped,
                    verify=self._verify,
                    stream=stream,
                    timeout=(min(self.RETRY_CONNECT_TIMEOUT, left), left),
                )
            except requests.exceptions.SSLError:
                raise
            # A read timeout is not a ConnectionError, but the backend may have received the request.
            except (
                requests.exceptions.ConnectionError,
                requests.exceptions.ReadTimeout,
            ) as e:
                if not resendable and not _never_sent(e):
                    _log_series_end(
                        tries, method, path, "the request may have been applied"
                    )
                    raise exceptions.BackendUnavailableError(method, path) from e
                cause = getattr(e.args[0] if e.args else None, "reason", None) or e
                reason = f"{type(cause).__name__}: {cause}"
                error, last_response = e, None
            else:
                if not _backend_unavailable(response):
                    _log_series_end(tries, method, path, "the backend answered")
                    return response
                # Read the body before closing, so the answer stays readable on the error. A body that
                # fails to arrive changes nothing: the status already says the backend is unavailable.
                try:
                    _ = response.content
                except requests.exceptions.RequestException:
                    response._content = b""
                finally:
                    response.close()
                if not resendable:
                    _log_series_end(
                        tries, method, path, "the request may have been applied"
                    )
                    raise exceptions.BackendUnavailableError(
                        method, path, response=response
                    )
                reason = f"HTTP {response.status_code}"
                error, last_response = None, response

            elapsed = time.monotonic() - start
            left = deadline - time.monotonic()
            if left <= 0:
                continue
            if tries == 1:
                _logger.warning(
                    f"Backend unavailable during {method} {path} ({reason}); retrying for up to {window:g} s."
                )
            elif elapsed >= next_report:
                _logger.warning(f"Hopsworks still unavailable, {left:.0f}s left")
                # From the elapsed time, so a long stall gives one line, not one per missed minute.
                next_report = (
                    elapsed // self.RETRY_REPORT_EVERY + 1
                ) * self.RETRY_REPORT_EVERY
            delay = min(self.RETRY_MAX_DELAY, self.RETRY_FIRST_DELAY * 2 ** (tries - 1))
            # Jitter, so the jobs a backend restart interrupted do not all come back at the same moment.
            time.sleep(min(left, random.uniform(delay / 2, delay)))

    def _retry_token_expired(
        self, request, stream, wait, retries, timeout=None, deadline=None
    ):
        """Refresh the JWT token and retry the request. Only on Hopsworks.

        As the token might take a while to get refreshed. Keep trying.
        A request already retried after a 429 passes the rate-limit deadline, which this stops at.
        """
        if deadline is not None and time.monotonic() + wait > deadline:
            return None
        # Sleep the waited time before re-issuing the request
        time.sleep(wait)

        self._auth = auth.BearerAuth(self._read_jwt())
        # Update request with the new token
        request.auth = self._auth
        prepped = self._session.prepare_request(request)
        # The sleep can overshoot, for example while the process is suspended.
        if deadline is not None and time.monotonic() > deadline:
            return None
        response = self._session.send(
            prepped,
            verify=self._verify,
            stream=stream,
            timeout=self._deadline_timeout(timeout, deadline),
        )

        if response.status_code == 401 and retries < self.TOKEN_EXPIRED_MAX_RETRIES:
            # Try again.
            refreshed = self._retry_token_expired(
                request, stream, wait * 2, retries + 1, timeout, deadline
            )
            if refreshed is None:
                return response
            response.close()
            return refreshed
        # If the number of retries have expired, the _send_request method
        # will throw an exception to the user as part of the status_code validation.
        return response

    def _close(self):
        """Closes a client. Can be implemented for clean up purposes, not mandatory."""
        self._connected = False

    @staticmethod
    def _load_jks(path, password):
        """Parse a JKS keystore, returning private keys, cert chains, and trusted certs.

        Compatible with JKS files generated by any JDK version including JDK 21+.

        Returns:
            tuple: (private_keys, trusted_certs) where
                private_keys is a list of (der_key_bytes, cert_chain_der_list)
                trusted_certs is a list of der_cert_bytes
        """
        with open(path, "rb") as f:
            data = f.read()

        _JKS_MAGIC = b"\xfe\xed\xfe\xed"
        if data[:4] != _JKS_MAGIC:
            raise ValueError(
                f"Not a JKS keystore (magic: {data[:4].hex()}, expected: feedfeed)"
            )

        offset = 4
        (version,) = struct.unpack_from(">I", data, offset)
        offset += 4
        if version not in (1, 2):
            raise ValueError(f"Unsupported JKS version {version} (expected 1 or 2)")
        (entry_count,) = struct.unpack_from(">I", data, offset)
        offset += 4

        pw_bytes = (
            password.encode("utf-16-be") if isinstance(password, str) else password
        )

        # Verify the keystore-level integrity digest before parsing entries.
        # The trailing 20 bytes are SHA-1(password + "Mighty Aphrodite" +
        # everything before the digest). This validates the password even for
        # truststore-only stores, which hold no private keys to integrity-check.
        if (
            hashlib.sha1(pw_bytes + b"Mighty Aphrodite" + data[:-20]).digest()
            != (data[-20:])
        ):
            raise ValueError("JKS keystore integrity check failed (wrong password?)")

        private_keys = []
        trusted_certs = []

        for _ in range(entry_count):
            (tag,) = struct.unpack_from(">I", data, offset)
            offset += 4

            # Read alias: Java DataInputStream.writeUTF (modified UTF-8) with a
            # 2-byte length prefix. We only need to skip past it.
            (alias_len,) = struct.unpack_from(">H", data, offset)
            offset += 2
            offset += alias_len  # skip alias bytes

            # Read timestamp
            offset += 8  # skip 8-byte timestamp

            if tag == 1:  # Private key entry
                (key_len,) = struct.unpack_from(">I", data, offset)
                offset += 4
                encrypted_key = data[offset : offset + key_len]
                offset += key_len

                # Decrypt the Sun JKS proprietary key format
                der_key = Client._decrypt_jks_key(encrypted_key, pw_bytes)

                # Read cert chain
                (chain_len,) = struct.unpack_from(">I", data, offset)
                offset += 4
                cert_chain = []
                for _ in range(chain_len):
                    (cert_type_len,) = struct.unpack_from(">H", data, offset)
                    offset += 2
                    offset += cert_type_len  # skip cert type string
                    (cert_len,) = struct.unpack_from(">I", data, offset)
                    offset += 4
                    cert_der = data[offset : offset + cert_len]
                    offset += cert_len
                    cert_chain.append(cert_der)

                private_keys.append((der_key, cert_chain))

            elif tag == 2:  # Trusted cert entry
                (cert_type_len,) = struct.unpack_from(">H", data, offset)
                offset += 2
                offset += cert_type_len  # skip cert type string
                (cert_len,) = struct.unpack_from(">I", data, offset)
                offset += 4
                cert_der = data[offset : offset + cert_len]
                offset += cert_len
                trusted_certs.append(cert_der)

            else:
                # Any other tag (e.g. a JCEKS/PKCS12 secret-key entry) has an
                # entry body we can't size, so we can't advance the offset
                # safely. Fail loudly rather than misparse the remainder.
                raise ValueError(
                    f"Unsupported JKS entry tag {tag}: only private-key (1) and "
                    "trusted-certificate (2) entries are supported"
                )

        return private_keys, trusted_certs

    @staticmethod
    def _parse_asn1_length(data, offset):
        """Parse ASN.1 DER length and return (length, new_offset)."""
        b = data[offset]
        offset += 1
        if b < 0x80:
            return b, offset
        num_bytes = b & 0x7F
        length = int.from_bytes(data[offset : offset + num_bytes], "big")
        return length, offset + num_bytes

    @staticmethod
    def _decrypt_jks_key(encrypted_key, password_bytes):
        """Decrypt a JKS private key using the Sun proprietary algorithm.

        The encrypted_key is an ASN.1 EncryptedPrivateKeyInfo structure:
          SEQUENCE {
            SEQUENCE { OID (Sun JKS key protector) }
            OCTET STRING { salt(20) + encrypted_data + check_hash(20) }
          }
        """
        # Parse outer SEQUENCE
        if encrypted_key[0] != 0x30:
            raise ValueError("Expected ASN.1 SEQUENCE for EncryptedPrivateKeyInfo")
        _, offset = Client._parse_asn1_length(encrypted_key, 1)

        # Skip AlgorithmIdentifier SEQUENCE
        if encrypted_key[offset] != 0x30:
            raise ValueError("Expected ASN.1 SEQUENCE for AlgorithmIdentifier")
        alg_len, alg_offset = Client._parse_asn1_length(encrypted_key, offset + 1)
        offset = alg_offset + alg_len

        # Parse OCTET STRING containing the encrypted payload
        if encrypted_key[offset] != 0x04:
            raise ValueError("Expected ASN.1 OCTET STRING for encrypted data")
        payload_len, offset = Client._parse_asn1_length(encrypted_key, offset + 1)
        payload = encrypted_key[offset : offset + payload_len]

        # Payload format: 20-byte salt + ciphertext + 20-byte check hash
        salt = payload[:20]
        check_hash = payload[-20:]
        cipher_text = payload[20:-20]

        # Generate XOR keystream and decrypt
        plaintext = bytearray(len(cipher_text))
        cur_hash = salt
        for i in range(0, len(cipher_text), 20):
            cur_hash = hashlib.sha1(password_bytes + cur_hash).digest()
            chunk_len = min(20, len(cipher_text) - i)
            for j in range(chunk_len):
                plaintext[i + j] = cipher_text[i + j] ^ cur_hash[j]

        # Verify integrity
        verify = hashlib.sha1(password_bytes + bytes(plaintext)).digest()
        if verify != check_hash:
            raise ValueError("JKS private key integrity check failed (wrong password?)")

        return bytes(plaintext)

    def _write_pem(
        self, keystore_path, keystore_pw, truststore_path, truststore_pw, prefix
    ):
        ks_keys, ks_certs = self._load_jks(keystore_path, keystore_pw)
        _, ts_certs = self._load_jks(truststore_path, truststore_pw)

        ca_chain_path = os.path.join(_temp_dir(), f"{prefix}_ca_chain.pem")
        self._write_ca_chain(ks_certs, ts_certs, ca_chain_path)

        client_cert_path = os.path.join(_temp_dir(), f"{prefix}_client_cert.pem")
        self._write_client_cert(ks_keys, client_cert_path)

        client_key_path = os.path.join(_temp_dir(), f"{prefix}_client_key.pem")
        self._write_client_key(ks_keys, client_key_path)

        return ca_chain_path, client_cert_path, client_key_path

    @staticmethod
    def _replace_file(path, content):
        """Write `content` to `path` so that a reader sees the old file or the new one, never a partial one.

        The PEM paths are derived from the project and connector id only, so every connector object for the same Kafka connector in a process writes the same files.
        Truncating one in place made a concurrent confluent_kafka Producer fail with "no certificate or crl found".
        The file is created with mode 0600 whatever the umask, since one of them is an unencrypted private key in the shared temp directory.
        A file that already holds `content` is left alone: the stores rarely change, and Windows refuses to replace a file another handle has open.
        """
        with contextlib.suppress(OSError), open(path) as f:
            if f.read() == content:
                return
        directory, name = os.path.split(path)
        fd, temp_path = tempfile.mkstemp(dir=directory or None, prefix=f".{name}.")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(content)
            for attempt in range(50):
                try:
                    os.replace(temp_path, path)
                    break
                except PermissionError:
                    # Windows: a reader has the target open; it is released within milliseconds.
                    if attempt == 49:
                        raise
                    time.sleep(0.02)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temp_path)
            raise

    @staticmethod
    def _der_to_pem(der_bytes, pem_type="CERTIFICATE"):
        """Convert DER-encoded bytes to PEM string."""
        b64 = base64.b64encode(der_bytes).decode("ascii")
        lines = [b64[i : i + 64] for i in range(0, len(b64), 64)]
        return (
            f"-----BEGIN {pem_type}-----\n"
            + "\n".join(lines)
            + f"\n-----END {pem_type}-----\n"
        )

    def _write_ca_chain(self, ks_certs, ts_certs, ca_chain_path):
        """Writes CA chain PEM from keystore and truststore certificates."""
        ca_chain = ""
        for cert_der in ks_certs + ts_certs:
            ca_chain += self._der_to_pem(cert_der)

        self._replace_file(ca_chain_path, ca_chain)

    def _write_client_cert(self, ks_keys, client_cert_path):
        """Writes client certificate PEM from keystore private key entries."""
        client_cert = ""
        for _, cert_chain in ks_keys:
            for cert_der in cert_chain:
                client_cert += self._der_to_pem(cert_der)

        self._replace_file(client_cert_path, client_cert)

    def _write_client_key(self, ks_keys, client_key_path):
        """Writes client private key PEM from keystore."""
        from cryptography.hazmat.primitives.serialization import (
            Encoding,
            NoEncryption,
            PrivateFormat,
            load_der_private_key,
        )

        client_key = ""
        for key_der, _ in ks_keys:
            key = load_der_private_key(key_der, password=None)
            client_key += key.private_bytes(
                Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()
            ).decode()

        self._replace_file(client_key_path, client_key)


# Error codes that name the project itself: a cached project id the server no longer knows.
_PROJECT_NOT_FOUND = 150004


def _session_went_stale(response) -> bool:
    """Whether a refusal means the cached session is stale: an unknown key, a lost project, a rejected certificate."""
    if response is None:
        return True
    if response.status_code == 401:
        return True
    if response.status_code in (403, 404):
        try:
            return response.json().get("errorCode") == _PROJECT_NOT_FOUND
        except ValueError:
            return False
    return False


# POSTs that only read, so sending one twice changes nothing. Any other POST, and every PUT and DELETE,
# is never resent once the backend may have received it. Matched against the end of the request path.
_IDEMPOTENT_POSTS = [
    re.compile(pattern)
    for pattern in (
        # A feature view's batch query with an extra filter: the query is built and returned, nothing stored.
        r"/featureview/[^/]+/version/\d+/query/batch$",
        # Ingestion estimates: computed from stored metadata, nothing stored.
        r"/storageconnectors/[^/]+/data_source/estimate-ingestion-resources$",
        # Credentials tested against the data source without storing them.
        r"/storageconnectors/[^/]+/credentials/validate$",
        # npm dependency resolution: an answer only.
        r"/libraries/npm/resolve$",
    )
]


def _retry_window() -> float | None:
    """The retry window in seconds from the environment, or None when retrying is off. Raises `ValueError` on a bad setting."""
    switch = os.environ.get(Client.RETRY_ENV, "on").strip().lower()
    if switch not in ("on", "off"):
        raise ValueError(f"{Client.RETRY_ENV} must be 'on' or 'off', got {switch!r}.")
    raw = os.environ.get(Client.RETRY_SECONDS_ENV, str(Client.RETRY_SECONDS_DEFAULT))
    try:
        seconds = float(raw)
    except ValueError:
        seconds = float("nan")
    if not (0 < seconds < float("inf")):
        raise ValueError(
            f"{Client.RETRY_SECONDS_ENV} must be a positive number of seconds, got {raw!r}."
        )
    return None if switch == "off" else seconds


def _is_resendable(method: str, path: str) -> bool:
    """Whether a call the backend may have received can be sent again: a read."""
    if method in ("GET", "HEAD"):
        return True
    return method == "POST" and any(p.search(path) for p in _IDEMPOTENT_POSTS)


def _never_sent(error: requests.exceptions.ConnectionError) -> bool:
    """Whether the connection failed before the request went out: a DNS failure, a refused connection, a connect timeout."""
    if isinstance(error, requests.exceptions.ConnectTimeout):
        return True
    cause = error.args[0] if error.args else None
    return isinstance(
        getattr(cause, "reason", None),
        (urllib3.exceptions.NewConnectionError, urllib3.exceptions.ConnectTimeoutError),
    )


def _backend_unavailable(response) -> bool:
    """A gateway error, or the HTML error page Payara serves while the application is not deployed, a 404 among them."""
    if response.status_code in (502, 503, 504):
        return True
    return (
        response.status_code >= 400
        and "text/html" in response.headers.get("Content-Type", "")
        and b"Payara" in response.content
        and b"Error report" in response.content
    )


def _log_series_end(tries: int, method: str, path: str, outcome: str) -> None:
    if tries > 1:
        _logger.warning(
            f"Backend unavailable during {method} {path}: {outcome} after {tries} tries."
        )
