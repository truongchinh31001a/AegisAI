# Roadmap

The phases below describe planned direction, not completed functionality.
Phase 1 Tasks P1-01 and P1-02 are implemented in this repository. No later task IDs or
completion claims are implied by the phase descriptions.

| Phase | Name | Intended outcome | Repository status |
| --- | --- | --- | --- |
| 0 | Requirement Analysis and System Design | Requirements, boundaries and architecture decisions | Initial architecture documented; broader analysis not verified |
| 1 | LLM and Prompt Foundation | Reproducible foundation and shared contracts, then model access and prompts | P1-01/P1-02 implemented; providers, prompts and runtime planned |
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

Next: **P1-03 — FakeLLMProvider and the first provider adapter**, defining the
provider request/response contract with that implementation. Keep
future provider SDKs and infrastructure dependencies out until their task requires
them. Benchmark results must come from actual measured runs; none exist yet.
