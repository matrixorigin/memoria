"""HTTP error details must be strings, including structured FastAPI 422 errors."""

from __future__ import annotations

import json

import httpx
import pytest

from memoria._http import _map_error
from memoria.exceptions import (
    MemoriaAPIError,
    MemoriaNotFoundError,
    MemoriaServerError,
    MemoriaUnprocessableError,
)


@pytest.mark.parametrize(
    "payload,expected",
    [
        (
            {"detail": [{"loc": ["body", "content"], "msg": "required"}]},
            '[{"loc":["body","content"],"msg":"required"}]',
        ),
        (
            {"detail": {"field": "content", "reason": "invalid"}},
            '{"field":"content","reason":"invalid"}',
        ),
        ({"detail": False, "context": "extra"}, "false"),
        ({"detail": 0}, "0"),
        ({"detail": []}, "[]"),
        ({"detail": {}}, "{}"),
        ({"detail": True}, "true"),
        ({"detail": "bad input"}, "bad input"),
    ],
)
def test_structured_validation_detail_is_string(payload, expected):
    err = _map_error(httpx.Response(422, json=payload))
    assert isinstance(err, MemoriaUnprocessableError)
    assert isinstance(err.detail, str)
    if expected.startswith(("[", "{")):
        assert json.loads(err.detail) == json.loads(expected)
    else:
        assert err.detail == expected


@pytest.mark.parametrize("text", ["server exploded", "  upstream timed out\n"])
def test_plain_text_server_error_keeps_readable_detail(text):
    err = _map_error(httpx.Response(500, text=text))
    assert isinstance(err, MemoriaServerError)
    assert err.detail == text


@pytest.mark.parametrize("body", [b"", b" \r\n\t"])
@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize(
    "status,error_type,expected",
    [
        (404, MemoriaNotFoundError, "Not Found"),
        (408, MemoriaAPIError, "Request Timeout"),
        (507, MemoriaServerError, "Insufficient Storage"),
        (599, MemoriaServerError, "Empty response body"),
    ],
)
async def test_empty_error_body_does_not_repeat_status(
    sync_client, async_client, httpx_mock, asynchronous, status, error_type, expected, body
):
    httpx_mock.add_response(status_code=status, content=body)
    with pytest.raises(error_type) as exc:
        if asynchronous:
            await async_client.memories.list()
        else:
            sync_client.memories.list()

    assert type(exc.value) is error_type
    assert exc.value.status_code == status
    assert exc.value.detail == expected
    assert str(exc.value) == f"HTTP {status}: {expected}"
