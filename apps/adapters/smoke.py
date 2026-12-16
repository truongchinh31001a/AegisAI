"""Pure synthetic tool, explicit allowlist policy and deterministic smoke verifier."""

from decimal import Decimal
from typing import Annotated

from pydantic import Field, JsonValue

from aegis.core.contracts import (
    Contract,
    Principal,
    Role,
    TaskRequest,
    ToolCall,
    ToolResult,
    ToolStatus,
    Usage,
    validate_contract,
)
from aegis.core.errors import ForbiddenError, VerificationFailedError
from aegis.core.harness import ToolObservation


class AddArguments(Contract):
    left: Annotated[int, Field(strict=True, ge=-1000, le=1000)]
    right: Annotated[int, Field(strict=True, ge=-1000, le=1000)]


class _Candidate(Contract):
    sum: Annotated[int, Field(strict=True)]
    evidence_refs: list[str] = Field(min_length=1)


class SmokePolicy:
    """No authentication implementation: caller supplies a trusted synthetic principal."""

    def authorize_task(self, task: TaskRequest, principal: Principal) -> None:
        if (
            task.task_type != "smoke_add"
            or task.user_id != principal.user_id
            or task.tenant_id != principal.tenant_id
            or Role.ANALYST not in principal.roles
            or "smoke:run" not in principal.scopes
        ):
            raise ForbiddenError()

    def authorize_tool(self, task: TaskRequest, principal: Principal, call: ToolCall) -> None:
        self.authorize_task(task, principal)
        if call.tool_name != "add_numbers" or "smoke:add" not in principal.scopes:
            raise ForbiddenError()


class FakeAddTool:
    def __init__(self) -> None:
        self._calls: list[ToolCall] = []

    @property
    def calls(self) -> tuple[ToolCall, ...]:
        return tuple(call.model_copy(deep=True) for call in self._calls)

    def validate(self, call: ToolCall) -> None:
        call = validate_contract(ToolCall, call)
        if call.tool_name != "add_numbers":
            raise ForbiddenError()
        validate_contract(AddArguments, call.arguments)

    async def invoke(self, call: ToolCall, principal: Principal) -> ToolObservation:
        self.validate(call)
        args = validate_contract(AddArguments, call.arguments)
        self._calls.append(call.model_copy(deep=True))
        return ToolObservation(
            result=ToolResult(
                status=ToolStatus.SUCCESS,
                evidence_refs=("synthetic-addition",),
                usage=Usage(
                    llm_calls=0,
                    tool_calls=1,
                    input_tokens=0,
                    output_tokens=0,
                    total_tokens=0,
                    cost_usd=Decimal(0),
                ),
            ),
            data={"sum": args.left + args.right},
        )


class SmokeVerifier:
    async def verify(
        self,
        candidate: dict[str, JsonValue],
        observations: tuple[ToolObservation, ...],
        task: TaskRequest,
        principal: Principal,
    ) -> None:
        try:
            checked = _Candidate.model_validate(candidate)
        except ValueError:
            raise VerificationFailedError() from None
        if (
            not observations
            or observations[-1].result.status != ToolStatus.SUCCESS
            or observations[-1].data.get("sum") != checked.sum
            or checked.evidence_refs != list(observations[-1].result.evidence_refs)
        ):
            raise VerificationFailedError()
