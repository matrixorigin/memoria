"""Checkout and rollback must not replay an ambiguously completed mutation."""

import httpx
import pytest
from pytest_httpx import HTTPXMock

from memoria import AsyncMemoriaClient, MemoriaClient
from memoria.exceptions import MemoriaConnectionError, MemoriaServerError

BASE_URL = "http://localhost:8100"
API_KEY = "test-key"
NAME = "release & qa"
OPERATIONS = [
    ("branches", "checkout", b"/v1/branches/release%20%26%20qa/checkout"),
    ("snapshots", "rollback", b"/v1/snapshots/release%20%26%20qa/rollback"),
]
FAILURES = [
    (httpx.ReadTimeout, MemoriaConnectionError),
    (httpx.RemoteProtocolError, MemoriaConnectionError),
    (503, MemoriaServerError),
]


def register_failure(mock: HTTPXMock, fault: int | type[httpx.TransportError]) -> None:
    if isinstance(fault, int):
        mock.add_response(status_code=fault, json={"detail": "synthetic failure"})
    else:
        mock.add_exception(fault("response was lost"))


def assert_single_mutation(mock: HTTPXMock, path: bytes) -> None:
    requests = mock.get_requests()
    assert len(requests) == 1
    assert requests[0].method == "POST"
    assert requests[0].url.raw_path == path
    assert requests[0].content == b"{}"


@pytest.mark.parametrize(("resource", "method", "path"), OPERATIONS)
@pytest.mark.parametrize(("fault", "error"), FAILURES)
def test_sync_branch_state_mutation_is_not_replayed(
    httpx_mock: HTTPXMock, resource: str, method: str, path: bytes,
    fault: int | type[httpx.TransportError], error: type[Exception],
) -> None:
    register_failure(httpx_mock, fault)
    with MemoriaClient(BASE_URL, API_KEY, max_retries=2) as client, pytest.raises(error):
        getattr(getattr(client, resource), method)(NAME)
    assert_single_mutation(httpx_mock, path)


@pytest.mark.parametrize(("resource", "method", "path"), OPERATIONS)
@pytest.mark.parametrize(("fault", "error"), FAILURES)
async def test_async_branch_state_mutation_is_not_replayed(
    httpx_mock: HTTPXMock, resource: str, method: str, path: bytes,
    fault: int | type[httpx.TransportError], error: type[Exception],
) -> None:
    register_failure(httpx_mock, fault)
    async with AsyncMemoriaClient(BASE_URL, API_KEY, max_retries=2) as client:
        with pytest.raises(error):
            await getattr(getattr(client, resource), method)(NAME)
    assert_single_mutation(httpx_mock, path)
