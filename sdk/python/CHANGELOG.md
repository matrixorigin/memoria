# Changelog

## [Unreleased]

### Fixed
- Sync and async `memories.store_batch` now reject a non-array batch or a non-dictionary
  item locally with `MemoriaValidationError`. Invalid items are identified by index.
  Callers that caught `TypeError` or HTTP 422 for these inputs should handle the local
  validation error instead.
- Sync and async `memories.store_batch` now raise `MemoriaValidationError` before sending
  a batch if any item sets `idempotency_key`, `observed_at` or `initial_confidence` to a
  non-null value. These fields require `memories.store`. Callers that caught an HTTP 422
  (`MemoriaUnprocessableError`) or a JSON encoding error for these fields should handle
  the local validation error instead.
- A 2xx response with an empty body (204, zero-length 200, or JSON `null`) from an endpoint that
  returns a JSON object no longer leaks `AttributeError: 'NoneType' object has no attribute 'get'`.
  `profile.me`, `memories.purge/correct/retrieve/search`, `snapshots.create`, `branches.apply`,
  `governance.*` and `memories.store_batch` now raise `MemoriaResponseError`, so existing
  `except MemoriaError` handlers catch it. `observe()` is tracked separately in #498.
- Every `httpx.TransportError` now surfaces as `MemoriaConnectionError` with the original
  exception preserved as `__cause__`. `RemoteProtocolError` ("server disconnected without
  sending a response"), `LocalProtocolError` and `ProxyError` are siblings of `NetworkError`
  rather than subclasses, so they previously escaped the SDK exception hierarchy entirely.
- `observe()` and `observe_deduplicated()` (sync and async) no longer crash with a raw
  `AttributeError` on a 2xx body that is a JSON array, string or number, and no longer turn a
  falsy or empty body (`[]`, `false`, `null`, 204, zero-length 200) into an empty
  `ObserveResult`. These now raise `MemoriaResponseError`. An explicit `"memories": null` is read
  as an empty list.
- Sync and async `observe_deduplicated` retain the original exclusion IDs across connection
  retries. Provide 1–100 IDs of 1–200 ASCII letters, digits, underscores or hyphens each.
  Invalid exclusions now raise `MemoriaValidationError` before dispatch. Callers catching
  `MemoriaUnprocessableError` or `UnicodeEncodeError` for these inputs should update their
  error handling.

### Changed
- **Breaking (behavioral):** non-idempotent requests (POST/PATCH) are no longer retried on
  502/503/504 or on transport errors other than `ConnectError`. None of those prove the server
  skipped the write — a gateway can return 504 while the upstream commits — so retrying without
  an idempotency key risked duplicate writes. Pass `retry_unsafe_writes=True` to either client
  to restore the previous behavior. Idempotent methods are unchanged, and `ConnectError` (where
  the request never reached the server) is still retried for every method.
  Retry eligibility is per operation rather than purely per HTTP verb: `memories.correct()`
  uses PUT but is treated as non-idempotent, because the server mints a replacement record and
  supersedes the original, so a replay either 404s or creates a second replacement.

### Added
- Sync and async `memories.query()` for exact structured filtering through the REST API,
  including scalar `extra_metadata`, subject, type, session, trust tier, branch, and pagination.
- Sync and async `memories.fulltext_search()` for pure MatrixOne full-text search with
  exact scalar `extra_metadata_filter` and fixed-field SQL pre-filters, without vector or
  graph retrieval. Session filtering is strict and the endpoint is intentionally not exposed
  by MCP.

### Fixed
- `ping()` no longer wraps `MemoriaAuthError` / `MemoriaNotFoundError` and other API errors
  into `MemoriaConnectionError`; callers can now distinguish network failures from API errors.
- `_map_error`: empty response body no longer produces duplicate status code in the error
  message (e.g. `"HTTP 404: HTTP 404"` → `"HTTP 404: Not Found"`).

## [1.0.0] - 2026-05-25

### Added
- Initial release of the Memoria Python SDK
- `MemoriaClient` (sync) and `AsyncMemoriaClient` (async) with identical interfaces
- Full memories resource: store, store_batch, retrieve, search, list, correct, correct_by_query,
  delete, purge, feedback
- observe endpoint for session memory extraction
- profile.me()
- snapshots: create, list, rollback, delete (single + bulk/prefix/date)
- branches: create, list, checkout, diff, diff_items, merge, delete, apply, pick
- governance: run, consolidate, reflect
- ping / health check
- Context-manager support (`with` / `async with`) for connection lifecycle
- Structured exception hierarchy: MemoriaAuthError, MemoriaForbiddenError,
  MemoriaNotFoundError, MemoriaUnprocessableError, MemoriaServerError, MemoriaConnectionError
- Exponential-backoff retry on 5xx and network errors (configurable max_retries)
- dataclasses response models — zero extra dependencies beyond httpx
