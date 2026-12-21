# P3-03 — Versioned synthetic BNPL manifest and read-only tools

For the Vietnamese fixture-based questions, expected answers, grading criteria
and data limits, see the [synthetic business Q&A](synthetic-business-qa.md).

This implements design §0.8's three BNPL tools over public synthetic fixtures.
No live BNPL, database, SQL, model, MCP endpoint or deployed server is used.
Real field mappings, labels, prediction horizons and currency conventions remain
unknown; this profile makes no assumptions about them.

```powershell
uv run python -m apps.bnpl_smoke
```

The smoke returns the test plan's Q3/S1/A oracle: 3 transactions / USD 600,
2 flagged / USD 400. It executes three read tools and demonstrates Viewer denial
with zero client invocations. This is fixture arithmetic, not benchmark evidence.

## Contracts and composition

`aegis.core.bnpl` defines typed sources, transactions, manifests/snapshots, limits
and query results. `aegis.mcp.bnpl` implements sealing, pinned descriptors and
SyntheticBNPLClient behind the unchanged MCPClient port. `apps.bnpl_smoke` owns
fixture loading, principals, grants and composition. Domain code imports no apps,
FastAPI, HTTPX or infrastructure implementation. P3-01/P3-02 behavior is unchanged.

| Gateway alias / native tool | Required input | Behavior |
| --- | --- | --- |
| bnpl.get_data_manifest / get_data_manifest | snapshot_id | Scoped manifest and configured limits, no transaction rows |
| bnpl.get_risk_summary / get_risk_summary | snapshot_id, start, end, group_by | Counts and integer sums; group_by=currency/day, always separate currencies |
| bnpl.list_flagged_transactions / list_flagged_transactions | snapshot_id, start, end, limit, columns | Sorted flagged rows, exact projection, explicit truncation |

Closed schemas accept no SQL, caller tenant/roles, arbitrary predicates, tables,
expressions, sort clauses or writable action. The column allowlist is
transaction_id, event_time, amount_minor, currency, predicted_label,
prediction_score, prediction_time, model_version and customer_pseudonym.
Tenant/snapshot authority comes from the authenticated principal and envelope.

The server independently checks its pin/alias, current role/scope/snapshot grant
and revision. Authorization precedes snapshot lookup/decoding; current access is
checked across cooperative await points before release. No locks span awaits.
The composition root must authenticate/refresh principals; internal constructors
do not authenticate users. Gateway denials have zero client/data access.

## Versioned data and integrity

The source fixture is `fixtures/bnpl/synthetic_v1.json`, pinned in the app loader:
`5181a263868d4249b1c8b6ef40d2d4fee02976991092038dfef87c21180b6bca`.
The wheel includes the same bytes under aegis/mcp/data. Changed/oversized fixtures
fail the loader's pin check. .gitattributes pins LF for these JSON fixtures on
Windows/Linux. Independent expected values are in
`fixtures/bnpl/oracles_v1.json`; the query engine does not receive those oracles.

| Partition | Purpose |
| --- | --- |
| A/S1 | Five A rows from AT-04, including the before-start and at-end distractors |
| B/S1 | Sixth AT-04 row, USD 700, isolated from A |
| A/S2 | Changed values/model revision with separate EUR and USD rows |
| A/S3 | Unmapped amount_minor and null score; summary unavailable, smaller projections possible |
| A/S4 | Null predicted_label; no invented classification |

Sources declare capture/coverage, column mapping and scoped records. Sealing
sorts rows by (event_time, transaction_id), rejects duplicate IDs/mixed scopes,
and computes canonical data and manifest checksums. The manifest pins
manifest_version=v1, schema_version=bnpl-synthetic-v1, dataset_id=bnpl-synthetic,
row count, available columns, known model versions and timestamp/label/amount
semantics. Stored snapshots are canonical strings keyed by (tenant, snapshot).
Duplicate keys are rejected; there is no update/delete API. Reads revalidate scope,
headers, counts, ordering and checksums. These are integrity checks, not signatures.

Money uses integer amount_minor at scale 2 for this synthetic schema. Per-row
amounts are bounded at 99,999,999,999 minor units; the snapshot cap also bounds
sums below 2^53. There is no float arithmetic, FX or cross-currency total. Only
synthetic USD/EUR are supported; this is not a general currency-exponent contract.

Flagged means predicted_label equals flagged, independently of score. S1 deliberately
contains a clear row scoring 0.99 and a flagged row scoring 0.20. Nullable scores
are bounded decimal strings. Manifest labels explicitly mean
synthetic_flag_not_credit_risk; horizon is not_applicable_synthetic. No credit/default
prediction semantics, quality or real model version is inferred.

## Bounds and completeness

| Configured cap | Default / hard maximum |
| --- | --- |
| Date interval | 92 / 366 days |
| Returned rows or summary groups | 100 / 1,000 |
| Requested unique columns | 6 / 9 |
| Rows per snapshot | 1,000 / 10,000 |
| Snapshots per client | 16 / 64 |

Dates require canonical YYYY-MM-DDTHH:MM:SSZ, valid calendar dates and nonempty
`[start,end)` ordering. No date-only/naive/offset/numeric coercion. Queries must fit
the configured duration and the snapshot's declared coverage, which ends at or
before capture. Q3's exact 92 days passes; 92 days + 1 second fails.

Pinned schema row/column/type constraints reject before client dispatch. Calendar
relationships and duration execute server-side before snapshot access; coverage
requires the authorized manifest and rejects before row scanning. A rejected
semantic argument still counts the attempted port call. Limit changes alter pins.

Flagged lists project exactly requested columns in deterministic order. A cut list
returns status=partial, truncated=true and matched/flagged/returned counts.
Summary group overflow fails BUDGET_EXCEEDED rather than dropping totals. The
default 65,536-character inline output cap also applies. P3-04 adds an opt-in
[gateway data store](data-refs.md) and explicit larger result byte bound; refs are
issued by the gateway after validation. Business date/row/column quotas still apply.
Pagination and remote refs are not implemented by these business tools.

Missing/unmapped/null fields needed by a calculation or projection produce
status=unavailable, explicit missing_fields and no fabricated numeric groups/rows.
Unavailable lists have flagged_rows=null. A smaller projection can succeed when
its fields and all relevant flag labels are known. Unknown labels do not become
clear or zero flagged. Null unused scores do not invalidate a summary; an observed
amount of 0 stays known. Valid empty queries return complete empty groups/rows,
without inventing a currency group.

MCPToolResult success denotes a valid response, including partial/unavailable
business status; it does not mark TaskState.SUCCEEDED or verified financial analysis.
Results bind tenant/snapshot, manifest/schema/model versions and checksums. Saved
values confer no future access permission; every new invocation reauthorizes.

## Offline evidence and remaining gates

```powershell
uv run pytest -q tests/unit/mcp/test_bnpl.py tests/contracts/test_bnpl_tools.py tests/integration/test_bnpl_smoke.py
uv run ruff check .
uv run ruff format --check .
uv run mypy aegis apps
uv run pytest -q
```

The actual engine runs both in memory and behind P3-02 HTTP translation through
MockTransport. The mock harness binds an independent synthetic A identity; it is
not a deployed authentication service. Tests cover independent oracles, bounds,
null/zero/missing values, currency separation, corruption/duplicate IDs, immutable
versions, authorization/regrant/cancellation and metadata-only audit.
See [recorded evidence](test-plan.md#p3-03--versioned-synthetic-bnpl-manifest-và-business-tools).

Real schema/label/horizon/model mapping, authenticated live MCP, SELECT-only
credentials/views and DB write-denial are NOT RUN. Large refs, artifact writes,
general numerical/semantic verification, durable audit, task budgets and
API/worker/harness wiring stay open. MCP-05/full M04/G2 are not accepted.
Live Ollama remains deferred; no live system was contacted. P3-04 implements the
local ref subset above; durable/remote storage and production consumption stay open.

P3-05 [failure review](phase-three-acceptance.md) adds per-column projected value
checks, declared-column conditions and configured output caps to the pinned schema.
These checks preserve all valid synthetic oracle outputs but change descriptor
hashes; stored refs must still match the currently approved pin. They do not prove
an arbitrary external server respected the original query or supplied true records.
