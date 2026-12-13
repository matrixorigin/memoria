import pytest

from memoria import MemoriaResponseError
from tests.conftest import MEMORY_STUB


@pytest.mark.parametrize("field", ["user_id", "session_id", "subject_id", "author_id"])
@pytest.mark.parametrize("value", [True, 42, [], {}])
def test_search_rejects_non_string_ids(sync_client, httpx_mock, field, value):
    httpx_mock.add_response(json=[{**MEMORY_STUB, field: value}])
    with pytest.raises(MemoriaResponseError, match=field):
        sync_client.memories.search(query="memory")


async def test_list_rejects_null_user_id(async_client, httpx_mock):
    httpx_mock.add_response(json={"items": [MEMORY_STUB, {**MEMORY_STUB, "user_id": None}]})
    with pytest.raises(MemoriaResponseError, match="user_id"):
        await async_client.memories.list()


async def test_list_preserves_legacy_and_nullable_ids(async_client, httpx_mock):
    legacy = {"memory_id": "old", "content": "text"}
    scoped = {
        **MEMORY_STUB,
        "user_id": "u",
        "session_id": " s ",
        "subject_id": None,
        "author_id": "a",
    }
    httpx_mock.add_response(json={"items": [legacy, scoped]})
    old, new = (await async_client.memories.list()).items
    assert (old.user_id, old.session_id, old.subject_id, old.author_id) == ("", None, None, None)
    assert (new.user_id, new.session_id, new.subject_id, new.author_id) == ("u", " s ", None, "a")
