# Roadmap

The phases below describe planned direction, not completed functionality.
Phase 1 Tasks P1-01, P1-02 and P1-03 are implemented in this repository. No later task IDs or
completion claims are implied by the phase descriptions.

| Phase | Name | Intended outcome | Repository status |
| --- | --- | --- | --- |
| 0 | Requirement Analysis and System Design | Requirements, boundaries and architecture decisions | Initial architecture documented; broader analysis not verified |
| 1 | LLM and Prompt Foundation | Foundation, shared contracts, model access and prompts | P1-01/02/03 and P1-04 provider/retry/usage code implemented offline; prompts/runtime planned |
| 2 | RAG and Context Engineering | Retrieval and controlled context assembly | Planned |
| 3 | MCP and Tool Engineering | Typed and controlled tool integration | Planned |
| 4 | Sandbox and Security | Isolated execution and authorization policies | Planned |
| 5 | Cache and Intelligent Router | Cost-aware caching and routing | Planned |
| 6 | Evaluation Engineering | Quality, safety, cost and regression evaluation | Planned |
| 7 | Agent Harness Engineering | Reusable orchestration and agent lifecycle | Planned |
| 8 | Integration, Benchmark and Deployment | Controlled BNPL integration, measured benchmarks and deployment | Planned |

## P1-01 boundary

P1-01 provides package structure, Python 3.12/uv configuration, validated settings,
HTTP liveness, deterministic tests, quality tooling, CI configuration and initial
documentation. It does not implement any of the nine planned product modules.

## P1-02 boundary

P1-02 adds TaskRequest, Principal, Evidence, ToolCall, ToolResult, Artifact,
Budget/Usage, state/role/status vocabulary, canonical typed errors, boundary
validation and FND-01/FND-02 tests. See [contract reference](contracts.md).
It adds no provider ports/adapters, authentication, policy engine or agent execution.

## P1-03 boundary

P1-03 adds the async provider port, model message/request/response and action
envelopes, deterministic FakeLLMProvider and the first OpenAI Responses SDK adapter.
The same contract suite runs against fake and actual SDK translation behind
MockTransport; no live cloud call has been verified. Text and locally validated
action proposals work; there is no action execution. See [providers](providers.md).

## Local provider update

The user-requested Ollama adapter now runs through the same offline contract tests
as fake/OpenAI and is selected by default. The generation CLI uses configurable
`LLM_MODEL`, defaulting to the locally identified `qwen2.5:7b-instruct` tag.
OpenAI remains optional. Live smoke testing was deferred by the user.

## P1-04 implementation and acceptance boundary

Ollama, bounded retry and per-generation usage accounting are implemented with
offline tests. A single deadline covers calls and backoff; only explicitly transient
transport/service errors retry. See [retry/usage details](providers.md#p1-04-bounded-retry-and-usage-accounting).
Live acceptance remains pending by user choice. Task-wide budget reservation and
durable usage/audit belong to the harness. Prompt foundation can proceed separately;
do not mark live acceptance or financial budget enforcement complete.
Benchmark results require actual measured runs; none exist yet.
