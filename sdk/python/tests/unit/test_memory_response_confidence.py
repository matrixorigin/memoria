"""Memory confidence in a page must be a probability, including from older servers."""

import pytest

from memoria import MemoriaResponseError
from memoria.models import MemoryPage


def page_with(**fields):
    return MemoryPage.from_dict({"items": [{"memory_id": "m1", "content": "ok", **fields}]})


@pytest.mark.parametrize(
    "value", [True, False, None, {}, "invalid", "NaN", "inf", -0.01, 1.01, 10**400]
)
def test_invalid_confidence_raises_sdk_response_error(value):
    with pytest.raises(MemoriaResponseError, match="initial_confidence"):
        page_with(initial_confidence=value)


@pytest.mark.parametrize("value,expected", [(0, 0.0), (1, 1.0), (0.5, 0.5), ("0.25", 0.25)])
def test_valid_confidence_is_preserved(value, expected):
    assert page_with(initial_confidence=value).items[0].initial_confidence == expected


def test_absent_confidence_keeps_sdk_default():
    assert page_with().items[0].initial_confidence == 0.65


@pytest.mark.parametrize("value", ["1.0000000000000001", "-1e-400"])
def test_list_checks_legacy_confidence_before_float_rounding(sync_client, httpx_mock, value):
    httpx_mock.add_response(json={"items": [
        {"memory_id": "m1", "content": "example", "initial_confidence": value}
    ]})
    with pytest.raises(MemoriaResponseError, match="initial_confidence"):
        sync_client.memories.list()


def test_list_accepts_legacy_confidence_at_bounds(sync_client, httpx_mock):
    httpx_mock.add_response(json={"items": [
        {"memory_id": "m1", "content": "first", "initial_confidence": "0.00"},
        {"memory_id": "m2", "content": "second", "initial_confidence": "1e0"},
    ]})
    assert [item.initial_confidence for item in sync_client.memories.list().items] == [0.0, 1.0]
