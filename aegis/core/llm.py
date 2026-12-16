"""Provider-independent generation port and serializable model contracts."""

from typing import Annotated, Literal, Protocol, Self

from pydantic import Field, JsonValue, StringConstraints, model_validator

from aegis.core.contracts import Contract, Identifier, Usage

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


class ModelResponse(Contract):
    provider: Identifier
    model: Identifier
    response_id: Identifier | None = None
    messages: tuple[ModelMessage, ...] = Field(default=(), repr=False)
    structured_action: StructuredAction | None = Field(default=None, repr=False)
    usage: Usage

    @model_validator(mode="after")
    def consistent_output(self) -> Self:
        if bool(self.messages) == (self.structured_action is not None):
            raise ValueError("A response must contain either messages or one structured action")
        if any(message.role != "assistant" for message in self.messages):
            raise ValueError("Response messages must have the assistant role")
        return self


class LLMProvider(Protocol):
    """Successful results return ModelResponse; failures raise core AegisError types.

    Implementations make one attempt. This port does not execute proposed actions,
    authorize data, retry, route, stream or enforce a task-level budget.
    """

    async def generate(self, request: ModelRequest) -> ModelResponse: ...
