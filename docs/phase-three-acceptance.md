# Phase 3 offline failure/regression review — P3-05

Review date: **18 December 2026**. Baseline: **a2db6b4**, P3-01–04 with
**1,580 passing tests**. P3-05 is a repository-local review of implemented code,
not a new runtime service or acceptance of live BNPL, authentication or database
read-only credentials. No live system was contacted.

**Outcome:** the offline foundation is reviewed in the scopes below. Full Phase 3,
M04 and G2 remain **NOT ACCEPTED** until the named live/integration evidence exists.
The historical [Phase 2 review](phase-two-acceptance.md) remains separate; Phase 3
tests do not close its semantic, held-out, live-model or production gates.

## Implemented-scope acceptance matrix

PASS OFFLINE applies only to the capability, environment and test named in the row.
It does not mean the complete test-plan catalogue item or production module passed.

| Area / plan | Environment and verified scope | Evidence | Status / boundary |
| --- | --- | --- | --- |
| P3-01 / MCP-01 | Approved aliases/servers and full descriptor pins; unknown, duplicate, missing or drifted tools reject before invoke | `tests/contracts/test_mcp_gateway.py`, core contracts | PASS OFFLINE; reviewed application bindings, no remote server identity proof |
| P3-01/03 / MCP-02 | Closed offline schemas, arguments, calendar/order/coverage/duration checks, row/group/column caps | Gateway contracts, BNPL unit/contracts | PASS OFFLINE synthetic; relational checks execute server-side, not arbitrary JSON Schema |
| P3-05 / MCP-02 output regression | Projected cell types/limits, nonnull published cells, declared-column presence/exclusion and configured output caps | New unit regressions + native HTTP failure chain | PASS OFFLINE; no general proof a malicious backend obeyed the original business query |
| P3-01–04 / MCP-03 | Current tenant/role/category/snapshot grants, no admin bypass, Viewer BNPL denial, revision fences and fresh resolve/invoke scopes | Gateway/BNPL/ref suites | PASS OFFLINE with caller-trusted principals; not authentication/session/token validation |
| P3-02 / MCP-01/04 | Pinned 2026-07-28 restricted HTTP/profile, strict JSON/SSE/correlation, raw byte/page/notification caps and stream cleanup | `tests/contracts/test_mcp_transport.py` | PASS OFFLINE MockTransport; no live compatibility or universal MCP conformance |
| P3-01/02/04 / MCP-04 | Typed failures, cancellation, one deadline, explicit terminal no-retry behavior, conservative incurred call counts | Gateway/transport/ref suites | PASS OFFLINE; automatic bounded retries, idempotent writes and distributed recovery are not implemented |
| P3-03 / MCP-06 manifest subset | Immutable tenant/snapshot versions, canonical checksums, explicit amount/label/coverage/model metadata | BNPL unit/contracts, pinned source fixture | PASS OFFLINE synthetic schema; real schema/horizon/currency mapping unverified |
| P3-03 / numerical oracle | Independent six-row Q3/S1 oracle: A has 3/USD600/2 flagged/USD400; B/date distractors excluded; currencies, zero and missing values explicit | `fixtures/bnpl/oracles_v1.json`, BNPL suites | PASS OFFLINE fixed arithmetic; no credit-risk/model-quality or arbitrary financial verification claim |
| P3-04 / MCP-06 refs | Local opaque refs, registered scope/pin/policy/query/checksum, byte/entry caps and current permission before use | Ref unit/contracts and CLI | PASS OFFLINE ephemeral registry; no durable/remote refs, TTL or production consumers |
| P3-05 / cross-module failure | Actual synthetic engine → native mock HTTP → gateway → local ref: bad cells/projections/quotas, disconnect, revoke/regrant and cancellation suppress publication | `tests/integration/test_phase_three_pipeline.py` | PASS OFFLINE; reads already dispatched cannot be undone |
| P3-01–05 / audit/error behavior | Safe public errors, metadata-only audits, audit failure blocks release, failed publication cleanup and coherent storage reservation | Gateway/ref suites + new regressions | PASS OFFLINE in-memory sink; not durable/signed/complete production audit |
| Module/package boundaries | Ruff, strict mypy, full pytest, packaged fixtures and CLI smokes outside checkout, domain import guard | Local checks below | PASS OFFLINE local environment; no remote CI, coverage percentage or certification inferred |

## Findings and bounded fixes

The first run of **21 new regression cases** failed against the baseline. These
are combinations of four boundary issues, not 21 production incidents:

1. **Validated constructor state:** the HTTP adapter validated a config mapping
   but used the original object for server attributes. Policy construction likewise
   indexed grants before normalizing them. Both now use validated objects; valid
   mappings no longer raise AttributeError and duplicate grants still cannot overwrite.
2. **Discovery policy failure:** unexpected errors from initial authorization or
   the final discovery fence escaped the typed/public error boundary. A follow-up
   typed-error case also found missing zero usage and a misleading denial audit.
   Both raw and already typed failures now retain zero tool-call usage and failure audit metadata.
   Denial still filters inaccessible tools; failure never becomes permission.
3. **Projected output integrity:** scalar dictionaries admitted wrong cell types,
   unknown/null labels, missing or undeclared row cells on the pinned wire schema.
   Typed results now validate each cell using transaction constraints, including
   calendar/prediction ordering. The generated pinned schema has per-column types
   and conditional declared projections; configured row/column/group output caps
   are retained. No remote refs, custom formats or schema retrieval were introduced.
4. **Storage accounting under corruption:** discard subtracted the current corrupt
   body length instead of the committed reservation. It now releases the registered
   byte size, preventing a stale positive or negative counter after discard.

Additional controls exercise all nine valid projection types, exact declared-column
behavior, configured output caps, unavailable/null semantics and duplicate grant
rejection. Fixture bytes, independent expected values, query formulae, model/provider
defaults and dependency versions are unchanged. No policy bypass, automatic retry,
new business action, actual server or credential was added.

The BNPL output-schema hardening changes full descriptor hashes. Old references
must still match the currently approved pin; they are not silently reinterpreted
under a changed schema. The original immutable data and manifest hashes remain
unchanged. Public hashes are consistency checks, not signatures or authentication.

## Cross-module failure evidence

The new pipeline uses the actual synthetic engine and the native HTTP translation
through HTTPX MockTransport, not precomputed final tool outputs. Its synthetic
server identity is independently selected by the test harness. It is not a deployed
authentication service; result scope/server metadata remain self-reported assertions.

Wrong typed cells, undeclared/missing projection cells and excessive output rows
produce VERIFICATION_FAILED before a local ref is registered. A read disconnect
maps to PROVIDER_UNAVAILABLE, closes the response, retains one attempted business
call and never retries. Revocation/regrant after the server read invalidates the
gateway's pending authorization; no ref is published. Cancellation while waiting
for body bytes closes the stream and publishes no ref. Viewer denial has zero HTTP
and business invocations. A valid 400-row ref survives normal resolution, rejects
corrupt storage, and denies a later revoked read without another body read.

This does not prove numerical truth of arbitrary server responses, enforcement of
every original query predicate by an adversarial backend, prompt-injection immunity,
production authorization, database credentials or durable recovery.

## Reproduce local evidence

```powershell
uv run ruff check .
uv run ruff format --check .
uv run mypy aegis apps
uv run pytest -q
uv build

# Focused review suite:
uv run pytest -q tests/unit/mcp/test_phase_three_regressions.py tests/integration/test_phase_three_pipeline.py

# Explicit offline compositions:
uv run python -m apps.mcp_smoke
uv run python -m apps.bnpl_smoke
uv run python -m apps.data_ref_smoke
```

All HTTP use in tests is in-process MockTransport. No live Ollama/MCP/BNPL/DB,
network benchmark, held-out evaluation or production security gate is implied.

Observed result: **1,619 full-suite tests passed**, including **39 P3-05 additions**
(29 unit regressions/controls and 10 cross-module cases). The focused review suite
passes all 39. Ruff lint/format and strict mypy (`73` source files) pass locally.
No coverage, latency, throughput or security-certification metric is claimed.

`uv build` passes. Wheel/sdist contents were checked; all three offline smokes
also pass from the wheel outside the checkout using installed dependencies.
Synthetic fixture/oracle bytes match baseline a2db6b4 exactly. All 21 draw.io pages
pass XML/unique-ID/edge-reference/top-level bounds checks, with historical pages
07–20 preserved; no visual renderer was run. 124 relative Markdown file links
were checked for existence. These checks are local, not remote CI evidence.

## Open gates — no offline substitution

| Gate | Status | Evidence required before acceptance |
| --- | --- | --- |
| Live BNPL schema/mapping | NOT RUN / NOT ACCEPTED | Reviewed actual schema, source authority, timestamp/coverage, labels/horizon, model versions, currency and missing-field semantics; independently checked query oracles |
| Real authentication | NOT IMPLEMENTED / NOT ACCEPTED | Identity/session authority, verified token issuer/audience/expiry/scopes, membership revocation and scoped credential provisioning; a supplied Principal or echoed tenant field is insufficient |
| Backend authorization | NOT RUN / NOT ACCEPTED | Authenticated server derives tenant from credentials and enforces resource/view/row access independently; cross-tenant integration denials with observed zero unauthorized reads |
| Read-only credentials / MCP-05 | NOT RUN / NOT ACCEPTED | Actual SELECT-only views and credential grants; rejected INSERT/UPDATE/DELETE/DDL/arbitrary SQL with isolated integration fixtures and observable database effects |
| Live MCP interoperability | NOT RUN | Authorized endpoint, reviewed protocol/profile/extensions, TLS/egress/DNS controls and actual disconnect/timeout/cancellation checks; mocks do not establish server compatibility |
| Durable refs/audit | NOT IMPLEMENTED | Retention/expiry, encryption/access policies, persistent metadata integrity, atomic publish/cancellation/recovery and fresh authorization at consumers |
| Workspace artifacts / write idempotency | NOT IMPLEMENTED | Explicit approval, bounded side effects, idempotency/reconciliation and scoped artifact publication; no blind read-only replay |
| Production harness/API/worker/context/sandbox use | NOT IMPLEMENTED | Authenticated composition roots, use-time checks, durable task budgets, cancellation/recovery and acceptance scenarios; data refs alone do not close this |
| Financial/semantic/model-quality benchmarks | NOT ACCEPTED | Representative reviewed oracles, held-out protocol, numerical/semantic verifier and measured runs; fixed synthetic arithmetic is insufficient |
| Live Ollama | NOT RUN — deferred by user | Explicit bounded approved model runs and actual environment/usage provenance |

Full Phase 3/M04 and G2 stay open. Continued offline coding is authorized by this
review scope; a live BNPL/auth/credential action is not implied by passing tests.
