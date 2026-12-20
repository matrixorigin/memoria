"""A profile continuation must be usable by the next tool call."""

import httpx
import pytest
from test_provider import call


@pytest.mark.parametrize(
    "first_id,size,server_cursor",
    [
        ("legacy_id", 16000, None),  # split after an ordinary row
        ("legacy_id", 32000, None),  # first row alone exceeds the budget
        ("a" * 32, 16000, None),  # local continuation would repeat the request
        ("9" * 32, 10, "a" * 32),  # server repeats the request cursor
        ("9" * 32, 10, "bad-cursor"),
    ],
)
def test_profile_rejects_unusable_continuations(factory, first_id, size, server_cursor):
    make, server = factory
    provider = make()
    rows = [
        {"subject_id": provider._subject, "memory_id": first_id, "content": "x" * size},
        {"subject_id": provider._subject, "memory_id": "8" * 32, "content": "y" * size},
    ]
    server.profile_handler = lambda r: httpx.Response(
        200, json={"items": rows, "next_cursor": server_cursor}
    )

    response = call(provider, "profile", cursor="a" * 32)
    assert response["success"] is False
    assert response["error"] == "invalid_response"
    assert len(server.calls) == 1


@pytest.mark.parametrize("size", [10, 32000])
def test_terminal_profile_does_not_require_cursor_shaped_ids(factory, size):
    make, server = factory
    provider = make()
    row = {"subject_id": provider._subject, "memory_id": "legacy_id", "content": "x" * size}
    server.profile_handler = lambda r: httpx.Response(
        200, json={"items": [row], "next_cursor": None}
    )
    response = call(provider, "profile", cursor="a" * 32)
    assert response["success"] is True
    assert response["result"]["items"][0]["memory_id"] == "legacy_id"
    assert response["result"]["next_cursor"] is None
