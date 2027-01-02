# Memoria Python SDK

Official Python SDK for the [Memoria](https://github.com/matrixorigin/Memoria) memory engine.

## Installation
**From source (primary path today):**

```bash
pip install ./sdk/python
```

**From source (development, editable with dev tools):**

```bash
pip install -e "./sdk/python[dev]"
```

The package version is declared in `sdk/python/pyproject.toml` (currently `0.0.1`).
That file is also the version source used by the current release workflow
([`.github/workflows/sdk-python-release.yml`](https://github.com/matrixorigin/Memoria/blob/main/.github/workflows/sdk-python-release.yml)):
the workflow is manually dispatched, runs `python -m build` in `sdk/python`, and
publishes the built artifacts to PyPI — it does not override the version from release
tags and creates no GitHub Release assets, so any wheel built from a given revision
reports that revision's `pyproject.toml` version (#415).

**Published package (PyPI)** — available once the release workflow has been dispatched:

```bash
pip install memoria-client
```

**Hypothetical GitHub Release wheel** — this is not a distribution path the repository
currently provides: the release workflow publishes to PyPI only, and the
`python-sdk-v1.0.0` release referenced by older install snippets does not exist
(HTTP 404) (#415).

**Offline / air-gapped:**

```bash
# Build the wheel on a connected host (run `python -m build` in `sdk/python`),
# copy it over, then install the artifact that build produces for the current
# `pyproject.toml` version:
pip install ./memoria_client-0.0.1-py3-none-any.whl
```

## Quick Start

```python
from memoria import MemoriaClient

with MemoriaClient(base_url="http://localhost:8100", api_key="sk-...") as client:
    # Store a memory
    mem = client.memories.store(content="Prefers concise answers", memory_type="profile")

    # Retrieve relevant memories
    result = client.memories.retrieve(query="answer style", top_k=5)
    for item in result.items:
        print(item.content)

    # Observe a conversation turn (auto-extracts memories)
    client.observe(messages=[
        {"role": "user", "content": "What is the capital of France?"},
        {"role": "assistant", "content": "Paris."},
    ])
```

For both `observe()` and `observe_deduplicated()`, omit `branch` or pass `None`
to use the active branch. An explicit branch must be a non-empty string without
leading or trailing whitespace. Both clients raise `MemoriaValidationError`
before sending an ambiguous write.

### Async usage

```python
from memoria import AsyncMemoriaClient

async with AsyncMemoriaClient(base_url="http://localhost:8100", api_key="sk-...") as client:
    await client.ping()
    mem = await client.memories.store(content="...", memory_type="semantic")
    result = await client.memories.retrieve(query="...")
```

### Retry configuration

Both clients accept `max_retries` (default: `3`), the number of retries after the
initial request. Set it to `0` to send a single attempt without retries. It must
be a non-negative integer; negative values, booleans, and non-integer values raise
`MemoriaValidationError` when the client is constructed, before an HTTP client is
allocated. This setting only limits attempts permitted by the existing retry
policy; it does not enable retries of unsafe writes.

For an eligible HTTP 503 retry, both clients wait for the longer of the
exponential backoff and a single valid `Retry-After` value (seconds or an HTTP
date). If the server asks for more time than both the configured `timeout`
and the normal backoff, the client raises the original `MemoriaServerError`
immediately. Missing, repeated or malformed headers leave the backoff unchanged.
The header never makes a request eligible for retry.

## Resources

### memories

```python
# Store
mem = client.memories.store(content="...", memory_type="semantic")

# Batch store (max 100 items, max 32 KiB per item)
mems = client.memories.store_batch([{"content": "a"}, {"content": "b"}])

# Both sync and async retrieve/search require an integer top_k from 1 to 100.
# Omit it to use 5 for retrieve or 10 for search. For subject_id and branch,
# use a non-blank string or pass None to use the default scope.
# Invalid values raise MemoriaValidationError before the request is sent.
# Retrieve (hybrid vector + fulltext)
result = client.memories.retrieve(query="...", top_k=5)

# Search
result = client.memories.search(query="...", top_k=10)

# Pure MatrixOne full-text search with structured pre-filters (query max 4096 UTF-8 bytes)
result = client.memories.fulltext_search(
    "MatrixOne database",
    extra_metadata_filter={"scene": "incident"},
    subject_id="subject-123",
    session_id="session-123",
    limit=20,
)
# session_id is an exact filter: memories with session_id=None are excluded.
# Metadata preserves JSON type families: 2 may match 2.0, but not the string "2".

# List with pagination
page = client.memories.list(limit=100, cursor=None)
# page.next_cursor — pass as cursor= to get the next page

# Exact structured query (no vector/keyword retrieval)
page = client.memories.query(
    extra_metadata_filter={"scene": "incident", "rank": 2},
    memory_types=["semantic"],
    limit=100,
)

# Correct by ID
mem = client.memories.correct("mem_id", new_content="...", reason="...")

# Correct by semantic query
mem = client.memories.correct_by_query(query="old content", new_content="new content")

# Delete
client.memories.delete("mem_id", reason="done")

# Purge (choose one selector)
result = client.memories.purge(memory_ids=["id1", "id2"], reason="cleanup")
result = client.memories.purge(topic="debug session", reason="done")
result = client.memories.purge(session_id="sess_x", memory_types=["working"], reason="end")

# Feedback
client.memories.feedback("mem_id", signal="useful")  # useful|irrelevant|outdated|wrong
```

### snapshots

```python
snap = client.snapshots.create(name="before-cleanup")
snaps = client.snapshots.list(limit=20)
client.snapshots.rollback("before-cleanup")

client.snapshots.delete("before-cleanup")               # single
client.snapshots.delete(names=["s1", "s2"])             # multiple
client.snapshots.delete(prefix="pre_")                  # by prefix
client.snapshots.delete(older_than="2026-01-01")        # by date
```

### branches

```python
client.branches.create(name="experiment-1")
branches = client.branches.list()
client.branches.checkout(name="experiment-1")

diff = client.branches.diff("experiment-1")             # summary stats
items = client.branches.diff_items("experiment-1", limit=50)  # per-entry

client.branches.merge("experiment-1", strategy="accept")
client.branches.apply("experiment-1", adds=["mem_id_1"])
client.branches.pick("experiment-1", selector={"type": "key_list", "keys": ["mem_id_1"]})
client.branches.delete("experiment-1")
```

### profile

```python
profile = client.profile.me(subject_id="customer/a", branch="release")
```

Omit either filter or pass `None` to use the server default. Both sync and
async clients raise `MemoriaValidationError` before sending a request if a
supplied filter is blank or is not a string.

### governance

```python
result = client.governance.run()
if result.skipped:
    print(f"Cooldown: {result.cooldown_remaining_s}s remaining")
else:
    print(f"Cleaned {result.cleaned_stale} stale memories")

result = client.governance.consolidate()
result = client.governance.reflect(mode="auto")    # auto|candidates|internal
result = client.governance.reflect(mode="candidates")  # never on cooldown

# Bypass cooldown
client.governance.run(force=True)
```

## Error Handling

```python
from memoria import (
    MemoriaConnectionError,   # network unreachable / timeout
    MemoriaAPIError,          # base class for all HTTP error responses
    MemoriaAuthError,         # 401 — invalid key or rate-limit exceeded
    MemoriaForbiddenError,    # 403 — e.g. write to main in multi-member group mode
    MemoriaNotFoundError,     # 404
    MemoriaUnprocessableError,# 422 — server-side validation (empty content, bad type, etc.)
    MemoriaServerError,       # 5xx
    MemoriaValidationError,   # local validation (request not sent)
    MemoriaResponseError,     # unexpected response shape on HTTP success
)

try:
    mem = client.memories.store(content="")
except MemoriaUnprocessableError as e:
    print(f"Validation failed: {e.detail}")
except MemoriaAuthError:
    print("Check your API key, or you may have hit the rate limit")
```

`ping()` accepts `ok` or a JSON object with `"status": "ok"` from `/health`,
unless the object reports a top-level failure (`"success": false`, `"ok": false`, or a non-empty error).
Empty successful responses (204, empty 200 or JSON `null`) remain accepted for compatibility.
This checks API reachability. Database readiness is a separate check at `/health/instance`.

```python
from memoria import MemoriaAPIError, MemoriaConnectionError, MemoriaResponseError

try:
    client.ping()
except MemoriaConnectionError:
    print("Cannot reach the server")
except MemoriaAPIError as e:
    print(f"Server returned HTTP {e.status_code}: {e.detail}")
except MemoriaResponseError:
    print("Unexpected health response. Check the base URL and proxy routing.")
```

## Compatibility Matrix

| SDK version | Memoria API | Python |
|-------------|-------------|--------|
| 1.0.x       | >= 0.2.3    | >= 3.10 |

## Development

From the repository root, set up the virtual environment used by the Makefile
and run the unit tests without a running API:

```bash
python3 -m venv sdk/python/.venv
source sdk/python/.venv/bin/activate
python3 -m pip install -e "./sdk/python[dev]"
make python-sdk-test-unit
```

For the full suite, configure the root `.env` from `.env.example`,
start the local API with `make up`, then run
`make python-sdk-test` from the repository root.
