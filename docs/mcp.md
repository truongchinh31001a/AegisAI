# P3-01 — MCP contracts and fake read-only gateway

P3-01 is a repository-local Phase 3 task. The implementation is an internal async
port plus deterministic in-memory server fixtures. It makes no MCP, BNPL, model,
filesystem, database or subprocess connection. The explicit smoke entry point is:

```powershell
uv run python -m apps.mcp_smoke
```

The smoke returns two Analyst-visible tools, one Viewer-visible Knowledge tool,
one successful synthetic read and zero dispatches for the Viewer BNPL denial and
spoofed tenant argument. Its counts describe this fixture only.

## Contracts and dependency direction

`aegis.core.mcp` defines MCPClient, MCPGateway, MCPPolicy and MCPAuditSink ports;
descriptor/binding/pin/catalog/view, invocation/reply/result, grant/authorization,
limits and audit envelopes. MCPToolResult extends the shared ToolResult for a
successful inline JSON object. Failures raise existing safe AegisError types;
error replies cannot include partial data. External data/evidence refs are rejected.

`aegis.mcp` implements ReadOnlyMCPGateway, InMemoryReadOnlyPolicy, FakeMCPClient and
InMemoryMCPAuditSink. It imports only core, its own package, validation libraries
and the standard library. `apps.mcp_smoke` owns configuration and synthetic data.
No FastAPI, SDK or concrete transport enters domain modules. No API/worker/harness
wiring or dependency is added.

These snake_case envelopes and mandatory application tool/server versions are
**not MCP wire schemas**. Real tools use input/output schemas and clients should
validate structured results; server annotations need a trust assessment. See the
[official tools specification](https://modelcontextprotocol.io/specification/2026-07-28/server/tools).
This implementation deliberately accepts a smaller schema/result profile. A future
adapter must translate a reviewed protocol version and implement its transport,
metadata, authentication, cancellation and error semantics; fake tests do not prove
protocol conformance.

## Pins and validation

The composition root supplies exact alias → approved server/client/tool bindings.
Aliases never become URLs, commands, SQL or dynamically imported code. No wildcard
or discovery-driven registration exists. Extra discovered tools are ignored.
Duplicate names, missing approved tools and server/version mismatches fail closed.

The pin contains the configured server identity/version, native tool name/version
and SHA-256 of the entire canonical descriptor (including description, read-only
flag and both schemas). Every invocation rediscovers the approved tool; changed
metadata fails before invoke. Pins are comparison checks, not signatures or proof
that an external server actually enforces read-only credentials.

Approved input/output schemas require closed object roots and Draft 2020-12.
References (including local `$ref`), anchors, dynamic features, formats and dialect
switching are rejected at construction, without fetching schema resources.
The default limits are 16,384 serialized input characters, 65,536 output characters,
16,384 characters per schema and 30 seconds per operation (maximum 180 seconds).
Catalogs contain at most 64 descriptors. Character limits are checked on canonical
JSON; these are not transport byte caps, token estimates, streaming or hard CPU limits.
Trusted schema authors must avoid expensive expressions. A future transport must
bound raw bodies before parsing.

Every approved tool requires snapshot_id. Root identity arguments (`tenant_id`,
`user_id`, `principal`, `roles`, `scopes`, `policy_version`) are prohibited.
JSON Schema validates types, required/extra fields and configured quotas in both
directions. Contract tests exercise bounded limit/column fixtures. Date-range,
business row/column quotas and actual BNPL mappings must be defined with their
business tools; the metadata smoke does not implement risk queries.

## Authorization and publication

Callers must supply a fresh **server-authenticated Principal**; these internal
constructors do not authenticate a user. Access requires all of:

- Current policy_version and operation scope `mcp:discover` or `mcp:invoke`.
- Category scope `mcp:knowledge:read`, `mcp:bnpl:read` or `mcp:workspace:read`.
- Explicit same-tenant tool grant, matching granted role and nonempty snapshot set.
- An authorized snapshot_id for invoke. BNPL additionally requires Analyst/Admin;
  Viewer remains denied even if a grant lists Viewer. Admin has no implicit bypass.

Discovery returns only approved, authorized metadata; inaccessible tools are not
queried. Invoke checks policy before discovery, before dispatch and after the
await; reply pin/call/tenant/snapshot and output schema must match before release.
Nested caller configuration, arguments, fixtures and returned views are detached
to prevent later mutation from changing the gateway's expected contracts.

An Admin with same-tenant `mcp:manage_grants` can replace a grant; empty roles or
snapshots revoke it. Each update increments a tenant revision. In-flight reads
and discovery must reauthorize with that revision, including after revoke/regrant.
Locks cover synchronous policy operations only. The caller owns external identity
refresh. Returned results are values, not access capabilities; saved-result reuse
and integration into context must perform fresh authorization in future work.

The fake selects data by authenticated tenant, native tool and snapshot; missing
fixtures deny instead of fabricating records. The two smoke tools return synthetic
policy/BNPL metadata only. They do not establish real BNPL schema, labels, currency,
prediction horizon, model versions or database permissions.

## Failures, audit and usage

One monotonic deadline spans validation/discovery/invoke/release checks. Async
timeouts map to TIMEOUT; unexpected client failures map to PROVIDER_UNAVAILABLE;
bad arguments/configuration to INVALID_INPUT; denied access to FORBIDDEN; pin or
output mismatches to VERIFICATION_FAILED; payload caps to BUDGET_EXCEEDED.
Unexpected details are never serialized in public errors. Cancellation propagates
and attempts a metadata-only audit event. Cooperative deadlines cannot preempt
blocking synchronous code or a future adapter that suppresses cancellation.

There is **no automatic retry**; terminal errors do not authorize replay.
Repeated explicit reads dispatch again, even with the same idempotency_key.
Exactly one backend invoke is allowed per gateway invoke. Usage.tool_calls is 0
before dispatch and 1 after dispatch, including failures. Tokens, model calls and
USD remain unknown rather than invented measurements. This is not task-wide
reservation/accounting or runtime idempotency.

Audit records authorization/completion/denial/failure/cancellation metadata with
principal/call fingerprints, tenant, policy version, approved alias and dispatch
count. Raw arguments, schema descriptions, results and exception text are excluded;
unknown requested aliases are not logged verbatim. The fake request ledger is
test-only and may contain inputs; it is not production telemetry.

An audit failure blocks dispatch if it occurs beforehand, or blocks release if a
read already occurred; it cannot undo that read. Cancellation survives a failed
audit sink. The in-memory sink is bounded (default 4,096 events), raises when full,
and is neither durable nor signed. A completion event records validated processing,
not proof that a caller received data; a subsequent access/deadline failure may
still suppress release.

## Test-plan mapping and remaining gates

| Plan | Evidence in P3-01 | Remaining |
| --- | --- | --- |
| MCP-01 | Exact allowlist/pins; poisoning/drift/duplicate/missing tool rejection before invoke | Real discovery/transport lifecycle |
| MCP-02 | Input/output schemas, type/extra/fixture quotas, payload caps | Business date/row/column limits |
| MCP-03 | Viewer BNPL/tenant/scope/snapshot/version denial with 0 dispatch; Analyst success; revocation across awaits; audit failures | Production identity and backend authorization |
| MCP-04 | Typed failures, whole deadline, cancellation, 0 retries, incurred dispatch counts | Real disconnects, protocol translation, reviewed bounded retry semantics |
| MCP-05 | No writable/arbitrary-SQL tool or execution path in fake | Actual SELECT-only credentials/views and database write-denial tests: NOT RUN |
| MCP-06 | Missing fake fixtures deny; oversized output rejected | Scoped/checksummed large refs, actual manifest validation and missing-field outcomes |

Tests: `tests/unit/core/test_mcp_contracts.py`,
`tests/contracts/test_mcp_gateway.py`, `tests/integration/test_mcp_smoke.py` and
the extended domain dependency guard. Local evidence is recorded in
[test plan](test-plan.md#p3-01--mcp-contracts-và-fake-read-only-gateway).

P3-02 adds a [pinned HTTP adapter with mock transport tests](mcp-http.md), including
bounded JSON/SSE and pagination, behind the same port. The P3-01 smoke above remains
fake-only. Stdio, OAuth/token issuance, notification subscriptions,
external server deployment, Knowledge-to-RAG integration, BNPL resource mapping,
large refs, Workspace artifact writes/approvals/idempotency, durable audit and
production API/worker/harness wiring remain unimplemented. P3-03 adds separate
[synthetic BNPL business tools](bnpl.md); the P3-01 metadata smoke is unchanged.
Full Phase 3/M04 and
G2 remain open. Live Ollama stays deferred by user choice.

P3-04 extends delivery with [opt-in local data refs and point-of-use resolution](data-refs.md).
The gateway issues refs only after validating a bounded complete reply; the original
P3-01 smoke stays inline. Remote resource links/evidence refs remain unsupported.

P3-05 records the [offline review matrix](phase-three-acceptance.md) and normalizes
unexpected discovery-policy failures to safe typed errors and failure audits.
Authentication, live server trust and read-only DB credentials are separate gates.
