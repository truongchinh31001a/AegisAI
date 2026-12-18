# P3-04 — Scoped local data refs and point-of-use authorization

The gateway can now store a validated large result and return a small reference.
This is an opt-in, bounded, in-memory implementation using synthetic data. It
does not fetch MCP resource links, HTTP/file URIs, or live BNPL data.

```powershell
uv run python -m apps.data_ref_smoke
```

The large-synthetic-v1 recipe derives 400 synthetic rows from the pinned P3-03
schema without changing that fixture/oracle. The observed canonical result is
113,406 UTF-8 bytes. The smoke returns reference metadata plus empty inline data,
explicitly resolves 400 rows, verifies the checksum and demonstrates a revoked
read denied with zero additional body reads. It uses one business tool invocation;
resolving an existing ref does not call the tool or model again.

## Contracts and trust boundary

`aegis.core.mcp` adds MCPDataContext, MCPDataRef, MCPDataRefLimits, MCPResolvedData,
MCPDataStore and MCPDataResolver. Existing MCPClient signatures and MCPReply wire
translation are unchanged. Data refs are gateway-owned delivery, not a new remote
MCP resource protocol. HTTPX and storage infrastructure remain outside core/domain.

MCPToolResult has two exclusive forms:

- Inline: existing data, no data_ref/reference.
- Referenced: data={}, data_ref equals the opaque reference.ref_id, and full typed
  reference metadata matches the result's tenant/snapshot/pin/call.

The descriptor contains a 32-lowercase-hex ID, tenant/snapshot, original tool alias,
full tool pin, call ID, hash of the original ToolCall, issuing policy version,
SHA-256 checksum, UTF-8 byte size and application/json media type. Unknown/extra
fields and mixed inline/reference payloads are rejected. It contains no arguments,
credential, body, URI or filesystem path. Possessing or recomputing a checksum does
not grant access, register another body or allow relabeling its tenant/snapshot.

Only a trusted application-owned gateway publishes after response scope, pin,
schema and current authorization checks. The store port is internal to that
composition; there is no public publish/upload/delete endpoint. Consumers receive
the resolver, not a storage capability. Native server-provided refs/URLs are still
unsupported; arbitrary body strings are never dereferenced.

## Publication and bounded storage

Inject InMemoryMCPDataStore through ReadOnlyMCPGateway(data_store=...). No store
means the previous inline-only behavior and 65,536-character cap remain intact.
With a store, the gateway canonicalizes and validates the complete bounded reply
before delivery. It stores results above the inline byte threshold, or above the
gateway's inline character cap, instead of returning duplicate inline data.

| MCPDataRefLimits | Default / maximum |
| --- | --- |
| inline_max_bytes | 16,384 / 4,194,304 |
| max_result_bytes | 1,048,576 / 4,194,304 |
| max_entries | 64 / 4,096 |
| max_total_bytes | 8,388,608 / 67,108,864 |

Inline, per-result and total byte caps must be ordered. The store atomically
registers immutable bytes and authoritative metadata under a fresh ID; IDs are
never overwritten. Entries and total payload bytes are bounded, without silent
eviction or deduplication. Full storage fails BUDGET_EXCEEDED; it may fail after an
otherwise valid tool read has already occurred. This is not task budget reservation.

Current storage has no TTL, durable retention, encryption-at-rest, external object
store, streaming upload/download or eviction API. Entries live for the owning
process, except internal rollback/discard. Restarted/unknown IDs fail closed. Byte
caps are not hard process-memory limits: the reply, validation and materialization
still operate on bounded complete values before any future context/sandbox use.

Authorization is checked again after publication and audit before returning a ref.
An unpublished ref is discarded on denial, timeout or audit failure when its handle
is known. Cleanup is best effort and bounded to 250 ms. The in-memory put has no
suspension between commit and return; future external adapters must handle atomic
publication/cancellation and orphan reconciliation separately. Audit failure cannot
undo an already dispatched business read.

## Use-time checks

Call `await gateway.resolve_data(result.reference, fresh_principal)` immediately
before consuming data. Resolution requires all of:

- Same tenant and policy version as the descriptor; the tool alias and full pin
  must still be application-approved.
- Current mcp:resolve **and** mcp:invoke scopes, category read scope, granted role
  and explicit original tool/snapshot grant. Admin has no bypass; Viewer BNPL
  remains denied.
- Exact equality with the registered descriptor, including ID, checksum, size,
  request hash and original call/snapshot metadata.
- Bounded bytes with matching size/checksum, strict UTF-8/finite/duplicate-free
  canonical JSON object, and validation against the pinned output schema.

The gateway authorizes before storage body access, and rechecks current policy
revision after the storage await and after audit. In-flight revocation/regrant
invalidates that read. A denied access before resolution performs zero body reads.
A change after a read can suppress release; it cannot undo the read itself.

An independently authorized same-tenant user may resolve a shared ref. After a
grant is revoked, a later explicit regrant can authorize a fresh resolution of the
same immutable snapshot value. The old authorization stamp is never reused.
Changed policy versions or approved tool pins require a new result/ref. A saved
MCPResolvedData value is not a future permission capability: consumers must resolve
again with current identity at the next use boundary. No automatic harness/LLM/
sandbox wiring, current-backend query replay or publication of task success is added.

Each resolution has one positive, at-most-180-second deadline. Timeouts and
cancellation propagate without retry; no HTTP/tool fallback occurs. Resolution
reports Usage.tool_calls=0 with unknown model/token/USD measurements. Audit adds
resolve phases and a reference fingerprint; raw IDs/bodies/arguments are excluded.
Completion records processing, not proof that a later final access/deadline check
allowed the caller to receive data.

## BNPL and mock HTTP composition

apps.bnpl_smoke.build_demo accepts an optional store; its default smoke remains
inline. With a store it supplies the same per-result byte bound to the synthetic
engine, permitting a bounded result larger than the old inline cap without
changing date/row/column quotas or the business tool pins.

The HTTP adapter retains its default max_tool_result_chars=65,536. A composition
expecting larger replies must explicitly raise this cap (hard maximum 4,194,304)
and the existing raw response cap as needed. Tests use MockTransport and a 113 KB
actual synthetic business reply before local spooling. There is no remote ref
translation or live compatibility/credential acceptance implied.

## Evidence and remaining gates

```powershell
uv run pytest -q tests/unit/mcp/test_data_refs.py tests/contracts/test_mcp_data_refs.py tests/integration/test_data_ref_smoke.py
uv run ruff check .
uv run ruff format --check .
uv run mypy aegis apps
uv run pytest -q
```

Tests cover both local and mock HTTP large replies, inline/byte boundaries,
Unicode bytes, tenant/snapshot/metadata forgery, current scope/role/version/grants,
revocation/regrant, corruption and bad JSON/schema, storage caps/cleanup, audit
failures, timeout/cancellation and detached materialization. See
[recorded evidence](test-plan.md#p3-04--scoped-data-refs-và-point-of-use-authorization).

No real BNPL, database, MCP server or model was contacted. Actual SELECT-only
credentials/write-denial, real schema/authentication, durable storage/audit,
artifact writes, general numerical/semantic verification, task budgets and
production API/worker/harness/sandbox use remain open. MCP-05/full M04/G2 stay
unaccepted; live Ollama remains deferred.

P3-05 [failure review](phase-three-acceptance.md) verifies the end-to-end mock
failure chain and releases a discarded entry's registered byte reservation even
when stored bytes are corrupt. Published data/checksums remain unchanged; hardened
BNPL output schema pins are new approvals and cannot silently replace old ref pins.
