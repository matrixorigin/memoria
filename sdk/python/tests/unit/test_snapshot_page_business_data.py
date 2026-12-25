"""Snapshot pages keep business metadata associated with the corresponding row."""

from datetime import datetime, timezone

import pytest
from pytest_httpx import HTTPXMock

from memoria import AsyncMemoriaClient, MemoriaClient

BASE_URL = "https://memoria.invalid"
API_KEY = "test-only"


@pytest.mark.asyncio
@pytest.mark.parametrize("envelope", ["snapshots", "items", "legacy"])
@pytest.mark.parametrize("asynchronous", [False, True])
async def test_snapshot_page_preserves_business_metadata(
    httpx_mock: HTTPXMock, envelope: str, asynchronous: bool
) -> None:
    descriptions = (
        [None, None, None]
        if envelope == "snapshots"
        else ["  月度结算\n📊\n ", "", None]
    )
    rows = [
        {
            "name": "monthly-close",
            "created_at": "2026-12-20T12:00:00+00:00",
            "description": descriptions[0],
            "memory_count": 12,
        },
        {
            "name": "empty-period",
            "created_at": "2026-12-19T23:30:00+00:00",
            "description": descriptions[1],
            "memory_count": 0,
        },
        {
            "name": "archived-import",
            "created_at": None,
            "description": descriptions[2],
            "memory_count": None,
        },
    ]
    payload = (
        rows
        if envelope == "legacy"
        else {envelope: rows, "total": 3, "has_more": False}
    )
    httpx_mock.add_response(method="GET", json=payload)

    if asynchronous:
        async with AsyncMemoriaClient(
            base_url=BASE_URL, api_key=API_KEY, max_retries=0
        ) as client:
            snapshots = await client.snapshots.list()
    else:
        with MemoriaClient(base_url=BASE_URL, api_key=API_KEY, max_retries=0) as client:
            snapshots = client.snapshots.list()

    assert [
        (snap.name, snap.created_at, snap.description, snap.memory_count)
        for snap in snapshots
    ] == [
        (
            "monthly-close",
            datetime(2026, 12, 20, 12, tzinfo=timezone.utc),
            descriptions[0],
            12,
        ),
        (
            "empty-period",
            datetime(2026, 12, 19, 23, 30, tzinfo=timezone.utc),
            descriptions[1],
            0,
        ),
        ("archived-import", None, descriptions[2], None),
    ]
    requests = httpx_mock.get_requests()
    assert len(requests) == 1
    assert requests[0].method == "GET"
    assert requests[0].url.path == "/v1/snapshots"
