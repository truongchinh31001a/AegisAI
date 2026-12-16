"""Provider-independent generation port and serializable model contracts."""

from typing import Annotated, Literal, Protocol, Self

from pydantic import Field, JsonValue, StringConstraints, model_validator

from aegis.core.contracts import Contract, Identifier, PositiveInt, Usage
from aegis.core.errors import ErrorCode

type Content = Annotated[str, StringConstraints(strict=True, min_length=1, pattern=r"\S")]


class ModelMessage(Contract):
    role: Literal["system", "developer", "user", "assistant"]
    content: Content = Field(repr=False)


class CallToolAction(Contract):
    """An untrusted proposal; tool availability/arguments/authorization are separate checks."""

    type: Literal["CALL_TOOL"]
    tool_name: Identifier
    arguments: dict[str, JsonValue] = Field(repr=False)


class RunCodeAction(Contract):
    type: Literal["RUN_CODE"]
    code: Content = Field(repr=False)


class FinalizeAction(Contract):
    type: Literal["FINALIZE"]
    result: dict[str, JsonValue] = Field(repr=False)


class StopAction(Contract):
    type: Literal["STOP"]
    reason: Content = Field(repr=False)


type StructuredAction = Annotated[
    CallToolAction | RunCodeAction | FinalizeAction | StopAction,
    Field(discriminator="type"),
]


class ActionEnvelope(Contract):
    action: StructuredAction


class ModelRequest(Contract):
    model: Identifier
    messages: Annotated[tuple[ModelMessage, ...], Field(min_length=1, repr=False)]
    output_mode: Literal["text", "action"] = "text"
    max_output_tokens: Annotated[int, Field(strict=True, ge=16)] = 256
    timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=180)] = 30.0


class RetryPolicy(Contract):
    """Attempts include the first call; one disables retries but keeps accounting."""

    max_attempts: Annotated[int, Field(strict=True, ge=1, le=8)] = 3
    base_delay_seconds: Annotated[float, Field(strict=True, gt=0, le=30)] = 0.25
    max_delay_seconds: Annotated[float, Field(strict=True, gt=0, le=30)] = 2.0

    @model_validator(mode="after")
    def ordered_delays(self) -> Self:
        if self.base_delay_seconds > self.max_delay_seconds:
            raise ValueError("Base delay must not exceed maximum delay")
        return self


class GenerationAttempt(Contract):
    """Content-free accounting for one dispatched provider call."""

    attempt: PositiveInt
    usage: Usage
    error_code: ErrorCode | None = None


class ModelResponse(Contract):
    provider: Identifier
    model: Identifier
    response_id: Identifier | None = None
    messages: tuple[ModelMessage, ...] = Field(default=(), repr=False)
    structured_action: StructuredAction | None = Field(default=None, repr=False)
    usage: Usage
    attempts: tuple[GenerationAttempt, ...] = ()

    @model_validator(mode="after")
    def consistent_output(self) -> Self:
        if bool(self.messages) == (self.structured_action is not None):
            raise ValueError("A response must contain either messages or one structured action")
        if any(message.role != "assistant" for message in self.messages):
            raise ValueError("Response messages must have the assistant role")
        return self


class LLMProvider(Protocol):
    """Successful results return ModelResponse; failures raise core AegisError types.

    Raw adapters make one attempt; a bounded retry decorator may compose this port.
    This port does not execute actions, authorize data, route, stream or enforce a
    task-level budget. Decorated responses expose aggregate usage and attempt records.
    """

    async def generate(self, request: ModelRequest) -> ModelResponse: ...
