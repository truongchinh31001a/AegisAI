# P4-04 launcher wire and inert runner framing review

This specifies and tests mock launcher messages and a **serialize-only** runner
codec. It provides no runner, stdin/stdout process reader, Docker bridge, daemon
connection, shell, code interpreter or filesystem extraction. All code remains
opaque text. See [failure/recovery acceptance matrix](phase-four-acceptance.md).
P4-05 adds an independent [auth/ownership design reference](sandbox-bridge.md);
the mock v2 wire below stays unchanged and gains no implicit production authentication.

## Launcher RPC v2

The existing fixed mock endpoint `/v1/runtime/{operation}` is unchanged. The exact
request is `{protocol, request_id, operation, payload}`; a successful response is
`{protocol, request_id, operation, result}`. `protocol` must be
`aegis-runtime-mock-v2`. The 32-lowercase-hex request ID is generated per call and
echoed unchanged, as is the operation. IDs correlate replies; they do not provide
authentication or general RPC idempotency. Operations/payload keys use an allowlist.

The client rejects missing/wrong IDs, wrong operations, extra fields, malformed/
duplicate/deep/non-finite JSON, foreign handles and protocol downgrade. Server
validation maps bad input to safe HTTP failures before mutation. The wire requires
uncompressed UTF-8 JSON: content type `application/json`, optionally `charset=utf-8`,
and no Content-Encoding other than identity. The client requests identity encoding
and rejects compression before consuming a response body. Query/fragment routing,
unknown metadata and arbitrary Docker options are rejected. All calls still use
mandatory HTTPX MockTransport, fixed `.invalid` URL, bounded bytes/time, closed
responses and no retry. This is not general HTTP/Docker wire conformance.

### Runtime generation and replay

Readiness now supplies `runtime_instance_id`; the supervisor binds its lease to
that instance after preflight and before create. Every lease/handle carries the
required instance ID, plus random lease ID/token and plan checksum. Inspection must
match both that instance and profile/image. There is no legacy default for the new
field. A replacement mock instance cannot attest an old lease: reconciliation
returns UNKNOWN/unsettled and the supervisor quarantines its capacity.

The mock server also retains `(tenant_id, execution_id)` across its own resource
records, including completed ones. A new supervisor/new lease cannot replay that
execution on the same server. Duplicate create is denied without starting a second
resource or cleaning a differently owned resource. Namespace scope remains tenant
bound. Reconciliation seals stage/start/poll/collect as well as create, rejecting
late operations after cancellation. Owned inspect/signal/remove/reconcile remain
available to cleanup. A new lease's confirmed absence says nothing about another
lease's live resource.

These records/tombstones are bounded and in memory. A real launcher must rotate
its generation on ledger loss and durably register/fence/reconcile operations.
This implementation does not recover lost authority, discover orphans, unquarantine
slots, resume execution or solve simultaneous supervisor/launcher restart.

RPC v1 is deliberately incompatible: new required generation/correlation and framed
stage data cannot be filled from defaults or negotiated down. Both mock peers use
v2; no external launcher client/server was connected or migration-tested.

## Runner frame v1

[`RunnerFrame`](../aegis/core/sandbox_runner.py) and the
[pure codec](../aegis/sandbox/runner_wire.py) define a binary envelope with this layout:

| Offset | Size | Value |
| --- | --- | --- |
| 0 | 9 bytes | ASCII `AEGISRUN` followed by binary version `0x01` |
| 9 | 4 bytes | Unsigned big-endian canonical-JSON body length |
| 13 | 32 bytes | SHA-256 of the exact body bytes |
| 45 | Declared length | UTF-8 canonical JSON body |

The body is at most **5 MiB**; exactly one whole frame is accepted. Incorrect magic/
version, header/body truncation, oversized/mismatched length, trailing bytes,
concatenated frames, bad checksum, invalid UTF-8, duplicate keys, non-finite/deep JSON
and noncanonical encoding are rejected with a safe verification error. Hashes detect
integrity mismatch; they are not signatures, authorization or malicious-runner proof.
There is no streaming accumulator or process attachment implementation yet.

The JSON includes `protocol=aegis-runner-frame-v1`, `execution=disabled`, kind, full
plan checksum and sequence, with exactly one matching payload:

| Kind | Sequence | Payload / checks |
| --- | --- | --- |
| INPUT | 0 | RuntimeInput: opaque code and approved JSON datasets; verify actual UTF-8 code bytes/length/hash/quota, complete original spec/request hash, ref identity/canonical bytes/checksum |
| SAMPLE | 1–1024 for poll | RuntimeSample only; mock state/exit/observations/output deltas; caller supplies exact expected sequence and plan |
| ARTIFACTS | Next sequence, at most 1025 | Checksummed UTF-8 artifact fixtures; unique IDs/case-folded relative paths and tenant/task scope; supervisor applies resource/output/artifact quotas |

Canonical JSON is the existing sorted compact UTF-8 representation with non-finite
numbers forbidden; absent optional payloads are omitted. Defaults are serialized
explicitly. Kind/payload/sequence must agree and decoding requires the exact expected
plan, kind and sequence. Thus a stale sample or another plan's frame cannot be
treated as the next runner observation.

Frames contain no launcher lease, ownership token, Principal scopes, host paths,
environment variables or executable command options inserted by the launcher.
Code/dataset text is not a secret-redaction channel; it remains explicit approved
data. The codec never interprets code, opens a file or starts a process. A valid
frame cannot grant permission to stage/start/use saved data; supervisor policy and
fresh input authorization remain required.

RPC `stage` now accepts `{handle, runner_frame}`; `runner_frame` is canonical standard
base64 of this binary INPUT frame. Noncanonical padding, whitespace, invalid ASCII
or oversized armor is rejected before decode. The control handle/token stays outside
the runner body. There is no compatibility fallback to the old plain `input` field.
The mock server decodes/validates before marking staged; mock SAMPLE/ARTIFACTS data
also round-trips through the codec before forming a scoped RPC result. It does not
simulate actual runner parsing, delivery, kernel behavior or file collection.

Framing/base64 overhead counts against the independent RPC byte caps. The existing
6 MiB default request cap (8 MiB hard ceiling) is not silently enlarged; a larger
configured profile may need a larger explicit transport cap or fail boundedly.
Logical input/outputs and supervisor limits still apply independently.

## Tests and remaining runtime requirements

```powershell
uv run pytest -q tests/contracts/test_sandbox_runner_wire.py tests/contracts/test_sandbox_launcher_wire_v2.py tests/integration/test_sandbox_runtime_regressions.py
```

Tests cover inert Unicode/invalid Python, boundaries and corrupt/truncated/wrong-plan
frames, unknown kinds/versions/fields, metadata/hash/size forgery, no control tokens
in runner bodies, request/reply correlation, compressed/malformed metadata, lost
ledger/generation changes at each lifecycle stage, new-supervisor replay and sealed
late stage. Eleven cases failed against P4-03 before the fixes. This is offline
serialization/lifecycle evidence, not measured isolation or production recovery.

Real runner I/O framing/EOF and bounded incremental reading, executable image,
trusted launcher authentication, durable ownership/generation state, real OS output/
cgroup monitoring and secure artifact extraction remain unimplemented/unreviewed.
All 18 isolation scenarios remain NOT_RUN; full FR-05/S05/G3 and E2E-06/AT-06 remain
NOT ACCEPTED. No Docker daemon or submitted host/container code execution occurred.
