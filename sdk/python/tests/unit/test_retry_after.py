"""A 503 delay affects the schedule only for an already retryable request."""

import asyncio
from email.utils import formatdate
from types import SimpleNamespace

import anyio
import httpx
import pytest

from memoria import AsyncMemoriaClient, MemoriaClient, MemoriaServerError, _http
from tests.conftest import API_KEY, BASE_URL

NOW = 1_800_000_000


@pytest.fixture(params=["sync", "async"])
def invoke(request, monkeypatch):
    delays = []

    async def sleep(delay):
        delays.append(delay)

    monkeypatch.setattr(_http, "time", SimpleNamespace(time=lambda: NOW, sleep=delays.append))
    monkeypatch.setattr(asyncio, "sleep", sleep)

    def call(*, write=False, **options):
        if request.param == "sync":
            with MemoriaClient(BASE_URL, API_KEY, **options) as client:
                if write:
                    return client.branches.create("topic")
                return client.branches.list()

        async def run():
            async with AsyncMemoriaClient(BASE_URL, API_KEY, **options) as client:
                if write:
                    return await client.branches.create("topic")
                return await client.branches.list()

        return asyncio.run(run())

    return call, delays


def test_recover_after_service_reopens(httpx_mock, invoke):
    call, delays = invoke
    attempts = []

    def respond(request):
        elapsed = sum(delays)
        attempts.append(elapsed)
        if elapsed < 5:
            return httpx.Response(503, headers={"Retry-After": "5"})
        return httpx.Response(200, json={"branches": [{"name": "main"}]})

    httpx_mock.add_callback(respond, is_reusable=True)
    assert call()[0].name == "main"
    assert attempts == [0, 5]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (formatdate(NOW + 7, usegmt=True), 7),
        ("Friday, 15-Jan-27 08:00:07 GMT", 7),
        ("Fri Jan 15 08:00:07 2027", 7),
        ("Fri, 15 Jan 2027 08:00:07 GMT, 10", 0.5),
        ("Fri, 15 Jan 2027 08:00:07 INVALID", 0.5),
        ("Fri, 15 Jan 2027 08:00:07 GMT nonsense", 0.5),
        ("Fri, 31 Feb 2027 08:00:07 GMT", 0.5),
        (formatdate(NOW - 1, usegmt=True), 0.5),
        ("0", 0.5),
        ("-1", 0.5),
        ("1.5", 0.5),
        ("bad-date", 0.5),
        (" 003 ", 3),
    ],
)
def test_delay_and_exponential_floor(httpx_mock, invoke, value, expected):
    call, delays = invoke
    for header in (value, "0"):
        httpx_mock.add_response(status_code=503, headers={"Retry-After": header})
    httpx_mock.add_response(json=[])
    assert call(max_retries=2) == []
    assert delays == [expected, 1.0]


@pytest.mark.parametrize(
    "value", ["6", pytest.param("9" * 5000, id="huge"), formatdate(NOW + 6, usegmt=True)]
)
def test_long_wait_surfaces_original_failure(httpx_mock, invoke, value):
    call, delays = invoke
    httpx_mock.add_response(
        status_code=503, headers={"Retry-After": value}, json={"detail": "busy"}, is_reusable=True
    )
    with pytest.raises(MemoriaServerError, match="busy") as exc:
        call(timeout=5)
    assert exc.value.status_code == 503
    assert not delays
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize(("seconds", "retry"), [(1, True), (2, True), (3, False)])
def test_late_retry_after_with_backoff_longer_than_timeout(httpx_mock, invoke, seconds, retry):
    call, delays = invoke
    # The third retry already waits 2s. All three hints exceed the request
    # timeout, but only the 3s hint would extend that wait.
    httpx_mock.add_response(status_code=502)
    httpx_mock.add_response(status_code=502)
    httpx_mock.add_response(
        status_code=503, headers={"Retry-After": str(seconds)}, json={"detail": "maintenance"}
    )
    httpx_mock.add_response(json={"branches": [{"name": "main"}]}, is_optional=not retry)

    if retry:
        assert call(timeout=0.75, max_retries=3)[0].name == "main"
        assert delays == [0.5, 1.0, 2.0]
        assert len(httpx_mock.get_requests()) == 4
    else:
        with pytest.raises(MemoriaServerError, match="maintenance") as exc:
            call(timeout=0.75, max_retries=3)
        assert exc.value.status_code == 503
        assert delays == [0.5, 1.0]
        assert len(httpx_mock.get_requests()) == 3


@pytest.mark.parametrize("options", [{"write": True}, {"max_retries": 0}])
def test_header_does_not_enable_retries(httpx_mock, invoke, options):
    call, delays = invoke
    httpx_mock.add_response(status_code=503, headers={"Retry-After": "5"})
    with pytest.raises(MemoriaServerError):
        call(**options)
    assert not delays
    assert len(httpx_mock.get_requests()) == 1


def test_only_503_extends_delay_and_only_before_another_attempt(httpx_mock, invoke):
    call, delays = invoke
    for status in (502, 503, 503):
        httpx_mock.add_response(status_code=status, headers={"Retry-After": "3"})
    with pytest.raises(MemoriaServerError):
        call(max_retries=2, timeout=3)
    assert delays == [0.5, 3]
    assert len(httpx_mock.get_requests()) == 3


def test_repeated_headers_are_ambiguous(httpx_mock, invoke):
    call, delays = invoke
    httpx_mock.add_response(status_code=503, headers=[("Retry-After", "5"), ("Retry-After", "6")])
    httpx_mock.add_response(json=[])
    assert call() == []
    assert delays == [0.5]


def test_retry_after_under_trio(httpx_mock, monkeypatch):
    delays = []

    async def sleep(delay):
        delays.append(delay)

    monkeypatch.setattr(anyio, "sleep", sleep)
    httpx_mock.add_response(status_code=503, headers={"Retry-After": "3"})
    httpx_mock.add_response(json=[])

    async def run():
        async with AsyncMemoriaClient(BASE_URL, API_KEY, max_retries=1) as client:
            assert await client.branches.list() == []

    anyio.run(run, backend="trio")
    assert delays == [3]
    assert len(httpx_mock.get_requests()) == 2
