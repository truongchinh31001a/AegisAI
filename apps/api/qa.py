"""Public schemas for the local, unverified text-generation demo."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from aegis.core.contracts import Usage

DEMO_NOTICE = (
    "AegisAI là nền tảng AI có kiểm thử và thực nghiệm, chưa production-ready. "
    "Câu trả lời do mô hình tạo, chưa được xác minh; có thể sai thông tin và số liệu."
)
ASK_TIMEOUT_SECONDS = 90.0


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    question: Annotated[
        str,
        StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=4000),
    ] = Field(repr=False)


class AskResponse(BaseModel):
    answer: str = Field(repr=False)
    provider: str
    model: str
    usage: Usage
    verification_status: Literal["unverified"] = "unverified"
    notice: str = DEMO_NOTICE
