# ADR 0004 — Generation-fenced mock recovery and serialize-only runner framing

Status: Accepted for the P4-04 offline review; full runtime/recovery gates remain open.

## Context

P4-03 had mock lifecycle evidence but a replacement launcher with an empty ledger
could claim absent/clean for an old lease, and a new supervisor could replay a
completed execution using a fresh lease. Stage checked the request hash without
independently validating all declared code metadata. Correlation and runner byte
framing needed a review before any actual launcher/runner implementation.

## Decision

Bind each lease/inspection to the runtime instance learned at preflight. A new
instance cannot attest old ownership; return UNKNOWN and quarantine instead of
releasing a slot. Retain tenant/execution identity at the same mock server and reject
new-lease replay. Seal stage/start/poll/collect, including late stage after cancel.
None of this supplies durable recovery or an automatic right to adopt old resources.

Use mock RPC v2 with exact request-ID/operation correlation, required generation
fields, uncompressed UTF-8 JSON and strict metadata. Do not negotiate down to v1 or
invent missing fields. Carry canonical base64 runner INPUT frames in stage; never
insert ownership credentials in runner bodies. The bounded frame codec supports
INPUT/SAMPLE/ARTIFACTS and checks byte length, checksum, plan/kind/sequence and
actual code/input provenance. Execution remains disabled and data stays inert.

Keep the codec in the domain with only core/stdlib dependencies and HTTP specifics
in application adapters. Current mock samples/artifacts pass through serialization
only; no process reader, filesystem extraction or interpreter is added.

## Consequences

Old mock peers must migrate together; no external compatibility is claimed. Eleven
baseline regressions fail before the fixes; current regression/contract controls
accept only the offline subset. A real launcher must durably fence generation and
ownership, authenticate callers and implement bounded I/O/process supervision.
Simultaneous supervisor/launcher restart remains unimplemented/unaccepted.

See [Phase 4 matrix](../phase-four-acceptance.md) and [wire specification](../sandbox-wire.md).
