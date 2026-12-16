"""Validated data exchanged across AegisAI module boundaries (design section 0.6).

These are internal contracts, not public HTTP request schemas or authorization
decisions. Applications must obtain identity from authentication and check access
before consuming any tenant, evidence, data or artifact reference.
"""

from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    ValidationError,
    model_validator,
)

from aegis.core.errors import ErrorCode, InvalidInputError

type Identifier = Annotated[str, StringConstraints(strict=True, min_length=1, pattern=r"^\S+$")]
type Reference = Annotated[str, StringConstraints(strict=True, min_length=1, pattern=r"\S")]
type NonNegativeInt = Annotated[int, Field(strict=True, ge=0)]
type PositiveInt = Annotated[int, Field(strict=True, gt=0)]
type USDCost = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]
type SHA256 = Annotated[str, StringConstraints(strict=True, pattern=r"^[0-9a-f]{64}$")]
type MimeType = Annotated[
    str,
    StringConstraints(strict=True, pattern=r"^[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+$"),
]


class Contract(BaseModel):
    """Reject undeclared fields and revalidate existing instances at boundaries.

    Frozen fields prevent reassignment; nested JSON objects remain mutable. This
    model is not a deep immutable snapshot or a security boundary.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        validate_default=True,
        revalidate_instances="always",
        allow_inf_nan=False,
        hide_input_in_errors=True,
    )


class Role(StrEnum):
    ADMIN = "admin"
    ANALYST = "analyst"
    VIEWER = "viewer"


class ToolStatus(StrEnum):
    SUCCESS = "success"
    ERROR = "error"


class EvidenceSourceType(StrEnum):
    DOCUMENT = "document"
    TOOL = "tool"
    DATASET = "dataset"
    ARTIFACT = "artifact"


class TaskState(StrEnum):
    """State vocabulary only; transitions and execution belong to the harness."""

    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    VERIFYING = "VERIFYING"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    RETRY_PENDING = "RETRY_PENDING"
    SUCCEEDED = "SUCCEEDED"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"


class Budget(Contract):
    """Declared caps, not a reservation/enforcement implementation.

    A USD cap is required: callers configure it instead of assuming unlimited or
    free execution. Zero call/token/cost caps can intentionally disable actions.
    """

    max_llm_calls: NonNegativeInt = 8
    max_tool_calls: NonNegativeInt = 12
    max_tokens: NonNegativeInt = 20_000
    max_duration_seconds: PositiveInt = 180
    max_cost_usd: USDCost


class Usage(Contract):
    """Reported measurements; absent values are unknown, never fabricated zeros."""

    llm_calls: NonNegativeInt | None = None
    tool_calls: NonNegativeInt | None = None
    input_tokens: NonNegativeInt | None = None
    output_tokens: NonNegativeInt | None = None
    total_tokens: NonNegativeInt | None = None
    cost_usd: USDCost | None = None

    @model_validator(mode="after")
    def consistent_tokens(self) -> Self:
        if self.total_tokens is not None:
            known_tokens = (self.input_tokens or 0) + (self.output_tokens or 0)
            if self.total_tokens < known_tokens:
                raise ValueError("total_tokens cannot be less than known input and output tokens")
            if (
                self.input_tokens is not None
                and self.output_tokens is not None
                and self.total_tokens != known_tokens
            ):
                raise ValueError("total_tokens must equal input_tokens plus output_tokens")
        return self


class Principal(Contract):
    """Server-authenticated identity metadata; no role or scope is granted by default."""

    user_id: Identifier
    tenant_id: Identifier
    roles: tuple[Role, ...] = ()
    scopes: tuple[Identifier, ...] = ()
    policy_version: Identifier


class TaskRequest(Contract):
    """Internal task envelope; user_id and tenant_id must be bound by the server."""

    task_id: Identifier
    user_id: Identifier
    tenant_id: Identifier
    task_type: Identifier
    input: dict[str, JsonValue] = Field(repr=False)
    budget: Budget
    snapshot_id: Identifier | None = None


class Evidence(Contract):
    id: Identifier
    source_type: EvidenceSourceType
    source_ref: Reference
    version: Identifier
    checksum: SHA256


class ToolCall(Contract):
    call_id: Identifier
    tool_name: Identifier
    arguments: dict[str, JsonValue] = Field(repr=False)
    idempotency_key: Identifier


class ToolResult(Contract):
    status: ToolStatus
    data_ref: Reference | None = None
    evidence_refs: tuple[Identifier, ...] = ()
    error_code: ErrorCode | None = None
    usage: Usage | None = None

    @model_validator(mode="after")
    def consistent_status(self) -> Self:
        if self.status == ToolStatus.SUCCESS and self.error_code is not None:
            raise ValueError("A successful tool result cannot have an error_code")
        if self.status == ToolStatus.ERROR and self.error_code is None:
            raise ValueError("A failed tool result must have an error_code")
        return self


class Artifact(Contract):
    id: Identifier
    tenant_id: Identifier
    task_id: Identifier
    path_ref: Reference
    mime_type: MimeType
    checksum: SHA256


def validate_contract[T: Contract](contract_type: type[T], payload: object) -> T:
    """Map untrusted payload validation to a safe INVALID_INPUT application error.

    Direct model construction keeps Pydantic's ValidationError for internal tests
    and debugging. Boundary callers use this function instead of serializing raw
    validation details, which may contain sensitive inputs.
    """
    try:
        return contract_type.model_validate(payload)
    except ValidationError:
        raise InvalidInputError() from None
