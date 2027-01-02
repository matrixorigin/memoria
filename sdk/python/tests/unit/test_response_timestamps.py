"""RFC 3339 fractions must parse on every supported Python version."""

from datetime import datetime, timedelta, timezone

import pytest

from memoria.models import Branch, Memory, Snapshot, _parse_dt


@pytest.mark.parametrize(
    "fraction", ["1", "12", "123", "1234", "12345", "123456", "1234567", "12345678", "123456789"]
)
@pytest.mark.parametrize("offset", ["Z", "+00:00", "+05:30", "-04:00"])
def test_response_fractional_timestamps(fraction, offset):
    stamp = f"2026-11-11T04:42:18.{fraction}{offset}"
    tz = {
        "Z": timezone.utc,
        "+00:00": timezone.utc,
        "+05:30": timezone(timedelta(hours=5, minutes=30)),
        "-04:00": timezone(-timedelta(hours=4)),
    }[offset]
    expected = datetime(2026, 11, 11, 4, 42, 18, int(fraction[:6].ljust(6, "0")), tzinfo=tz)
    memory = Memory.from_dict(
        {"memory_id": "m", "content": "c", "created_at": stamp, "observed_at": stamp}
    )
    assert memory.created_at == expected
    assert memory.observed_at == expected
    assert Snapshot.from_dict({"name": "s", "created_at": stamp}).created_at == expected
    assert Branch.from_dict({"name": "b", "created_at": stamp}).created_at == expected


@pytest.mark.parametrize(
    "stamp", [None, "", "garbage", "2026-13-11T04:42:18.123456789Z", "2026-11-11T25:42:18.1Z"]
)
def test_invalid_or_missing_timestamp(stamp):
    assert _parse_dt(stamp) is None


@pytest.mark.parametrize(
    "stamp", ["2026-11-11T04:42:18Z", "2026-11-11T04:42:18", "2026-11-11T04:42:18+00:00"]
)
def test_whole_seconds_and_naive_timestamp(stamp):
    assert _parse_dt(stamp) == datetime(2026, 11, 11, 4, 42, 18, tzinfo=timezone.utc)


@pytest.mark.parametrize("stamp", [1733072400, True, ["invalid"], {"seconds": 123}])
def test_memory_page_preserves_records_with_non_text_timestamp(sync_client, httpx_mock, stamp):
    httpx_mock.add_response(json={"items": [
        {"memory_id": "m1", "content": "first", "created_at": stamp},
        {"memory_id": "m2", "content": "second", "created_at": "2026-12-01T00:00:00Z"},
    ]})
    page = sync_client.memories.list()
    assert [item.memory_id for item in page.items] == ["m1", "m2"]
    assert page.items[0].created_at is None
    assert page.items[1].created_at == datetime(2026, 12, 1, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    "stamp",
    [
        "2026-12-17t05:00:00.12z",
        "2026-12-17T05:00:00.120000000z",
        "2026-12-17t05:00:00.120000000+00:00",
    ],
)
def test_rfc3339_lowercase_designators(sync_client, httpx_mock, stamp):
    httpx_mock.add_response(json={"items": [
        {"memory_id": "m1", "content": "text", "observed_at": stamp, "created_at": stamp},
    ]})
    item = sync_client.memories.list().items[0]
    expected = datetime(2026, 12, 17, 5, 0, 0, 120000, tzinfo=timezone.utc)
    assert item.observed_at == item.created_at == expected
    assert Snapshot.from_dict({"name": "s", "created_at": stamp}).created_at == expected
    assert Branch.from_dict({"name": "b", "created_at": stamp}).created_at == expected


@pytest.mark.parametrize("offset", ["+05:60", "-00:99", "+0560"])
def test_list_does_not_roll_invalid_offset_minutes_into_hours(sync_client, httpx_mock, offset):
    httpx_mock.add_response(json={"items": [
        {"memory_id": "m1", "content": "first", "observed_at": f"2026-11-11T04:42:18{offset}"},
        {"memory_id": "m2", "content": "second", "observed_at": "2026-11-11T04:42:18+05:59"},
    ]})

    first, second = sync_client.memories.list().items

    assert first.observed_at is None
    assert second.observed_at == datetime(2026, 11, 10, 22, 43, 18, tzinfo=timezone.utc)
