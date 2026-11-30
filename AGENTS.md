# AegisAI development instructions

- Inspect existing code before modifying it.
- Implement only the requested task.
- Explain important architecture decisions.
- Preserve module boundaries: `aegis` must not depend on FastAPI, `apps`, or external
  infrastructure implementations. API and worker applications are composition roots.
- Use Python type annotations.
- Prefer simple, testable implementations.
- Never hardcode secrets.
- Never bypass authorization or security policies.
- Do not fabricate benchmark results.
- Do not mark unimplemented features as completed.
- Add tests for new behavior and failure cases.
- Run lint, type checks and tests after implementation:
  `uv run ruff check .`, `uv run ruff format --check .`,
  `uv run mypy aegis apps`, and `uv run pytest -q`.
- Report commands that could not be executed.
- Do not automatically commit or push changes without user approval.
- Update relevant documentation when behavior changes.
