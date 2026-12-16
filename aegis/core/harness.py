"""Ports and results for the in-process, single-attempt harness smoke loop."""

from decimal import Decimal
from typing import Annotated, Literal, Protocol, Self

from pydantic import Field, JsonValue, model_validator

from aegis.core.contracts import (
    Contract,
    Identifier,
    NonNegativeInt,
    Principal,
    TaskRequest,
    TaskState,
    ToolCall,
    ToolResult,
    Usage,
    USDCost,
)
from aegis.core.errors import ErrorCode
from aegis.core.prompts import PromptReference


class BudgetCharge(Contract):
    """Conservative charged capacity, separate from nullable measured Usage."""

    llm_calls: NonNegativeInt = 0
    tool_calls: NonNegativeInt = 0
    tokens: NonNegativeInt = 0
    cost_usd: USDCost = Decimal(0)


class HarnessConfig(Contract):
    model: Identifier
    prompt: PromptReference
    max_steps: Annotated[int, Field(strict=True, ge=1, le=32)] = 8
    max_context_messages: Annotated[int, Field(strict=True, ge=1, le=128)] = 32
    max_context_chars: Annotated[int, Field(strict=True, ge=1, le=100_000)] = 16_000
    max_output_tokens: Annotated[int, Field(strict=True, ge=16)] = 64
    operation_timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=180)] = 30.0
    # These are trusted per-operation upper bounds for the injected fake ports,
    # not prices or token estimates inferred from prompt character counts.
    llm_token_bound: Annotated[int, Field(strict=True, ge=16)] = 128
    llm_cost_bound_usd: USDCost
    tool_cost_bound_usd: USDCost

    @model_validator(mode="after")
    def consistent_bounds(self) -> Self:
        if self.llm_token_bound < self.max_output_tokens:
            raise ValueError("Token bound must cover the configured output limit")
        return self


class ToolObservation(Contract):
    result: ToolResult
    data: dict[str, JsonValue] = Field(repr=False)


class ToolExecutor(Protocol):
    """One pure fake tool invocation; no hidden LLM or infrastructure calls."""

    def validate(self, call: ToolCall) -> None: ...
    async def invoke(self, call: ToolCall, principal: Principal) -> ToolObservation: ...


class HarnessPolicy(Protocol):
    """Application-owned policy; a denial raises ForbiddenError before dispatch."""

    def authorize_task(self, task: TaskRequest, principal: Principal) -> None: ...
    def authorize_tool(self, task: TaskRequest, principal: Principal, call: ToolCall) -> None: ...


class ResultVerifier(Protocol):
    async def verify(
        self,
        candidate: dict[str, JsonValue],
        observations: tuple[ToolObservation, ...],
        task: TaskRequest,
        principal: Principal,
    ) -> None: ...


class TraceEvent(Contract):
    sequence: Annotated[int, Field(strict=True, ge=1)]
    kind: Literal["STATE", "RESERVED", "SETTLED", "ACTION", "ERROR"]
    state: TaskState
    step: NonNegativeInt
    resource: Literal["llm", "tool"] | None = None
    action: Literal["CALL_TOOL", "RUN_CODE", "FINALIZE", "STOP"] | None = None
    error_code: ErrorCode | None = None
    charged: BudgetCharge
    usage: Usage


class HarnessResult(Contract):
    task_id: Identifier
    trace_id: Identifier
    model: Identifier
    prompt: PromptReference
    state: TaskState
    reason: Literal[
        "VERIFIED",
        "STOP_REQUESTED",
        "ERROR",
        "STEP_LIMIT",
        "CONTEXT_LIMIT",
        "DEADLINE",
        "REPEATED_ACTION",
    ]
    steps: NonNegativeInt
    result: dict[str, JsonValue] | None = Field(default=None, repr=False)
    error_code: ErrorCode | None = None
    usage: Usage
    charged: BudgetCharge
    trace: tuple[TraceEvent, ...]

    @model_validator(mode="after")
    def terminal_result(self) -> Self:
        if self.state not in {
            TaskState.SUCCEEDED,
            TaskState.PARTIAL,
            TaskState.FAILED,
            TaskState.BUDGET_EXCEEDED,
        }:
            raise ValueError("Result must be terminal")
        if self.state == TaskState.SUCCEEDED:
            if self.result is None or self.error_code is not None or self.reason != "VERIFIED":
                raise ValueError("Success requires a verified candidate")
        elif self.result is not None:
            raise ValueError("Unverified candidates cannot be published")
        if self.state == TaskState.BUDGET_EXCEEDED and self.error_code != ErrorCode.BUDGET_EXCEEDED:
            raise ValueError("Budget outcome requires the budget error code")
        if self.state == TaskState.FAILED and self.error_code is None:
            raise ValueError("Failure requires an error code")
        return self
