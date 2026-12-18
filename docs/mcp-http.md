# P3-02 — MCP HTTP adapter, verified with mock transport

`apps.adapters.mcp_http.StreamableHTTPMCPClient` implements the existing
`aegis.core.mcp.MCPClient` port. Domain/core dependencies and port signatures are
unchanged; HTTPX and wire decoding stay in `apps/adapters`. No dependency, default
endpoint, environment credential, API route or worker integration is added.

Construction/import performs no I/O. Tests inject `httpx.MockTransport`; no MCP
server, BNPL resource, model or network connection was used for this task.
P3-01's `apps.mcp_smoke` remains entirely in memory.

## Protocol decision and supported subset

The adapter pins **2026-07-28**, the revision referenced by P3-01. This revision uses
per-request metadata rather than a connection-scoped initialize/session handshake.
It carries replies as JSON or a request-scoped SSE stream; cancellation closes the
stream. See the [pinned HTTP binding](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http)
and [per-request metadata](https://modelcontextprotocol.io/specification/2026-07-28/basic/index).

Implemented: POST tools/list and tools/call; mirrored method/name/version headers;
protocol/client-info/empty-capabilities metadata; strict UTF-8 JSON-RPC correlation;
bounded JSON/SSE responses; pagination; safe errors; deadlines and stream cleanup.
An empty client capability object advertises no sampling, roots or elicitation.
Only `resultType: complete` is accepted. There is no automatic retry, version
negotiation/downgrade, initialize, session cookie/header, GET stream, reconnect,
MRTR continuation, task result, notification subscription or stdio subprocess.

This is a **restricted AegisAI profile**, not universal MCP conformance. In
particular x-mcp-header schemas are rejected at construction instead of silently
ignoring required header mirroring. Only approved descriptors become catalog
entries. Tool descriptions/inputSchema/outputSchema/readOnlyHint and the profile's
tool-version metadata must match the application's pinned binding exactly.
Optional presentation fields are not returned as model instructions or followed
as URLs; task-enabled descriptors are rejected. Unknown tools are never approved.

## Explicit version and scope metadata

The standard tools schema does not define AegisAI's application tool-version,
tenant/snapshot/call binding or typed error codes. The first adapter therefore
requires an explicit extension contract; it does not invent these from the request.
See [standard tools](https://modelcontextprotocol.io/specification/2026-07-28/server/tools).

| Location/key | Required value in this profile |
| --- | --- |
| Every successful result `_meta["io.modelcontextprotocol/serverInfo"]` | `name` and `version` match configured server ID/version |
| Approved descriptor `_meta["ai.aegis/toolVersion"]` | Version matches the approved MCPToolDescriptor |
| tools/call request `_meta["ai.aegis/scope"]` | Application call_id and snapshot_id; no user roles, scopes or tenant argument |
| tools/call result `_meta["ai.aegis/scope"]` | Exact call_id, snapshot_id and configured tenant_id |
| Error result `_meta["ai.aegis/errorCode"]` | Optional existing AegisAI ErrorCode; otherwise PROVIDER_UNAVAILABLE |

The `ai.aegis/*` keys are project profile extensions, not official MCP fields.
Servers without them fail closed. A future server integration must implement or
explicitly review a different mapping; do not fabricate missing metadata to connect
an arbitrary server. Self-reported server info and scope claims are integrity
assertions, not authentication or proof of database read-only permissions.

The application supplies **one client per tenant/approved endpoint**, and composes
a tenant-specific gateway with fresh authenticated principals and scoped credentials.
MCPClient.list_tools has no principal parameter, so the composition root must choose
the appropriate tenant client before discovery. Invoke rejects a principal from
another tenant, a changed pin/alias or inconsistent snapshot before HTTP dispatch.
The backend must derive tenant access from its authenticated credential and enforce
permissions independently; echoing a scope field does not grant access.

Only successful object structuredContent is released, after pinned output-schema
validation. Text blocks are ignored, not parsed as JSON or shown to the model.
Resource/image/audio content is unsupported and rejected; URLs are never fetched.
Error text is discarded; errors cannot publish partial structured data. JSON-RPC
errors and HTTP errors map to existing safe AegisError classes without body/token/
endpoint details. HTTP/RPC/tool failures never authorize replay.

## Configuration and lifecycle

MCPHTTPConfig requires endpoint, tenant_id, server_id and server_version; approved
bindings are a separate mandatory constructor argument. The composition root must
approve these values, never derive them from model/tool output. HTTPS is required
except exact localhost/127.0.0.1/::1 HTTP. URL userinfo, query credentials, fragments,
control characters and invalid ports are rejected. Optional bearer_token is
SecretStr, excluded from repr, and validated against header injection.

The adapter owns its AsyncClient. Use `async with StreamableHTTPMCPClient(config,
bindings=bindings, transport=mock_transport)` in tests, or explicitly call aclose.
Closing is idempotent; a closed client never reopens or retries. Production token
issuance/refresh, OAuth, endpoint/DNS review and egress restrictions remain future
integration responsibilities. Explicit endpoint selection does not solve DNS rebinding.

HTTPX has trust_env=False and follow_redirects=False. Raw requests avoid inheriting
cookie/query/header state; a server Set-Cookie does not become later authority.
Redirects are rejected, not followed with credentials. Tokens travel only in the
Authorization header. Wire IDs are fresh and independent from application call IDs.
No mutable session or catalog cache is shared between operations.

## Bounds and cancellation

| Bound | Default / maximum configurable |
| --- | --- |
| Request bytes | 65,536 / 1,048,576 |
| Response bytes | 262,144 / 4,194,304 |
| Cumulative catalog bytes | 1,048,576 / 8,388,608 |
| Discovery pages | 4 / 16 |
| Descriptors per complete catalog, including unknowns | 64 |
| Cursor characters | 1–1,024; repeated cursors rejected |
| Inert SSE notifications | 16 / 128 |
| Operation timeout | Supplied by gateway/caller, positive and at most 180 seconds |

Limits cover raw JSON/SSE bytes including comments and ignored notifications.
The next page receives only the remaining cumulative byte budget. Declared excessive
Content-Length is rejected before reading; unknown-length streams are counted
incrementally. Compression is rejected and Accept-Encoding is identity. Duplicate
JSON keys, nonfinite numbers, invalid UTF-8, batches and mismatched IDs fail closed.
The parser's byte limits do not constitute hard CPU or process-memory isolation.

SSE handles LF/CRLF/CR and UTF-8 split across chunks, ignores comments and bounded
progress/log messages, and closes promptly on the final response. Server requests,
legacy endpoint events and unsupported notifications fail without execution.
Disconnect/EOF before a final reply fails without resume. One monotonic deadline
covers all pages or one tools/call, including body reads and release checks; it is
not reset by notifications. Timeout/cancellation always attempts stream closure.
Cancellation propagates; remote termination is cooperative, not proven by mocks.

Adapter failures carry Usage.tool_calls=0 before tools/call dispatch and 1 once
HTTP send is attempted. Discovery HTTP requests are not business tool calls.
Gateway accounting remains its existing conservative MCPClient.invoke-attempt count;
it can count one port attempt even when the adapter subsequently rejects locally.
Neither layer claims task-wide billing/reservation or runtime idempotency.

## Offline evidence and open gates

```powershell
uv run pytest -q tests/contracts/test_mcp_transport.py
uv run ruff check .
uv run ruff format --check .
uv run mypy aegis apps
uv run pytest -q
```

The shared port case exercises fake and HTTP translation. Other cases cover native
headers/body/credentials, JSON/SSE, bounds, correlation, descriptor/version/scope
drift, errors/no retry, client/response cleanup, whole pagination deadlines and
gateway authorization/revocation. See [recorded test evidence](test-plan.md#p3-02--mcp-http-adapter-và-mock-transport-contracts).

Live MCP compatibility/authentication, real disconnect behavior, BNPL mapping and
SELECT-only credentials, actual row/date/column quotas, large authorized refs,
Workspace writes, durable audit, task budgets and production wiring remain open.
MCP-05 database credential/write-denial is **NOT RUN**. Full Phase 3/M04 and G2
remain open; live Ollama remains deferred. A live endpoint was not contacted.

P3-03 adds [synthetic BNPL tools and manifest](bnpl.md) with business quotas and
independent numerical oracles. Their actual implementation is exercised through
this adapter using MockTransport; real schema/authentication/credential gates above
remain open. The P3-02 section describes the original adapter acceptance boundary.

P3-04 can spool large validated replies locally after HTTP translation. The new
max_tool_result_chars config defaults to the prior 65,536 cap; opt-in roots can
raise it up to 4,194,304, alongside the existing raw response cap. This does not
implement remote MCP resource/ref fetch. See [local ref scope](data-refs.md).

P3-05 [regression review](phase-three-acceptance.md) uses validated config state in
construction and exercises native mock HTTP with malformed projected output,
disconnect, grant changes and cancellation before local reference publication.
No additional live compatibility/authentication claim is made.
