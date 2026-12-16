"""P1-07 unit fault injection; no registry implementation, SDK, network or real tool."""

import asyncio
from decimal import Decimal

import pytest
from pydantic import JsonValue

from aegis.core.contracts import Budget, Principal, TaskRequest, TaskState, ToolCall, Usage
from aegis.core.errors import ForbiddenError, InvalidInputError
from aegis.core.harness import HarnessConfig, ToolObservation
from aegis.core.json import parse_json
from aegis.core.llm import (
    ActionEnvelope,
    FinalizeAction,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    StopAction,
)
from aegis.core.prompts import PromptBundle, PromptReference
from aegis.harness.loop import MinimalHarness
from aegis.harness.runtime import RunTrace

PIN = PromptReference(prompt_id="unit", version="v1", content_hash="0" * 64)


def config() -> HarnessConfig:
    return HarnessConfig(
        model="synthetic", prompt=PIN, llm_cost_bound_usd=Decimal(0), tool_cost_bound_usd=Decimal(0)
    )


def task() -> TaskRequest:
    return TaskRequest(
        task_id="unit-task",
        user_id="unit-user",
        tenant_id="unit-tenant",
        task_type="unit",
        input={},
        budget=Budget(max_duration_seconds=1, max_cost_usd=Decimal(0)),
    )


def principal() -> Principal:
    return Principal(user_id="unit-user", tenant_id="unit-tenant", policy_version="unit-v1")


class PromptStub:
    calls = 0

    def render(
        self,
        prompt_id: str,
        version: str,
        variables: dict[str, JsonValue],
        *,
        expected_hash: str | None = None,
    ) -> PromptBundle:
        self.calls += 1
        assert expected_hash == PIN.content_hash
        return PromptBundle(
            reference=PIN,
            messages=(ModelMessage(role="user", content="unit data"),),
            output_schema={},
            render_hash="1" * 64,
        )

    def validate_output(self, reference: PromptReference, text: str) -> dict[str, JsonValue]:
        return ActionEnvelope.model_validate(parse_json(text)).model_dump(mode="json")


class NoTools:
    def validate(self, call: ToolCall) -> None:
        raise AssertionError("Failure cases must not validate or execute tools")

    async def invoke(self, call: ToolCall, identity: Principal) -> ToolObservation:
        raise AssertionError("Failure cases must not execute tools")


class TaskOnlyPolicy:
    def authorize_task(self, request: TaskRequest, identity: Principal) -> None:
        assert request.user_id == identity.user_id

    def authorize_tool(self, request: TaskRequest, identity: Principal, call: ToolCall) -> None:
        raise ForbiddenError()


class VerifierStub:
    calls = 0

    async def verify(
        self,
        candidate: dict[str, JsonValue],
        observations: tuple[ToolObservation, ...],
        request: TaskRequest,
        identity: Principal,
    ) -> None:
        self.calls += 1


class ProviderStub:
    def __init__(self, response: ModelResponse | None = None) -> None:
        self.calls = 0
        self.response = response or ModelResponse(
            provider="fake",
            model="synthetic",
            structured_action=FinalizeAction(type="FINALIZE", result={}),
            usage=Usage(llm_calls=1, total_tokens=5, cost_usd=Decimal(0)),
        )

    async def generate(self, request: ModelRequest) -> ModelResponse:
        self.calls += 1
        return self.response


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["model", "prompt", "llm_cost_bound_usd", "tool_cost_bound_usd"])
async def test_missing_required_configuration_is_rejected_before_any_port(field: str) -> None:
    values = config().model_dump(mode="python")
    values.pop(field)
    missing = HarnessConfig.model_construct(**values)
    provider, prompts, verifier = ProviderStub(), PromptStub(), VerifierStub()
    harness = MinimalHarness(provider, prompts, NoTools(), TaskOnlyPolicy(), verifier)
    with pytest.raises(InvalidInputError):
        await harness.run(task(), principal(), missing)
    assert provider.calls == prompts.calls == verifier.calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout", [0.0, -1.0, float("nan"), float("inf"), 181.0])
async def test_invalid_timeout_configuration_does_not_begin_execution(timeout: float) -> None:
    provider, prompts = ProviderStub(), PromptStub()
    harness = MinimalHarness(provider, prompts, NoTools(), TaskOnlyPolicy(), VerifierStub())
    with pytest.raises(InvalidInputError):
        await harness.run(
            task(), principal(), config().model_copy(update={"operation_timeout_seconds": timeout})
        )
    assert provider.calls == prompts.calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["text", "both", "nested", "provenance", "output_tokens"])
async def test_invalid_provider_output_stops_before_verification(mutation: str) -> None:
    response = ProviderStub().response
    if mutation == "text":
        response = response.model_copy(
            update={
                "structured_action": None,
                "messages": (ModelMessage(role="assistant", content="not an action"),),
            }
        )
    if mutation == "both":
        response = response.model_copy(
            update={
                "messages": (ModelMessage(role="assistant", content="SYNTHETIC_PRIVATE_CANARY"),)
            }
        )
    if mutation == "nested":
        response = response.model_copy(
            update={
                "structured_action": StopAction.model_construct(
                    type="UNKNOWN", reason="SYNTHETIC_PRIVATE_CANARY"
                )
            }
        )
    if mutation == "provenance":
        response = response.model_copy(update={"response_id": "invalid id"})
    if mutation == "output_tokens":
        response = response.model_copy(
            update={
                "usage": Usage(
                    llm_calls=1,
                    input_tokens=0,
                    output_tokens=65,
                    total_tokens=65,
                    cost_usd=Decimal(0),
                )
            }
        )
    provider, verifier = ProviderStub(response), VerifierStub()
    harness = MinimalHarness(provider, PromptStub(), NoTools(), TaskOnlyPolicy(), verifier)
    result = await harness.run(task(), principal(), config())
    assert result.state == TaskState.FAILED
    assert result.error_code == "VERIFICATION_FAILED"
    assert result.result is None
    assert provider.calls == 1 and verifier.calls == 0
    assert result.usage.llm_calls == 1
    assert "SYNTHETIC_PRIVATE_CANARY" not in result.model_dump_json()


@pytest.mark.asyncio
async def test_task_deadline_cancels_blocked_verifier_and_never_publishes_candidate() -> None:
    cleaned = asyncio.Event()

    class BlockedVerifier(VerifierStub):
        async def verify(
            self,
            candidate: dict[str, JsonValue],
            observations: tuple[ToolObservation, ...],
            request: TaskRequest,
            identity: Principal,
        ) -> None:
            self.calls += 1
            try:
                await asyncio.Event().wait()
            finally:
                cleaned.set()

    provider, verifier = ProviderStub(), BlockedVerifier()
    result = await asyncio.wait_for(
        MinimalHarness(provider, PromptStub(), NoTools(), TaskOnlyPolicy(), verifier).run(
            task(), principal(), config()
        ),
        timeout=2,
    )
    assert cleaned.is_set() and verifier.calls == 1
    assert result.state == TaskState.BUDGET_EXCEEDED
    assert result.reason == "DEADLINE"
    assert result.result is None
    assert result.usage.llm_calls == 1 and result.usage.total_tokens == 5


@pytest.mark.asyncio
async def test_late_verifier_completion_does_not_become_success() -> None:
    now = [0.0]

    class LateVerifier(VerifierStub):
        async def verify(
            self,
            candidate: dict[str, JsonValue],
            observations: tuple[ToolObservation, ...],
            request: TaskRequest,
            identity: Principal,
        ) -> None:
            now[0] = 2.0

    result = await MinimalHarness(
        ProviderStub(),
        PromptStub(),
        NoTools(),
        TaskOnlyPolicy(),
        LateVerifier(),
        clock=lambda: now[0],
    ).run(task(), principal(), config())
    assert result.error_code == "BUDGET_EXCEEDED"
    assert result.reason == "DEADLINE"
    assert result.result is None
    assert result.usage.total_tokens == 5


@pytest.mark.asyncio
async def test_cancellation_during_verification_preserves_trace_and_measured_usage() -> None:
    started, cleaned = asyncio.Event(), asyncio.Event()

    class BlockedVerifier(VerifierStub):
        async def verify(
            self,
            candidate: dict[str, JsonValue],
            observations: tuple[ToolObservation, ...],
            request: TaskRequest,
            identity: Principal,
        ) -> None:
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaned.set()

    trace = RunTrace()
    harness = MinimalHarness(
        ProviderStub(), PromptStub(), NoTools(), TaskOnlyPolicy(), BlockedVerifier()
    )
    operation = asyncio.create_task(harness.run(task(), principal(), config(), trace=trace))
    await asyncio.wait_for(started.wait(), timeout=1)
    operation.cancel()
    with pytest.raises(asyncio.CancelledError):
        await operation
    assert cleaned.is_set()
    assert trace.events[-1].state == TaskState.CANCELLED
    assert trace.events[-1].usage.total_tokens == 5
    assert trace.events[-1].usage.llm_calls == 1
