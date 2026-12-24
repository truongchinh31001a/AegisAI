# ADR 0018 — Versioned structured-summary conformance evaluation

Status: Accepted for P6-03 offline EVAL-03/04/05 subset; full G5 pending.

## Context

P6-01/02 provide deterministic verification and bounded fake repair. They lack a
versioned, independently labeled conformance dataset and reusable runner/report
reader with explicit denominators. Existing retrieval evaluation has different
observations/metrics and remains unchanged. Full task/held-out evaluation is open.

## Decision

Add concrete summary-conformance contracts, independent dataset validation and a
bounded one-system runner. Ship sixteen public synthetic dev cases, a pinned
authority registry derived from original independent BNPL fixtures, complete
expected check labels and a separate dataset-bound config. Do not generate expected
labels from verifier output or call public dev fixtures unseen held-out evidence.

Pass only scope/principal/candidate into the evaluated system. Trusted oracle
source construction is separate from case expected outcomes. Apps composes a
fresh synthetic authority/verifier per case, records real provenance and loads
packaged pinned inputs; the evaluation domain has no SDK/apps/transport dependency.

Keep every failed case in metrics, distinguish report/denial denominators and
preserve missing/error usage. Foreign/pinned report mismatches and false acceptance
cannot pass on an affirmative status alone. Bound trials and case/run deadlines,
preserve cancellation and reject late replies. An aborted run cannot publish a
complete report from its successful prefix.

Require internal report consistency plus an external dataset/config reader.
Self-declared hashes cannot prove a complete evaluation; the external reader
compares the exact planned cases and all pins even after coordinated rehashing.

## Consequences

The smoke measures verifier conformance on known synthetic cases, not model
quality, financial accuracy, safety rate or optimization savings. Dataset family/
content guards detect declared leakage; they cannot establish unseen exposure or
semantic independence. Checksums and source hashes are not authenticity proofs.

The full task/repair runner, representative 120-task/held-out data, B0–B3,
semantic/artifact checks and real production/benchmark/G5 acceptance stay pending.
Existing local live/Compose evidence and the eighteen NOT_RUN sandbox isolation
cases remain unchanged. See [scope and evidence](../summary-evaluation.md).
