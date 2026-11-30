# ADR 0001: Modular monolith with a dedicated worker

- Status: Accepted
- Date: 2026-12-01
- Scope: Initial architecture; only the P1-01 foundation is implemented

## Context

AegisAI will provide a reusable, secure, cost-aware and evaluation-driven agent
harness across nine modules. The first intended use case is financial risk
analysis, with BNPL_BIG_DATA acting as an independent external data platform.
The development environment must remain reproducible and usable locally on
Windows 11 without requiring external services or a GPU.

The project needs clear boundaries for future model, retrieval, tool, execution,
policy and evaluation capabilities. Their implementation and scaling needs are
not yet established, so distributed deployment would introduce operational work
before those requirements are known.

## Decision

Use a modular monolith in one Python repository and distribution, with an API
application and a dedicated worker application as composition roots. Keep
reusable logic in `aegis`, independent of FastAPI and concrete infrastructure.
Use typed contracts and dependency injection where concrete task requirements
justify them. Do not create speculative implementations.

P1-01 supplies only settings, API liveness, tests and development tooling.
The worker package reserves the application boundary; its runtime, task transport,
delivery guarantees and scheduling are deferred. Future BNPL_BIG_DATA integration
must go through controlled MCP tools or APIs.

## Alternatives considered

- **Microservices per module:** independent deployment and scaling, but adds network
  contracts, service coordination and operational complexity before they are needed.
- **A single application with mixed transport and domain code:** fast initial setup,
  but encourages framework coupling and makes module isolation harder to test.
- **An existing agent framework as the core:** can accelerate some workflows, but
  makes reusable contracts and lifecycle decisions depend on that framework.

## Trade-offs

A shared codebase simplifies local work, dependency management and refactoring.
The API/worker boundary provides a future place for background workloads without
requiring a service per module. Module boundaries still depend on disciplined
imports, reviews and tests; Python packages alone do not enforce isolation.

Modules initially share a release and dependency environment. Separate worker
execution will add lifecycle and task-delivery concerns when implemented. Scaling
individual modules independently may later justify extraction after measurements.

## Consequences

- API and worker applications assemble dependencies; the core does not import them.
- Core configuration can use Pydantic without depending on the HTTP framework.
- Model SDKs, brokers, database drivers and other infrastructure are deferred.
- Security and evaluation remain design requirements; no policy engine,
  execution isolation or evaluation framework is claimed by P1-01.
- Reconsider service extraction only with concrete operational or scaling evidence.
- Keep tests local and deterministic and document future modules as planned.
