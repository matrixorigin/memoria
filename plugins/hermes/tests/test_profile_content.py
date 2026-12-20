"""Profile output should distinguish omitted metadata from a real content excerpt."""

import json

import httpx
import pytest


def profile_row(provider, content):
    return {
        "memory_id": "a" * 32,
        "memory_type": "profile",
        "subject_id": provider._subject,
        "content": content,
        "extra_metadata": {"note": "m" * 31000},
    }


@pytest.mark.parametrize("size", [14, 6000, 7500])
def test_metadata_overflow_keeps_complete_profile_text(factory, size):
    make, server = factory
    provider = make()
    content = "a" * (size - 4) + "中文测试"
    row = profile_row(provider, content)
    page = {"items": [row], "next_cursor": "b" * 32}
    server.profile_handler = lambda r: httpx.Response(200, json=page)

    raw = provider.handle_tool_call("memoria_profile", {"limit": 1})
    result = json.loads(raw)["result"]
    item = result["items"][0]
    assert len(raw) <= 30000
    assert result["truncated"] is True
    assert result["next_cursor"] == page["next_cursor"]
    assert item["memory_id"] == row["memory_id"]
    assert "extra_metadata" not in item
    assert item["content"] == content
    assert item["content_truncated"] is False


@pytest.mark.parametrize("extra", [0, 1])
@pytest.mark.parametrize("escaped", ["\n" * 9000, "\x01" * 4900], ids=["newline", "control"])
def test_profile_budget_includes_json_escapes_and_cursor(factory, extra, escaped):
    make, server = factory
    provider = make()
    row = profile_row(provider, "")
    cursor = "b" * 32
    slim = {
        "memory_id": row["memory_id"],
        "memory_type": "profile",
        "content": "",
        "content_truncated": False,
    }
    result = {"items": [slim], "next_cursor": cursor, "truncated": True}
    overhead = len(json.dumps({"success": True, "result": result}, ensure_ascii=False))
    encoded_length = len(json.dumps(escaped)) - 2
    row["content"] = escaped + "界" * (30000 - overhead - encoded_length + extra)
    server.profile_handler = lambda r: httpx.Response(
        200, json={"items": [row], "next_cursor": cursor}
    )

    raw = provider.handle_tool_call("memoria_profile", {})
    result = json.loads(raw)["result"]
    item = result["items"][0]
    assert result["next_cursor"] == cursor
    assert len(raw) <= 30000
    if extra:
        assert 0 < len(item["content"]) < len(row["content"])
        assert row["content"].startswith(item["content"])
        assert item["content_truncated"] is True
    else:
        assert len(raw) == 30000
        assert item["content"] == row["content"]
        assert item["content_truncated"] is False


def test_profile_resume_after_metadata_overflow(factory):
    make, server = factory
    provider = make()
    first = profile_row(provider, "x" * 7200)
    second = {"memory_id": "c" * 32, "subject_id": provider._subject, "content": "next"}

    def page(request):
        cursor = request.url.params.get("cursor")
        items = [second] if cursor == first["memory_id"] else [first, second]
        return httpx.Response(200, json={"items": items, "next_cursor": None})

    server.profile_handler = page
    result = json.loads(provider.handle_tool_call("memoria_profile", {}))["result"]
    cursor = result["next_cursor"]
    assert cursor == first["memory_id"]
    assert result["items"][0]["content"] == first["content"]
    following = provider.handle_tool_call("memoria_profile", {"cursor": cursor})
    assert json.loads(following)["result"] == {"items": [second], "next_cursor": None}
