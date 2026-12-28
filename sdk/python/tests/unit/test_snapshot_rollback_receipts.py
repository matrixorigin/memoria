"""Check snapshot rollback acknowledgements without replaying a write."""

from typing import Any

import pytest
from pytest_httpx import HTTPXMock

from memoria import AsyncMemoriaClient, MemoriaClient, MemoriaResponseError
from tests.conftest import API_KEY, BASE_URL

NAME = "backup_2026"
RESULT = f"Rolled back to snapshot '{NAME}'"


async def _rollback(asynchronous: bool, name: str = NAME) -> None:
    if asynchronous:
        async with AsyncMemoriaClient(BASE_URL, API_KEY, max_retries=2) as client:
            await client.snapshots.rollback(name)
    else:
        with MemoriaClient(BASE_URL, API_KEY, max_retries=2) as sync_client:
            sync_client.snapshots.rollback(name)


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("echo", ["月结_Q1", "月结_q1"], ids=["exact", "case-mismatch"])
async def test_rollback_requires_exact_unicode_display_name(
    httpx_mock: HTTPXMock, asynchronous: bool, echo: str
) -> None:
    name = "月结_Q1"
    httpx_mock.add_response(
        method="POST",
        url=f"{BASE_URL}/v1/snapshots/{name}/rollback",
        json={"result": f"Rolled back to snapshot '{echo}'"},
    )
    if echo == name:
        await _rollback(asynchronous, name)
    else:
        with pytest.raises(MemoriaResponseError, match="snapshot rollback"):
            await _rollback(asynchronous, name)
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize(
    "response",
    [
        {"text": "<html>maintenance</html>"},
        {"json": []},
        {"json": {}},
        {"json": {"error": "not restored"}},
        {"json": {"result": "Rolled back to snapshot 'other'"}},
        {"json": {"result": RESULT + " failed"}},
        {"json": {"result": RESULT, "error": "not restored"}},
        {"json": {"status": "ok", "result": "not restored"}},
    ],
)
async def test_reject_unconfirmed_rollback(
    httpx_mock: HTTPXMock, asynchronous: bool, response: dict[str, Any]
) -> None:
    httpx_mock.add_response(**response)
    with pytest.raises(MemoriaResponseError, match="snapshot rollback") as exc:
        await _rollback(asynchronous)
    assert NAME not in str(exc.value)
    assert "not restored" not in str(exc.value)
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize(
    "response",
    [
        {"json": {"result": RESULT}},
        {"json": {"status": "ok"}},
        {"status_code": 204},
        {"content": b""},
        {"content": b"null", "headers": {"content-type": "application/json"}},
    ],
)
async def test_accept_known_rollback_replies(
    httpx_mock: HTTPXMock, asynchronous: bool, response: dict[str, Any]
) -> None:
    httpx_mock.add_response(**response)
    await _rollback(asynchronous)
    assert len(httpx_mock.get_requests()) == 1
