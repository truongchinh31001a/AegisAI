# Roadmap

The phases below describe planned direction, not completed functionality.
Only Phase 1 Task P1-01 is implemented in this repository. No later task IDs or
completion claims are implied by the phase descriptions.

| Phase | Name | Intended outcome | Repository status |
| --- | --- | --- | --- |
| 0 | Requirement Analysis and System Design | Requirements, boundaries and architecture decisions | Initial architecture documented; broader analysis not verified |
| 1 | LLM and Prompt Foundation | Reproducible project foundation, then model access and prompt management | P1-01 implemented; LLM and prompt modules planned |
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

Next: obtain the P1-02 specification before starting its implementation. Keep
future provider SDKs and infrastructure dependencies out until their task requires
them. Benchmark results must come from actual measured runs; none exist yet.
