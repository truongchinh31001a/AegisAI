# Phase 4 offline review P4-04

P4-05 adds a separate [authenticated bridge/local journal design reference](sandbox-bridge.md).
The P4-04 counts/evidence below remain a historical review; production authentication,
real effects and end-to-end durable runtime recovery are still not accepted.
P4-06 adds [mock wire/consumer-boundary and storage recovery evidence](sandbox-bridge-review.md)
in the companion matrix below; the P4-04/P4-05 counts remain historical.
P4-07 adds a [durable synthetic effect reference](sandbox-effects.md) and matrix
below. Real backend effects/fencing and runtime recovery are still not accepted.
P4-08 adds a [failure/recovery review](sandbox-effects-review.md) of that local
reference. Historical counts below remain tied to their respective tasks.
P4-09 adds a [separate fake backend authority](sandbox-independent-backend.md);
only the local synthetic subset is accepted, with real and multi-process gates open.
P4-10 adds [independent backend failure/recovery review](sandbox-independent-recovery.md);
its companion matrix below does not change historical counts or live acceptance.
P4-11 adds [optional local interprocess coordination](sandbox-coordinator.md);
earlier single-process limitations remain historical/legacy-path evidence.

Baseline: commit `78788d4`, 2,029 passing tests. This review adds **81 offline cases**
and fixes 11 reproduced failure/wire gaps. Full local suite: **2,110 tests passed**;
Ruff lint/format and strict mypy pass. No benchmark, coverage, remote CI, live runtime
or security certification is inferred from these results.

**Only the reviewed offline foundation is accepted for continued development.**
Full Phase 4, FR-05/S05/G3 and E2E-06/AT-06 are **NOT ACCEPTED**. The original 18-case
isolation-environment inventory/profile is unchanged and every runtime case is
**NOT_RUN**. No Docker command, image build/pull, daemon connection, host/container
code execution or actual process cleanup was performed.

## Reviewed evidence

| Scope | Local evidence / status | Limits and remaining gates |
| --- | --- | --- |
| P4-01 fake envelopes/quota decisions | PASS OFFLINE: existing contracts/fake failure/timeout/cancel tests | Inert code and simulated resources, no OS execution |
| P4-02 profile/planner/environment | PASS OFFLINE: unchanged disabled image/profile and 18 scenario inventory | No built image/runner, observed Engine/kernel/cgroups or actual sandbox |
| P4-03 supervisor/RPC lifecycle | PASS OFFLINE: prior 147 cases continue passing | Synthetic ownership/readiness/statistics/cleanup receipts, not kernel attestations |
| P4-04 lost launcher ledger | PASS OFFLINE: required instance ID; old-generation reconcile UNKNOWN => quarantine | Real durable generation/registry and orphan discovery remain NOT IMPLEMENTED |
| P4-04 supervisor restart/replay | PASS OFFLINE: same-server tenant/execution registry rejects new-lease replay; old ownership untouched | Simultaneous server + supervisor restart/resume is NOT IMPLEMENTED/NOT ACCEPTED |
| Sealed late operations | PASS OFFLINE: create/stage/start/poll/collect cannot mutate or publish after seal | Actual remote in-flight fencing and durable tombstones NOT RUN |
| Launcher wire v2 | PASS OFFLINE: strict correlation/version/operation, UTF-8/identity encoding, malformed/duplicate/deep JSON and wrong HTTP metadata rejected | Restricted mock protocol only; real authenticated service/interoperability NOT RUN |
| Runner frame v1 | PASS OFFLINE: bounded input/sample/artifact codec, exact size/hash/plan/sequence, corruption/truncation/oversize/armor controls | No interpreter, process stream reader, EOF supervisor, runner image or filesystem artifacts |
| Point-of-use refs/policy | PASS OFFLINE: existing P3 synthetic gateway materialization/revocation and cancellation tests remain passing | Production identity/auth, atomic cross-resource authorization and durable task context remain open |
| Cleanup/quarantine/capacity | PASS OFFLINE: no false clean after restart, single-attempt ownership, bounded cleanup and slot retention | No actual SIGTERM/KILL, orphan monitor, container removal, durable recovery or management API |

New tests:

- `tests/integration/test_sandbox_runtime_regressions.py`: baseline-reproducing gaps,
  generation changes at eight phases, supervisor replay, live foreign ownership and
  framed stage/control-plane separation.
- `tests/contracts/test_sandbox_launcher_wire_v2.py`: strict correlation and safe
  invalid requests, downgrade/default rejection and unhashable signal input.
- `tests/contracts/test_sandbox_runner_wire.py`: inert serialization, input/ref
  integrity, framing/armor byte caps, malformed payloads and output sequence binding.

Eleven red baseline cases reproduced: false clean after launcher ledger loss,
completed-execution replay, post-seal stage, actual code checksum/size/quota mismatch
(three cases), compressed and wrong-charset replies (two), unsafe signal argument,
and ignored query/encoding metadata (two). The implementation did not change fixture
oracles, profile budgets or isolation statuses to make tests pass. Required generation
fields and v2 correlation/framed stage intentionally replace the mock v1 wire, with
no silent negotiation/defaults or compatibility claim.

See [wire/frame specification](sandbox-wire.md), [supervisor semantics](sandbox-runtime.md)
and [ADR 0004](adr/0004-sandbox-wire-recovery-review.md).

## Recovery decisions and open acceptance

| Condition | Current fail-closed behavior | What is not implemented |
| --- | --- | --- |
| Same supervisor loses create/start reply | Reconcile its scoped lease; no replay; require settled absence/no descendants | Real transport and durable request outcome tracking |
| Caller cancel/repeated cancel | Await bounded cleanup then propagate cancellation; quarantine uncertain resources | OS termination, crash-proof cleanup worker |
| Launcher instance changes/loses ledger | Reject old-handle mutation; old lease UNKNOWN, retain quarantine | Transfer/restore authority, durable epoch registration or orphan adoption |
| Supervisor replaced, server retains ledger | Reject same tenant/execution under a new lease, leave original resource owned | Resume/adopt/unquarantine/cleanup by a new worker identity |
| Both sides restart | No durability/resume guarantee; never claim accepted recovery | Persistent ownership + atomic create/seal + authenticated reconciliation |
| Frame/wire mismatch | Safe typed failure, no stage/start/publication; owned cleanup still required | Trust in malicious runner/host or generic wire compatibility |

Before real acceptance, a separate task must supply a restricted authenticated
launcher bridge and reviewed image/runner, then prove effective non-root/rootfs/
capabilities/seccomp/namespaces/network/secret/host/socket isolation and real CPU/
RAM/PID/output/artifact/time caps. Observe controls externally; exercise loop/fork,
symlink, kill grace, cancellation/cleanup, disconnect and restart with pinned
hardware/VM/kernel/Engine/runtime/image/profile/fixtures. Missing prerequisites or
evidence remain NOT RUN, never PASS. Production authorization/audit, approval,
artifact-download checks, task budget integration and durable recovery remain open.
Live BNPL/schema/auth/SELECT-only credential gates and live Ollama remain unchanged.

## P4-05 design/reference evidence

109 new offline cases; 2,219 local full-suite tests pass with lint/format/mypy.
Mandatory auth/policy/observer ports and disabled intents are tested using synthetic
credential identities/observations. SQLite metadata survives normal close/reopen;
CAS/session fences and atomic event/record rollback are exercised on actual local files.
This accepts only the design/reference subset. It does not close the real verified
service identity, durable backend/remote-effect, lost-secret/adoption, power-loss,
or simultaneous supervisor/launcher restart gates listed above. Existing mock RPC
and the 18 NOT_RUN isolation scenarios are unchanged.

## P4-06 offline wire/recovery evidence

Baseline `ea41ecc`: 2,219 tests. 80 new cases; **2,299 full-suite tests pass**,
with Ruff lint/format and strict mypy (96 source files). Twelve regression cases
failed on baseline; two further storage incoherence cases failed before their
respective fixes. No benchmark, coverage or remote CI claim is implied.

| Scope | Local evidence / status | Remaining gate |
| --- | --- | --- |
| Bridge wire | PASS OFFLINE: correlated strict mock JSON, per-call credential, receipt-only response, safe typed errors, size/deadline/cancellation and no retries | Production verifier/listener/interoperability NOT IMPLEMENTED |
| Intent publication/review | PASS OFFLINE: exact receipt/read-back, post-commit auth/policy/fence checks, stale/fabricated intent denial, repeatable VALIDATED_NO_DISPATCH | Atomic durable consumer admission and backend fencing NOT IMPLEMENTED |
| Lost service credential / token | PASS OFFLINE: missing service authority denies before storage; rotated current owner cleanup credential can read status without token; no token reconstruction or mutation | Vault/credential provisioning/adoption NOT IMPLEMENTED |
| Lost commit/reply outcome | PASS OFFLINE: committed pending obligation remains, no automatic create/start resend, status reads do not consume/replay | Durable remote outcome protocol and actual effects NOT RUN |
| Local storage failure | PASS OFFLINE: lock contention, injected SQLITE_FULL, audit rollback, uncertain commit ack and failed rollback poison connection until pinned reopen | Actual disk exhaustion, fsync/power-loss/process crash and restore NOT RUN |
| Store/audit integrity | PASS OFFLINE: all-row takeover including CLEANED, indexed/body/pin/audit/FK coherence, fence exhaustion fail closed | Tamper-proof audit, external pin/vault/backup management NOT IMPLEMENTED |

Tests: [P4-06 regressions](../tests/integration/test_sandbox_bridge_regressions.py).
The runtime RPC v2, runner codec, fixtures, profile and 18 NOT_RUN isolation scenarios
are unchanged. No daemon connection or submitted-code execution was performed.
Full Phase 4/FR-05/S05/G3 and E2E-06/AT-06 remain NOT ACCEPTED. Live BNPL/schema/auth/
SELECT-only credentials and Ollama gates remain open.

## P4-07 durable fake effect evidence

Baseline `96d4f11`: 2,299 tests. **88 new cases; 2,387 full-suite tests pass**.
Ruff lint/format and strict mypy (100 source files) pass locally. No benchmark,
coverage, remote CI, actual process crash or production runtime claim is implied.

| Scope | Local evidence / status | Remaining gate |
| --- | --- | --- |
| Durable admission | PASS OFFLINE: unique lifetime lease/effect admission and dispatch marker, bounded immutable history, concurrent/repeated consumers denied | Real distributed admission/operational retention NOT IMPLEMENTED |
| Fake backend fence | PASS OFFLINE: current epoch/owner/revision/seal/admission and fresh auth checked in synthetic mutation transaction; separate connection takeover blocks stale consumer | Independent real backend fence/remote action protocol NOT IMPLEMENTED |
| Synthetic CREATE/START | PASS OFFLINE: stored CREATE resource must match START; no code/inputs/raw tokens persisted, no automatic ownership confirmation | Runner/image/resource observation/materialization NOT IMPLEMENTED |
| Outcome ambiguity | PASS OFFLINE: fake receipt and outcome acknowledgement separated, lost reply/commit ack/audit failure retain truthful evidence, forged acknowledgement denied | Actual remote outcome lookup, durable backend identity and crash recovery NOT RUN |
| Revoke/cancel/timeout | PASS OFFLINE: pre/post mutation authority loss, repeated/pre-cancel and storage loss; no replay, late apply blocked, applied fact retained but unauthorized publication denied | Real in-flight fencing, signals/process cleanup and service deadline NOT RUN |
| Scoped recovery | PASS OFFLINE: fresh owner cleanup plus original token; receipt→APPLIED, absent fake receipt→ABORTED atomically; no unseal/adoption | Lost-secret/vault/restore/orphan recovery NOT IMPLEMENTED |
| Storage lifecycle | PASS OFFLINE: explicit new file, no legacy auto-migration, pinned reopen, all effect evidence validated within takeover, corruption/failed rollback poison fail closed | Actual power loss/fsync/process kill/distributed storage NOT RUN |

New tests: [contracts](../tests/contracts/test_sandbox_effect_contracts.py) and
[local integration](../tests/integration/test_sandbox_effects.py). The
[offline smoke](../apps/sandbox_effects_smoke.py) recovers a lost fake reply after
pinned reopen while ownership stays QUARANTINED.

Backend effects here are synthetic receipt rows sharing SQLite's transaction domain.
APPLIED is not a real resource/cleanup assertion, and ABORTED is not proof of real
absence. No distributed exactly-once guarantee or Docker execution is accepted.
P4-06 wire/review, runtime RPC/runner codec, profile and all 18 NOT_RUN scenarios
stay unchanged. Full Phase 4/FR-05/S05/G3 and E2E-06/AT-06 remain NOT ACCEPTED.
Production auth/listener, actual backend fencing/runner/isolation, live BNPL/schema/
auth/SELECT-only credentials and live Ollama gates remain open.

## P4-08 fake-effect failure/recovery review

Baseline `826de9c`: 2,387 tests. **38 new cases; 2,425 full-suite tests pass**;
Ruff lint/format and strict mypy (100 source files) pass locally. Twelve cases
failed on baseline; three further cancellation/error cases failed before their
follow-up fix. Existing test oracles/profile/isolation inventory were preserved.

| Scope | Local evidence / status | Remaining gate |
| --- | --- | --- |
| Pending cancel / deadline | PASS OFFLINE: swallowed cancel cannot late-apply/publish; error substitution preserves pending cancel; last sync review cannot release success after elapsed deadline | Independent backend cancellation, hard OS deadline/kill NOT RUN |
| Terminal publication | PASS OFFLINE: exact fenced effect read-back after completion/recovery; uncommitted/misbound results and read-back rights/storage/epoch failures denied | Atomic remote outcome protocol and verified backend identity NOT IMPLEMENTED |
| Ownership/effect history | PASS OFFLINE: issued revision/state/fence match current history; partial restore inconsistency refused before takeover | Coherent whole-store rollback, authenticated restore/tamper resistance NOT IMPLEMENTED |
| CREATE/START dependency | PASS OFFLINE: observed START requires matching APPLIED CREATE/resource in pending/unknown/applied states; denied no-fact START can close ABORTED | Real source materialization/resource observation NOT IMPLEMENTED |
| Recovery windows | PASS OFFLINE: START 4-window matrix, lost begin/read/recovery commit ack, pinned reopen/no replay, run/cleanup scope separation | Actual process/power-loss/distributed storage/runtime restart NOT RUN |

Tests: [P4-08 regressions](../tests/integration/test_sandbox_effect_recovery.py).
The synthetic backend still shares the SQLite transaction domain. No remote
exactly-once, real absence/cleanup or runtime security result is inferred. Runtime
RPC/runner codec/bridge wire, schemas/caps and the original 18 NOT_RUN scenarios
remain unchanged. No daemon or submitted code was executed. Full Phase 4/FR-05/
S05/G3 and E2E-06/AT-06 remain NOT ACCEPTED; production auth/backend fences,
vault/adoption/restore, live BNPL/schema/auth/SELECT-only credentials and live
Ollama gates remain open.

## P4-09 independent fake backend reference

Baseline `fcbf508`: 2,425 tests. **78 new cases; 2,503 full-suite tests pass**,
with Ruff lint/format and strict mypy (106 source files). Three new-feature gaps
were reproduced before fixes; no benchmark, coverage, remote CI or actual runtime
result is inferred. Prior evidence counts above remain historical.

| Scope | Local evidence / status | Remaining gate |
| --- | --- | --- |
| Independent fence/outcomes | PASS OFFLINE: file B owns epochs/attempts/outcomes; no ownership journal access; lookup survives file A failure and backend-only reopen | Independently deployed real backend/identity/controls NOT IMPLEMENTED |
| Backend-first handover | PASS OFFLINE: quiesce before ownership claim, exact activation, stale/lower fence denial, local bootstrap serialization | Multi-process coordinator lease and cross-store atomicity NOT IMPLEMENTED |
| Single effect / provenance | PASS OFFLINE: lifetime tenant/execution/effect and lease keys, accepted IN_FLIGHT marker, same-epoch CREATE/START, new-service replay denied | Real backend request/runner/resource provenance and adoption NOT IMPLEMENTED |
| Scoped current lookup | PASS OFFLINE: fresh workload mock auth/policy, owner/token binding, run/cleanup scopes and rotated cleanup identity | Real mTLS/JWT/IAM/key lifecycle NOT IMPLEMENTED |
| Reconciliation | PASS OFFLINE: UNKNOWN is not absence; backend close/tombstone required for ABORTED; exact acknowledgement/read-back and fresh backend lookup; no cache fallback/replay | Authenticated restore, lost journal reconstruction and real orphan/cleanup NOT IMPLEMENTED |
| Failure/capacity | PASS OFFLINE: five interruption windows, lost replies/six commit-ack windows, corrupt/foreign/missing stores, IN_FLIGHT cancel/revoke/quiesce and caps | Power loss/process crash/fsync/disk quota/hostile storage NOT RUN |

Tests: [contracts](../tests/contracts/test_sandbox_backend_contracts.py) and
[two-store integration](../tests/integration/test_sandbox_independent_backend.py).
The [new smoke](../apps/sandbox_independent_effects.py) reads APPLIED with the
journal closed and reconciles after pinned reopen while ownership remains QUARANTINED.
The P4-07/08 co-located reference is retained separately, without silent migration.

Two files on one host do not establish deployed backend fencing or distributed
exactly-once. An unnotified journal-only change cannot automatically fence B;
integrated handover/seal must use the backend-first protocol. Concurrent processes
still need an external reviewed coordinator. No daemon or submitted code ran.
Profile/isolation inventory bytes and all 18 NOT_RUN statuses stay unchanged;
full Phase 4/FR-05/S05/G3 and E2E-06/AT-06 remain NOT ACCEPTED. Real backend/auth/
runner/isolation/artifacts, actual crash/restore, supervisor integration, live BNPL/
schema/auth/SELECT-only credentials and live Ollama gates remain open.

## P4-10 independent backend failure/recovery review

Baseline `ffd05e4`: 2,503 tests. The new [regression file](../tests/integration/test_sandbox_independent_recovery.py)
adds **44 cases**; full suite **2,547 tests passed**, Ruff lint/format and strict
mypy (106 source files) pass locally. Twenty-five cases failed on baseline; two
read-back COMMIT fence cases and four direct close contradiction cases were
reproduced before follow-up fixes. Thirteen additional cases verify compatible
recovery and failed acknowledgement handling. Prior fixtures/oracles stay unchanged.

| Reviewed boundary | Local evidence / status | Remaining limits |
| --- | --- | --- |
| Backend reply release | PASS OFFLINE: current exact source read-back, post-read-COMMIT fence and fresh credential/policy/owner/lease checks | Point-in-time checks; no atomic auth/A/B transaction |
| Bootstrap / activation | PASS OFFLINE: superseded replies denied before use; corrupt commands/events/outcomes cannot enable ACTIVE | Single-process bootstrap mutex only; external coordinator lease open |
| Known terminal / contradictory B | PASS OFFLINE: consumer lookup first; direct close also refuses missing/pending/conflicting source | No authority reconstruction, repair, replay or whole-store rollback guarantee |
| Owner / lease context | PASS OFFLINE: unrelated owner/tenant, misrouted load and reused ID with wrong runtime/plan/token rejected | Synthetic mock authentication, not production verifier |
| Pending and terminal recovery | PASS OFFLINE: five pending backend states, read-only matching terminal reconciliation after takeover | Ownership stays sealed/quarantined; no actual runtime absence/cleanup proof |
| Read-back storage / races | PASS OFFLINE: lost COMMIT ack poisons connection; pinned reopen; UNKNOWN registration/auth races denied | Injected metadata faults, not process kill/power loss/actual restore |

See [review and decisions](sandbox-independent-recovery.md) and
[ADR 0010](adr/0010-independent-backend-recovery-review.md). Backend checks remain
independent of journal A. No schema/wire/capacity or execution capability changed.
The profile and 18 isolation scenarios remain byte-identical and NOT_RUN. No
daemon connection or submitted code execution occurred. Real backend/auth,
multi-process coordinator, crash/restore, runner/isolation/artifacts and full
supervisor restart remain open; full Phase 4/FR-05/S05/G3 and E2E-06/AT-06 remain
NOT ACCEPTED. Live BNPL/auth/read-only credentials and Ollama gates are unchanged.

## P4-11 local interprocess bootstrap coordinator

Baseline `789b8b3`: 2,547 tests; **42 new cases**, **2,589 full-suite tests passed**.
Ruff lint/format and strict mypy (107 source files) pass locally. Evidence:
[new regressions](../tests/integration/test_sandbox_coordinator.py),
[design/recovery matrix](sandbox-coordinator.md) and
[ADR 0011](adr/0011-local-bootstrap-coordinator.md).

| Reviewed boundary | Status / evidence | Limits |
| --- | --- | --- |
| Local interprocess serialization | PASS OFFLINE: child holds C/pauses bootstrap after quiesce; competing parent cannot advance B/A | All participants must use same retained local C/pins and coordinated path |
| Provision/pins/bounded acquisition | PASS OFFLINE: explicit create/reopen, exact three pins/schema/settings, strict wait bound, no fallback | Application retains/distributes pins; no discovery or privileged bypass prevention |
| Recovery at bootstrap boundaries | PASS OFFLINE: errors/cancellation/lost lock preserve reached A/B state and deny later steps | No atomic A/B/C/auth transaction or rollback inference |
| Uncertain acquisition/release | PASS OFFLINE: no leaked lock; retire ambiguous handle; release loss suppresses composition even if B ACTIVE | Explicit pinned reopen and complete new bootstrap required |
| Helper exit | PASS OFFLINE: normal/abrupt trusted metadata helper exit releases OS SQLite lock | Not sandbox/process-tree cleanup, power loss, fsync or real runtime recovery |
| Authority/source independence | PASS OFFLINE: coordinator grants no run rights; B lookup works with A/C closed | Synthetic authentication; no production workload verifier |

This accepts the cooperating **local interprocess** mutex only. The retained legacy
path remains single-process. Distributed coordinator leases, multiple hosts/network
filesystems, hostile file replacement/coherent rollback, production auth and real
backend/runtime controls remain open. No daemon or submitted code execution; A/B
schemas, wire/profile and 18 NOT_RUN scenarios are unchanged. Full Phase 4/FR-05/
S05/G3 and E2E-06/AT-06 remain NOT ACCEPTED. Live BNPL/auth/read-only credentials
and Ollama gates remain open.
