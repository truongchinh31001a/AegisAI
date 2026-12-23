"""Public schemas for the local, unverified text-generation demo."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from aegis.core.contracts import Usage

DEMO_NOTICE = (
    "AegisAI là nền tảng AI có kiểm thử và thực nghiệm, chưa production-ready. "
    "Câu trả lời do mô hình tạo, chưa được xác minh; có thể sai thông tin và số liệu."
)
ASK_TIMEOUT_SECONDS = 90.0
MAX_HISTORY_MESSAGES = 24
MAX_CONTEXT_CHARACTERS = 12000
MAX_OUTPUT_TOKENS = 512


class HistoryMessage(BaseModel):
    """Untrusted conversation text; clients cannot supply instruction roles."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    role: Literal["user", "assistant"]
    content: Annotated[
        str,
        StringConstraints(
            strict=True, min_length=1, max_length=MAX_CONTEXT_CHARACTERS, pattern=r"\S"
        ),
    ] = Field(repr=False)


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    question: Annotated[
        str,
        StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=4000),
    ] = Field(repr=False)

    history: tuple[HistoryMessage, ...] = Field(
        default=(), max_length=MAX_HISTORY_MESSAGES, repr=False
    )

    @model_validator(mode="after")
    def bounded_conversation(self) -> "AskRequest":
        if len(self.history) % 2 or any(
            message.role != ("user" if index % 2 == 0 else "assistant")
            for index, message in enumerate(self.history)
        ):
            raise ValueError("History must contain complete user/assistant pairs")
        if (
            len(self.question) + sum(len(message.content) for message in self.history)
            > MAX_CONTEXT_CHARACTERS
        ):
            raise ValueError("Conversation context is too large")
        return self


class ContextPolicy(BaseModel):
    """Server-owned generation limits, also exposed before the first question."""

    window_tokens: int = Field(ge=1024, le=262144)
    max_output_tokens: int = Field(default=MAX_OUTPUT_TOKENS, ge=1)


class ContextUsage(ContextPolicy):
    """Observed token counts from the last successful attempt, not retry totals."""

    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)


class AskResponse(BaseModel):
    answer: str = Field(repr=False)
    provider: str
    model: str
    usage: Usage
    context_usage: ContextUsage | None = None
    verification_status: Literal["unverified"] = "unverified"
    notice: str = DEMO_NOTICE
