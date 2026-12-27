"""Full-text search preserves normal JSON metadata values and their types."""

import json

import pytest

from memoria import AsyncMemoriaClient, MemoriaClient

BASE_URL = "https://memoria.invalid"
FULLTEXT_URL = f"{BASE_URL}/v1/memories/fulltext-search"
QUERY = "release notes"
FILTER_CASES = [
    {"revision": 0, "draft": False, "label": "", "code": "0", "cost": 0.0},
    {"revision": 2, "draft": True, "label": "发布", "code": "002", "cost": 1.25},
]


def canonical_json(value):
    # Python treats False == 0 and True == 1; comparing JSON representations
    # catches accidental coercion between these distinct JSON type families.
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def prepare_response(httpx_mock, filters):
    metadata = {
        **filters,
        "history": [
            {"count": 0, "published": False, "code": "0"},
            {"count": 0.0, "published": True, "comment": None},
        ],
        "notes": "",
    }
    httpx_mock.add_response(
        method="POST",
        url=FULLTEXT_URL,
        json=[{
            "memory_id": "a" * 32,
            "content": "Release notes",
            "memory_type": "semantic",
            "extra_metadata": metadata,
        }],
    )
    return metadata


def assert_metadata_contract(result, httpx_mock, filters, metadata):
    requests = httpx_mock.get_requests()
    assert len(requests) == 1
    body = json.loads(requests[0].content)
    assert body["query"] == QUERY
    assert body["limit"] == 2
    assert canonical_json(body["extra_metadata_filter"]) == canonical_json(filters)
    assert len(result.items) == 1
    assert result.items[0].content == "Release notes"
    assert canonical_json(result.items[0].extra_metadata) == canonical_json(metadata)


@pytest.mark.parametrize("filters", FILTER_CASES)
def test_sync_fulltext_metadata_types(httpx_mock, filters):
    metadata = prepare_response(httpx_mock, filters)
    with MemoriaClient(base_url=BASE_URL, api_key="synthetic-key", max_retries=0) as client:
        result = client.memories.fulltext_search(
            QUERY, limit=2, extra_metadata_filter=filters
        )
    assert_metadata_contract(result, httpx_mock, filters, metadata)


@pytest.mark.asyncio
@pytest.mark.parametrize("filters", FILTER_CASES)
async def test_async_fulltext_metadata_types(httpx_mock, filters):
    metadata = prepare_response(httpx_mock, filters)
    async with AsyncMemoriaClient(
        base_url=BASE_URL, api_key="synthetic-key", max_retries=0
    ) as client:
        result = await client.memories.fulltext_search(
            QUERY, limit=2, extra_metadata_filter=filters
        )
    assert_metadata_contract(result, httpx_mock, filters, metadata)
