# Retrieval smoke fixture v1

The [Vietnamese synthetic business Q&A](../docs/synthetic-business-qa.md) combines
these retrieval cases with report-policy and BNPL questions, expected answers,
manual grading criteria and data limits. It does not add executable eval cases.

Its structured counterpart is [synthetic_business_qa_v1.json](datasets/synthetic_business_qa_v1.json),
validated by [a separate JSON Schema](schemas/synthetic_business_qa_v1.schema.json).
It preserves 38 questions: 16 have existing retrieval grading components, 3 have
existing currency-summary verification components, and 19 require manual grading.
All 38 still require manual review of the full Vietnamese answer. Related regression
tests are recorded separately from answer graders. This catalog is evaluator-only,
has no direct dataset runner, and cannot be passed to `apps.retrieval_eval --dataset`.

This is a **public synthetic dev fixture**, not an unseen held-out benchmark.
It exercises pipeline/oracle wiring. The four-dimensional embeddings are explicitly
scripted for these inputs; they provide no evidence of real model quality.

- Dataset: [datasets/retrieval_smoke_v1.json](datasets/retrieval_smoke_v1.json)
- Pinned config and vector script: [configs/retrieval_smoke_v1.json](configs/retrieval_smoke_v1.json)
- Canonical dataset SHA-256:
  `94f8517de4dc4c9cae615c71047c5bfcec37253a6d4998a514daaa1e70efdcf2`
- 8 document fixtures, 4 corpus/ACL snapshots, 16 **dev** queries: 9 answerable,
  6 expected-empty, 1 expected read-scope denial. No held_out cases are supplied.

Each document pins its source checksum, prepared fingerprint and complete chunk
citations. Chunk IDs are generated once using the ingestion implementation;
relevance labels below are declared from the policy text, never produced by a
retrieval run. The runtime never rewrites pins, labels, vectors or expected results.
Changing data, chunking, metadata, labels or vectors requires a reviewed new version
and corresponding config/dataset hash; do not update gold to hide a retrieval miss.

| Case | Gold / expected outcome |
| --- | --- |
| review-before | policy-a-v1, immediately before v2's effective boundary |
| review-at | policy-a-v2, exactly at boundary |
| review-after | policy-a-v2 after boundary |
| support-synonym | guide-a; deliberately has no lexical query-term match |
| support-literal | guide-a |
| no-source-weather | Empty; corpus supplies no weather source |
| tenant-b-review | foreign-b, read as tenant-b; tenant-a policies are inaccessible |
| revoked-review | Empty; policy-a-v2 grants revoked, no fallback to v1 |
| ambiguous-review | Empty; hidden overlapping version excludes the policy timeline |
| missing-read-scope | FORBIDDEN; no retrieval success/evidence |
| expired-notice | Empty; notice-a is expired at cutoff |
| historical-notice | notice-a before cutoff |
| user-granted-private | private-a through current explicit user grant |
| denied-private | Empty; private-a has no Viewer grant |
| tenant-b-no-help | Empty; tenant-a support guide is inaccessible |
| multiple-relevant | policy-a-v2 and guide-a; both contain repayment information |

Validation checks references, duplicate IDs/inputs, declared family/query/snapshot
split isolation and consistency of gold with an independent metadata permission
oracle. The actual app composition additionally re-prepares source text and verifies
every pinned chunk before trials. No system receives relevant/forbidden/error labels.

```powershell
# Exit 0 when all strict oracles pass; uses packaged defaults, no network/model.
uv run python -m apps.retrieval_eval

# Exit 1: lexical intentionally misses support-synonym; all rows remain in report.
uv run python -m apps.retrieval_eval --systems lexical hybrid hybrid-context
```

Current fixture run: lexical 15/16 strict cases, hybrid 16/16, hybrid-context 16/16;
Recall@5 is 8/9, 9/9 and 9/9 respectively across the nine answerable queries.
These are **observed synthetic smoke results**, not the design's real Recall@5
acceptance gate or evidence that a learned model/production system is accurate.

`--split held_out` returns a safe error (exit 2) because that split is absent,
not a perfect score for zero queries. The future 120-task / 80–40 dev/held-out plan
remains separate. `runs/` is ignored local run output and excluded from distributions.

See [evaluation contracts, metrics and limitations](../docs/retrieval-evaluation.md).

## P6-03 summary-verifier conformance fixture

[Summary dataset](datasets/summary_smoke_v1.json) and
[config](configs/summary_smoke_v1.json) add a separate public synthetic **dev**
fixture: 16 cases, 3 trusted numerical references, 14 expected check reports and
2 expected denials. Canonical dataset SHA-256:
`1e51f07543cbd5c5580f61ba07f92d3163102a327ff13e2eba9b6a810c5778d1`.

```powershell
uv run python -m apps.summary_eval
```

Default smoke matches 16/16 conformance labels, including intentional FAILED and
INCOMPLETE outputs. It makes no model/tool call. This does not measure financial
answer accuracy, model quality, repair quality or an unseen held-out benchmark.
`--split held_out` safely exits 2 because the split is absent. The original
retrieval fixture above and BNPL fixtures/oracles remain unchanged. See
[case labels, checks and pending gates](../docs/summary-evaluation.md).
