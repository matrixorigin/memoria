"""Observation time and record creation time are distinct business fields."""

from datetime import datetime, timedelta, timezone

import pytest
from pytest_httpx import HTTPXMock

from memoria import AsyncMemoriaClient, MemoriaClient

BASE_URL = "https://memoria.invalid"
API_KEY = "local-test-only"
OBSERVED = "2026-11-10T08:15:20.123456789+05:30"
CREATED = "2026-11-12T01:02:03.005Z"
EXPECTED_OBSERVED = datetime(
    2026, 11, 10, 8, 15, 20, 123456,
    tzinfo=timezone(timedelta(hours=5, minutes=30)),
)
EXPECTED_CREATED = datetime(2026, 11, 12, 1, 2, 3, 5000, tzinfo=timezone.utc)


@pytest.mark.asyncio
@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize(
    ("fields", "expected_observed", "expected_created"),
    [
        ({"observed_at": OBSERVED, "created_at": CREATED}, EXPECTED_OBSERVED, EXPECTED_CREATED),
        ({"observed_at": None, "created_at": CREATED}, None, EXPECTED_CREATED),
        ({"observed_at": OBSERVED}, EXPECTED_OBSERVED, None),
    ],
    ids=["distinct-timestamps", "unknown-observation", "missing-creation"],
)
async def test_list_preserves_distinct_business_timestamps(
    httpx_mock: HTTPXMock,
    asynchronous: bool,
    fields: dict[str, str | None],
    expected_observed: datetime | None,
    expected_created: datetime | None,
) -> None:
    httpx_mock.add_response(
        method="GET",
        json={
            "items": [
                {
                    "memory_id": "a" * 32,
                    "content": "库存盘点于记录入库前完成。",
                    **fields,
                }
            ],
            "next_cursor": None,
        },
    )

    if asynchronous:
        async with AsyncMemoriaClient(
            base_url=BASE_URL, api_key=API_KEY, max_retries=0
        ) as client:
            page = await client.memories.list()
    else:
        with MemoriaClient(base_url=BASE_URL, api_key=API_KEY, max_retries=0) as client:
            page = client.memories.list()

    assert len(page.items) == 1
    item = page.items[0]
    assert item.observed_at == expected_observed
    assert item.created_at == expected_created
    assert item.content == "库存盘点于记录入库前完成。"
    assert len(httpx_mock.get_requests()) == 1
