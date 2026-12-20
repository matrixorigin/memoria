"""Native SDK coverage for safe and ambiguous branch merge failures."""

import json

import httpx
import pytest

from memoria import AsyncMemoriaClient, MemoriaClient
from memoria.exceptions import MemoriaConnectionError, MemoriaServerError

BRANCH = "release & qa"
REQUEST_PATH = b"/v1/branches/release%20%26%20qa/merge"


@pytest.fixture
def sync_client():
    with MemoriaClient("http://example.test", "test-key", max_retries=1) as client:
        yield client


@pytest.fixture
async def async_client():
    async with AsyncMemoriaClient("http://example.test", "test-key", max_retries=1) as client:
        yield client


def assert_requests(mock, strategy, count):
    requests = mock.get_requests()
    assert len(requests) == count
    for request in requests:
        assert request.method == "POST"
        assert request.url.raw_path == REQUEST_PATH
        assert json.loads(request.content) == {"strategy": strategy}


def register_failure(mock, response):
    if response is None:
        mock.add_exception(httpx.ReadTimeout("response was lost"))
    else:
        mock.add_response(status_code=response, json={"detail": "synthetic failure"})


@pytest.mark.parametrize("strategy", ["accept", "replace"])
def test_sync_merge_can_retry_connection_establishment(sync_client, httpx_mock, strategy):
    httpx_mock.add_exception(httpx.ConnectError("connection never established"))
    httpx_mock.add_response(status_code=204)
    assert sync_client.branches.merge(BRANCH, strategy=strategy) is None
    assert_requests(httpx_mock, strategy, 2)


@pytest.mark.parametrize("strategy", ["accept", "replace"])
async def test_async_merge_can_retry_connection_establishment(async_client, httpx_mock, strategy):
    httpx_mock.add_exception(httpx.ConnectError("connection never established"))
    httpx_mock.add_response(status_code=204)
    assert await async_client.branches.merge(BRANCH, strategy=strategy) is None
    assert_requests(httpx_mock, strategy, 2)


@pytest.mark.parametrize("strategy", ["accept", "replace"])
@pytest.mark.parametrize(
    ("response", "error"), [(None, MemoriaConnectionError), (503, MemoriaServerError)]
)
def test_sync_merge_does_not_replay_ambiguous_results(
    sync_client, httpx_mock, strategy, response, error
):
    register_failure(httpx_mock, response)
    with pytest.raises(error):
        sync_client.branches.merge(BRANCH, strategy=strategy)
    assert_requests(httpx_mock, strategy, 1)


@pytest.mark.parametrize("strategy", ["accept", "replace"])
@pytest.mark.parametrize(
    ("response", "error"), [(None, MemoriaConnectionError), (503, MemoriaServerError)]
)
async def test_async_merge_does_not_replay_ambiguous_results(
    async_client, httpx_mock, strategy, response, error
):
    register_failure(httpx_mock, response)
    with pytest.raises(error):
        await async_client.branches.merge(BRANCH, strategy=strategy)
    assert_requests(httpx_mock, strategy, 1)
