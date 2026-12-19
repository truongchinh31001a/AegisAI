# ADR 0006 — Bridge wire receipts and uncertain storage recovery

Status: Accepted for P4-06 offline review only. Real effects and isolation remain open.

## Context

P4-05 has disabled intents and a local ownership journal. A journal commit can
succeed before a caller loses its reply or authority. Internal intent/record JSON
contains sensitive ownership metadata and cannot become a public wire response.
A failed commit acknowledgement or rollback also makes connection reuse unsafe.

## Decision

Keep the HTTP adapter in apps, require explicit MockTransport, per-call synthetic
authentication, strict correlated envelopes and redacted BridgeReceipt results.
Do not expose internal intents, consumer/dispatch/bootstrap/adoption endpoints or
raw credentials/tokens/digests. Recheck exact committed/read-back state and current
authority before publication. Add an internal current-intent review that explicitly
returns VALIDATED_NO_DISPATCH without consuming or claiming the intent.

Allow current same-owner cleanup authority to inspect redacted status by lease ID
after raw ownership-token loss. This is read-only and cannot grant mutation or
reconstruct the lost secret. Keep original token requirements for mutations.

Retire the SQLite connection after uncertain COMMIT or failed rollback. Recovery
requires explicit reopen with externally retained store ID, validation of ownership
and audit coherence, then trusted takeover/quarantine. Never replay create/start,
reset corrupt authority or treat an error as proof that no commit happened.

## Consequences

The mock wire and local recovery decisions have offline regression evidence.
No atomic consumer admission/backend fence or exactly-once effect claim is supplied.
Actual auth, listener, secret recovery, process/power-loss/storage restore and full
runtime reconciliation still require separate implementation and acceptance.
See [wire and recovery review](../sandbox-bridge-review.md).
