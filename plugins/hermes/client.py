"""Small REST adapter: no implicit retries for potentially committed mutations."""

import json
import threading
import time
from datetime import UTC
from email.utils import parsedate_to_datetime

import httpx


def _retry_after(value: str) -> float:
    """Bound a retryable response's delay to the outbox's 24-hour limit."""
    try:
        delay = float(value)
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
            # Obsolete asctime HTTP dates omit a zone but still mean UTC.
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=UTC)
            delay = retry_at.timestamp() - time.time()
        except (TypeError, ValueError, OverflowError, OSError):
            return 0
    return min(86400, max(0, delay))


class APIError(Exception):
    def __init__(
        self,
        code: str,
        *,
        uncertain: bool = False,
        retryable: bool = False,
        retry_after: float = 0,
        failure_kind: str = "",
    ):
        super().__init__(code)
        self.code, self.uncertain, self.retryable = code, uncertain, retryable
        self.retry_after = retry_after
        self.failure_kind = failure_kind or ("unknown" if uncertain else "rejected")


class Client:
    def __init__(self, url: str, key: str, timeout: float, *, transport=None):
        self._lock = threading.Lock()
        self._active = 0
        self._closing = False
        self._closed = False
        self.on_success = None
        self.http = httpx.Client(
            base_url=url.rstrip("/"),
            headers={"Authorization": f"Bearer {key}"},
            timeout=timeout,
            follow_redirects=False,
            transport=transport,
        )

    def request(self, method: str, path: str, *, timeout=None, **kwargs):
        with self._lock:
            if self._closing:
                raise APIError("client_closed")
            self._active += 1
        try:
            result = self._request(method, path, timeout=timeout, **kwargs)
            if self.on_success:
                self.on_success()
            return result
        finally:
            with self._lock:
                self._active -= 1
                if self._closing and not self._active and not self._closed:
                    self.http.close()
                    self._closed = True

    def _request(self, method: str, path: str, *, timeout=None, **kwargs):
        mutation = method in {"POST", "PUT", "DELETE"} and path != "/v1/memories/retrieve"
        try:
            # Limit untrusted response bodies before JSON decoding.
            with self.http.stream(
                method, path, timeout=timeout or self.http.timeout, **kwargs
            ) as r:
                # Accepted writes can still fail. Keep the outbox payload for
                # reconciliation and never report completion or replay the write.
                if mutation and r.status_code == 202:
                    raise APIError("http_202", uncertain=True)
                if not 200 <= r.status_code < 300:
                    code = {
                        401: "authentication_failed",
                        403: "permission_denied",
                        404: "not_found",
                        429: "rate_limited",
                    }.get(r.status_code, f"http_{r.status_code}")
                    deduplicated = (
                        method == "POST"
                        and path == "/v1/observe/deduplicated"
                        and r.headers.get("X-Memoria-Observe-Deduplicated") == "1"
                    )
                    if method == "POST" and path == "/v1/observe/deduplicated":
                        if r.status_code == 404 and not deduplicated:
                            code = "capture_dedup_endpoint_unavailable"
                        elif (
                            r.status_code == 503
                            and deduplicated
                            and r.headers.get("X-Memoria-Observe-Error") == "extraction_unavailable"
                        ):
                            # This route-specific server marker certifies extraction
                            # failed before any persistence. Generic 503s remain unknown.
                            raise APIError(
                                "observe_extraction_unavailable",
                                retryable=True,
                                retry_after=_retry_after(r.headers.get("Retry-After", "")),
                            )
                    raise APIError(
                        code,
                        uncertain=mutation and r.status_code >= 500,
                        retryable=r.status_code == 429,
                        retry_after=_retry_after(r.headers.get("Retry-After", ""))
                        if r.status_code == 429
                        else 0,
                    )
                body = bytearray()
                for chunk in r.iter_bytes():
                    body.extend(chunk)
                    if len(body) > 1024 * 1024:
                        raise APIError("response_too_large", uncertain=mutation)
                # delete_memory confirms deletion only with an empty 204 response.
                if (
                    method == "DELETE"
                    and path.startswith("/v1/memories/")
                    and (r.status_code != 204 or body)
                ):
                    raise APIError("invalid_delete_response", uncertain=True)
                if not body:
                    return None
                try:
                    return json.loads(body)
                except (ValueError, UnicodeError):
                    raise APIError("invalid_response", uncertain=mutation) from None
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            raise APIError("connection_failed", retryable=True, failure_kind="not_sent") from None
        except httpx.HTTPError:
            raise APIError(
                "network_result_unknown" if mutation else "network_failed", uncertain=mutation
            ) from None

    def close(self):
        with self._lock:
            self._closing = True
            if not self._active and not self._closed:
                self.http.close()
                self._closed = True
