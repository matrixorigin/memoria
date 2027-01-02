"""Shared HTTP transport base for MemoriaClient and AsyncMemoriaClient.

Architecture:
  _HttpTransport   — URL building, header injection, error mapping, retry logic
      MemoriaClient       — wraps httpx.Client        (sync)
      AsyncMemoriaClient  — wraps httpx.AsyncClient   (async)

Only ``_request`` / ``_arequest`` differ between the two subclasses.
All business logic (URL, params, body, response parsing) lives in Resource classes
that call ``self._client._request(...)`` or ``await self._client._arequest(...)``.
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from datetime import timezone
from email.utils import parsedate_to_datetime
from typing import Any

import anyio
import httpx

from .exceptions import (
    MemoriaAPIError,
    MemoriaAuthError,
    MemoriaConnectionError,
    MemoriaForbiddenError,
    MemoriaNotFoundError,
    MemoriaResponseError,
    MemoriaServerError,
    MemoriaUnprocessableError,
    MemoriaValidationError,
)

try:
    from importlib.metadata import version as _pkg_version

    _VERSION: str = _pkg_version("memoria-client")
except Exception:
    _VERSION = "dev"

_DEFAULT_TIMEOUT = 30.0
_DEFAULT_MAX_RETRIES = 3

# For idempotent methods, repeating the request cannot create anything, so every
# 5xx that suggests a transient fault is retried.
#
# For non-idempotent methods there is no status code that proves the server did
# *not* process the request: a gateway can return 504 while the upstream keeps
# going and commits, and 502/503 can follow a commit if the upstream dies right
# after writing. Without an idempotency key there is no way to retry such a
# write safely, so by default we do not — the caller sees the error and decides.
# Callers who would rather risk a duplicate than surface a transient failure can
# opt in with ``retry_unsafe_writes=True``.
_RETRY_STATUS_SAFE = {500, 502, 503, 504}       # idempotent methods: GET/HEAD/PUT/DELETE
_RETRY_STATUS_UNSAFE = {502, 503, 504}           # non-idempotent methods, opt-in only

# HTTP methods where repeating the request is guaranteed not to cause side-effects.
_IDEMPOTENT_METHODS = {"GET", "HEAD", "PUT", "DELETE", "OPTIONS", "TRACE"}


def _is_idempotent(method: str, idempotent: bool | None) -> bool:
    """Whether repeating this request is safe.

    The HTTP verb is only a default: an endpoint can be non-idempotent despite
    using an idempotent-looking method, so callers may override. PUT
    /v1/memories/{id}/correct is the case in point — the server mints a new
    record and supersedes the old one, so a replay either 404s on the
    already-superseded memory or creates a second replacement.
    """
    if idempotent is not None:
        return idempotent
    return method.upper() in _IDEMPOTENT_METHODS


def _should_retry(
    method: str,
    status_code: int,
    retry_unsafe_writes: bool = False,
    idempotent: bool | None = None,
) -> bool:
    if _is_idempotent(method, idempotent):
        return status_code in _RETRY_STATUS_SAFE
    return retry_unsafe_writes and status_code in _RETRY_STATUS_UNSAFE


def _should_retry_network_error(
    method: str,
    exc: Exception,
    retry_unsafe_writes: bool = False,
    idempotent: bool | None = None,
) -> bool:
    """Failures before sending the request are safe to retry for any method.

    Connection establishment and pool acquisition failures cannot have sent the
    request. Other retryable failures require idempotency or explicit unsafe
    write opt-in: a read timeout, dropped connection or disconnect-before-response
    may mean the server processed the request and only the response was lost.
    """
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)):
        return True
    retryable = isinstance(
        exc,
        (
            httpx.TimeoutException,
            httpx.NetworkError,
            httpx.ProtocolError,
            httpx.ProxyError,
            httpx.DecodingError,
        ),
    )
    if _is_idempotent(method, idempotent):
        return retryable
    return retry_unsafe_writes and retryable


def _build_headers(api_key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "User-Agent": f"memoria-python/{_VERSION}",
    }


_HTTP_STATUS_TEXTS: dict[int, str] = {
    400: "Bad Request",
    401: "Unauthorized",
    403: "Forbidden",
    404: "Not Found",
    409: "Conflict",
    422: "Unprocessable Entity",
    429: "Too Many Requests",
    500: "Internal Server Error",
    502: "Bad Gateway",
    503: "Service Unavailable",
    504: "Gateway Timeout",
}


def _has_json_media_type(resp: httpx.Response) -> bool:
    media_type: str = str(resp.headers.get("content-type", "")).partition(";")[0].strip().lower()
    subtype = media_type.partition("/")[2]
    return subtype == "json" or subtype.endswith("+json")


def _is_empty_success(resp: httpx.Response, reject_empty_json: bool) -> bool:
    # The public delete methods return None for a completed deletion. A queued
    # request cannot establish that outcome and must not be replayed.
    if resp.status_code == 202 and resp.request.method == "DELETE":
        raise MemoriaResponseError("HTTP 202: deletion accepted but completion is unconfirmed")
    if resp.status_code == 204:
        return True
    if resp.content:
        return False
    # Opted-in resources must distinguish a truncated JSON document from
    # an intentional no-content response. Use the existing decoder and retries.
    return not (reject_empty_json and resp.status_code == 200 and _has_json_media_type(resp))


def _decode_success_body(resp: httpx.Response) -> Any:
    """Decode once, preserving legacy text confirmations and JSON retry handling."""
    try:
        data = resp.json()
    except Exception:
        if _has_json_media_type(resp):
            raise
        return resp.text

    # Named deletes return None, so their callers cannot inspect a failure receipt.
    if resp.request.method == "DELETE" and isinstance(data, dict):
        if data.get("success") is False or data.get("ok") is False or data.get("error"):
            raise MemoriaResponseError("Invalid delete response: server reported a failure")
    return data


def _map_error(resp: httpx.Response) -> MemoriaAPIError:
    """Convert an error HTTP response to the appropriate exception subclass."""
    try:
        detail = resp.json().get("detail")
        if detail is None or detail == "":
            detail = resp.text
    except Exception:
        detail = resp.text
    if not isinstance(detail, str):
        detail = json.dumps(detail, ensure_ascii=False, separators=(",", ":"))
    if not detail or detail.isspace():
        # Preserve existing SDK messages. MemoriaAPIError already includes the status code.
        detail = (
            _HTTP_STATUS_TEXTS.get(resp.status_code)
            or httpx.codes.get_reason_phrase(resp.status_code)
            or "Empty response body"
        )
    sc = resp.status_code
    if sc == 401:
        return MemoriaAuthError(sc, detail)
    if sc == 403:
        return MemoriaForbiddenError(sc, detail)
    if sc == 404:
        return MemoriaNotFoundError(sc, detail)
    if sc == 422:
        return MemoriaUnprocessableError(sc, detail)
    if sc >= 500:
        return MemoriaServerError(sc, detail)
    return MemoriaAPIError(sc, detail)



async def _async_backoff(attempt: int) -> None:
    await _async_sleep(_backoff(attempt))


async def _async_sleep(delay: float) -> None:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        # HTTPX can also run under Trio, without an asyncio event loop.
        await anyio.sleep(delay)
    else:
        await asyncio.sleep(delay)


def _backoff(attempt: int) -> float:
    """Exponential backoff: 0.5s, 1s, 2s, …"""
    return 0.5 * float(2**attempt)


# The mail date parser also accepts arbitrary time zones and trailing text.
# Restrict it to a single HTTP date (IMF-fixdate, RFC 850 or asctime).
_DAY = r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)"
_LONG_DAY = r"(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)"
_MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
_CLOCK = r"[0-9]{2}:[0-9]{2}:[0-9]{2}"
_HTTP_DATE = re.compile(
    rf"{_DAY}, [0-9]{{2}} {_MONTH} [0-9]{{4}} {_CLOCK} GMT"
    rf"|{_LONG_DAY}, [0-9]{{2}}-{_MONTH}-[0-9]{{2}} {_CLOCK} GMT"
    rf"|{_DAY} {_MONTH} [ 0-9][0-9] {_CLOCK} [0-9]{{4}}"
)


def _retry_delay(resp: httpx.Response, attempt: int, timeout: float) -> float:
    """Apply Retry-After only once the caller has allowed another attempt."""
    delay = _backoff(attempt)
    if resp.status_code != 503:
        return delay
    values = resp.headers.get_list("Retry-After")
    if len(values) != 1:
        return delay
    value = values[0].strip()
    if value.isascii() and value.isdigit():
        # Huge decimal values become infinity and exceed the finite timeout.
        requested = float(value)
    else:
        if not _HTTP_DATE.fullmatch(value):
            return delay
        try:
            when = parsedate_to_datetime(value)
            if when.tzinfo is None:  # The obsolete asctime HTTP-date is UTC.
                when = when.replace(tzinfo=timezone.utc)
            requested = when.timestamp() - time.time()
        except (TypeError, ValueError, OverflowError, OSError):
            return delay

    # Do not retry early or let a server impose an unbounded extra wait.
    if requested > max(timeout, delay):
        raise _map_error(resp)
    return max(delay, requested)


class _HttpTransport:
    """Shared state and helpers. Subclasses provide the actual HTTP call."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        timeout: float = _DEFAULT_TIMEOUT,
        max_retries: int = _DEFAULT_MAX_RETRIES,
        retry_unsafe_writes: bool = False,
    ) -> None:
        if not isinstance(api_key, str) or not api_key:
            raise MemoriaValidationError("api_key must be a non-empty string")
        try:
            valid_timeout = (
                type(timeout) in (int, float) and timeout > 0 and math.isfinite(timeout)
            )
        except OverflowError:
            valid_timeout = False
        if not valid_timeout:
            raise MemoriaValidationError("timeout must be a positive finite number")
        try:
            parsed_base_url = httpx.URL(base_url) if type(base_url) is str else None
        except (httpx.InvalidURL, UnicodeError):
            parsed_base_url = None
        parsed_port = parsed_base_url.port if parsed_base_url is not None else None
        if (
            parsed_base_url is None
            or parsed_base_url.scheme not in ("http", "https")
            or bool(parsed_base_url.userinfo)
            or not parsed_base_url.host
            or not parsed_base_url.is_absolute_url
            or "?" in base_url
            or "#" in base_url
            or (parsed_port is not None and not 1 <= parsed_port <= 65535)
        ):
            raise MemoriaValidationError(
                "base_url must be an absolute HTTP URL with a valid port "
                "and no credentials, query or fragment"
            )
        if type(max_retries) is not int or max_retries < 0:
            raise MemoriaValidationError("max_retries must be a non-negative integer")
        if type(retry_unsafe_writes) is not bool:
            raise MemoriaValidationError("retry_unsafe_writes must be a boolean")
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._timeout = timeout
        self._max_retries = max_retries
        self._retry_unsafe_writes = retry_unsafe_writes
        self._headers = _build_headers(api_key)

    def _url(self, path: str) -> str:
        return self._base_url + path

    def _build_request(
        self,
        client: httpx.Client | httpx.AsyncClient,
        method: str,
        path: str,
        params: dict[str, Any] | None,
        payload: Any,
    ) -> httpx.Request:
        # Encode once before backoff can let caller-owned lists or metadata change.
        # The SDK only sends buffered JSON or empty bodies, both replayable.
        return client.build_request(
            method,
            self._url(path),
            params={k: v for k, v in (params or {}).items() if v is not None},
            json=payload,
            timeout=self._timeout,
        )

    # ------------------------------------------------------------------
    # Sync transport
    # ------------------------------------------------------------------

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        idempotent: bool | None = None,
        reject_empty_json: bool = False,
    ) -> Any:
        """Execute a synchronous HTTP request with retry logic.

        Retry policy:
          - idempotent methods (GET/HEAD/PUT/DELETE): 500/502/503/504 and any
            transport error are retried
          - non-idempotent methods (POST/PATCH): HTTP status and ambiguous
            transport failures are not retried without ``retry_unsafe_writes=True``
          - ConnectError/ConnectTimeout/PoolTimeout: retried within the configured
            budget even for writes; the request has not been sent
        """
        client: httpx.Client = self._http  # type: ignore[attr-defined]
        request = self._build_request(client, method, path, params, json)
        last_exc: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                resp = client.send(request)
            # DecodingError is outside TransportError: corrupt compressed response
            # bytes fail while HTTPX reads the body. The request may have committed,
            # so preserve the same idempotency/unsafe-write retry boundary.
            except (httpx.TransportError, httpx.DecodingError) as exc:
                last_exc = exc
                if attempt < self._max_retries and _should_retry_network_error(
                    method, exc, self._retry_unsafe_writes, idempotent
                ):
                    time.sleep(_backoff(attempt))
                    continue
                raise MemoriaConnectionError(str(exc)) from exc

            if resp.is_success:
                if _is_empty_success(resp, reject_empty_json):
                    return None
                try:
                    return _decode_success_body(resp)
                except ValueError as exc:
                    # The response was received, so a write may already
                    # have committed. Only safe requests or explicit
                    # unsafe-write opt-in may replay it.
                    if attempt < self._max_retries and (
                        _is_idempotent(method, idempotent) or self._retry_unsafe_writes
                    ):
                        time.sleep(_backoff(attempt))
                        continue
                    raise MemoriaConnectionError(
                        "Invalid JSON response from Memoria API"
                    ) from exc

            if (
                _should_retry(method, resp.status_code, self._retry_unsafe_writes, idempotent)
                and attempt < self._max_retries
            ):
                time.sleep(_retry_delay(resp, attempt, self._timeout))
                continue

            raise _map_error(resp)

        # should not reach here, but satisfy type checker
        if last_exc:
            raise MemoriaConnectionError(str(last_exc)) from last_exc
        raise MemoriaConnectionError("request failed after retries")

    # ------------------------------------------------------------------
    # Async transport
    # ------------------------------------------------------------------

    async def _arequest(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        idempotent: bool | None = None,
        reject_empty_json: bool = False,
    ) -> Any:
        """Execute an asynchronous HTTP request with retry logic.

        Same retry policy as _request — see its docstring for details.
        """
        client: httpx.AsyncClient = self._ahttp  # type: ignore[attr-defined]
        request = self._build_request(client, method, path, params, json)
        last_exc: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                resp = await client.send(request)
            # See the sync path for compressed response decoding and replay safety.
            except (httpx.TransportError, httpx.DecodingError) as exc:
                last_exc = exc
                if attempt < self._max_retries and _should_retry_network_error(
                    method, exc, self._retry_unsafe_writes, idempotent
                ):
                    await _async_backoff(attempt)
                    continue
                raise MemoriaConnectionError(str(exc)) from exc

            if resp.is_success:
                if _is_empty_success(resp, reject_empty_json):
                    return None
                try:
                    return _decode_success_body(resp)
                except ValueError as exc:
                    # The response was received, so a write may already
                    # have committed. Only safe requests or explicit
                    # unsafe-write opt-in may replay it.
                    if attempt < self._max_retries and (
                        _is_idempotent(method, idempotent) or self._retry_unsafe_writes
                    ):
                        await _async_backoff(attempt)
                        continue
                    raise MemoriaConnectionError(
                        "Invalid JSON response from Memoria API"
                    ) from exc

            if (
                _should_retry(method, resp.status_code, self._retry_unsafe_writes, idempotent)
                and attempt < self._max_retries
            ):
                await _async_sleep(_retry_delay(resp, attempt, self._timeout))
                continue

            raise _map_error(resp)

        if last_exc:
            raise MemoriaConnectionError(str(last_exc)) from last_exc
        raise MemoriaConnectionError("request failed after retries")
