"""Real-server checks for branch/snapshot lifecycle and SDK error mapping.

Reuses the fixtures and env-var conventions of test_e2e.py; skipped unless
MEMORIA_MASTER_KEY is set (i.e. a running `memoria serve` is available).
"""

from __future__ import annotations

import uuid

import pytest

from memoria import (
    MemoriaAuthError,
    MemoriaClient,
    MemoriaNotFoundError,
    MemoriaUnprocessableError,
    MemoriaValidationError,
)

from .test_e2e import BASE_URL, MASTER_KEY, _create_api_key


@pytest.fixture(scope="module")
def client() -> MemoriaClient:
    return MemoriaClient(base_url=BASE_URL, api_key=_create_api_key(BASE_URL, MASTER_KEY))


pytestmark = pytest.mark.skipif(
    not MASTER_KEY,
    reason="MEMORIA_MASTER_KEY not set — skipping integration tests",
)


def _active_branches(c: MemoriaClient) -> list[str]:
    return [b.name for b in c.branches.list() if b.active]


def test_branch_lifecycle(client: MemoriaClient) -> None:
    name = f"sdk_branch_{uuid.uuid4().hex[:6]}"
    assert client.branches.create(name=name).name == name
    assert name in [b.name for b in client.branches.list()]

    client.branches.checkout(name=name)
    assert _active_branches(client) == [name]
    client.branches.checkout(name="main")
    assert _active_branches(client) == ["main"]

    client.branches.delete(name)
    assert name not in [b.name for b in client.branches.list()]


def test_snapshot_rollback_restores_state(client: MemoriaClient) -> None:
    session_id = f"sdk_snap_{uuid.uuid4().hex[:6]}"
    before = client.memories.store(
        content="before snapshot", memory_type="working", session_id=session_id
    )
    snap_name = f"sdk_snap_{uuid.uuid4().hex[:6]}"
    assert client.snapshots.create(name=snap_name).name == snap_name
    assert snap_name in [s.name for s in client.snapshots.list(limit=100)]

    after = client.memories.store(
        content="after snapshot", memory_type="working", session_id=session_id
    )
    client.snapshots.rollback(snap_name)
    ids = [m.memory_id for m in client.memories.list(limit=100).items]
    assert before.memory_id in ids
    assert after.memory_id not in ids

    client.snapshots.delete(snap_name)
    assert snap_name not in [s.name for s in client.snapshots.list(limit=100)]


def test_invalid_token_raises_auth_error() -> None:
    bad = MemoriaClient(base_url=BASE_URL, api_key="sk-invalid-token", max_retries=0)
    with pytest.raises(MemoriaAuthError) as exc:
        bad.profile.me()
    assert exc.value.status_code == 401


def test_missing_snapshot_raises_not_found(client: MemoriaClient) -> None:
    missing = f"sdk_missing_{uuid.uuid4().hex[:6]}"
    with pytest.raises(MemoriaNotFoundError) as rollback_err:
        client.snapshots.rollback(missing)
    assert rollback_err.value.status_code == 404


def test_invalid_params_raise_clear_errors(client: MemoriaClient) -> None:
    # Rejected client-side before sending.
    with pytest.raises(MemoriaValidationError, match="branch name"):
        client.branches.create(name="")
    with pytest.raises(MemoriaValidationError, match="top_k"):
        client.memories.retrieve(query="anything", top_k=0)
    # Rejected by the server and surfaced as a 422 SDK error with a detail message.
    with pytest.raises(MemoriaUnprocessableError) as exc:
        client.memories.store(content="bad type", memory_type="not_a_type")
    assert exc.value.status_code == 422
    assert exc.value.detail
