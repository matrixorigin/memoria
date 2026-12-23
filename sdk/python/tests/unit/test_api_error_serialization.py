"""SDK errors should reach callers without breaking a process worker pool."""

from concurrent.futures import ProcessPoolExecutor
from copy import copy, deepcopy
from functools import partial
from multiprocessing import get_context
from unittest.mock import patch

import httpx
import pytest

from memoria import (
    MemoriaAPIError,
    MemoriaAuthError,
    MemoriaClient,
    MemoriaForbiddenError,
    MemoriaNotFoundError,
    MemoriaServerError,
    MemoriaUnprocessableError,
)


def _list_in_worker(status: int) -> int:
    body = {"items": [], "next_cursor": None} if status == 200 else {"detail": "lookup failed"}
    wire = httpx.MockTransport(lambda request: httpx.Response(status, json=body))
    with patch("memoria.client.httpx.Client", partial(httpx.Client, transport=wire)):
        with MemoriaClient("https://memoria.test", "test-key", max_retries=0) as client:
            return len(client.memories.list().items)


@pytest.mark.parametrize("clone", [copy, deepcopy])
@pytest.mark.parametrize("status, error_type", [(409, MemoriaAPIError), (503, MemoriaServerError)])
def test_api_error_copy_preserves_type_and_fields(clone, status, error_type) -> None:
    original = error_type(status, "temporary failure")
    restored = clone(original)
    assert restored is not original
    assert type(restored) is error_type
    assert restored.status_code == status
    assert restored.detail == "temporary failure"
    assert str(restored) == str(original)


def test_api_errors_leave_the_worker_pool_usable() -> None:
    errors = {
        401: MemoriaAuthError,
        403: MemoriaForbiddenError,
        404: MemoriaNotFoundError,
        409: MemoriaAPIError,
        422: MemoriaUnprocessableError,
        503: MemoriaServerError,
    }
    with ProcessPoolExecutor(max_workers=1, mp_context=get_context("spawn")) as pool:
        for status, expected in errors.items():
            with pytest.raises(expected) as exc:
                pool.submit(_list_in_worker, status).result(timeout=30)
            assert type(exc.value) is expected
            assert exc.value.status_code == status
            assert exc.value.detail == "lookup failed"
            assert str(exc.value) == f"HTTP {status}: lookup failed"

        assert pool.submit(_list_in_worker, 200).result(timeout=30) == 0
