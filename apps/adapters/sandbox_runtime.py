"""Restricted launcher RPC v2 over mandatory HTTPX MockTransport, never a daemon."""

import asyncio
from types import TracebackType
from typing import Annotated, Literal, Self
from uuid import uuid4

import httpx
from pydantic import Field, ValidationError

from aegis.core.contracts import Contract, validate_contract
from aegis.core.errors import (
    BudgetExceededError,
    ForbiddenError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.json import canonical_json, parse_json
from aegis.core.sandbox_launcher import SandboxLaunchPlan
from aegis.core.sandbox_runner import RunnerFrame
from aegis.core.sandbox_runtime import (
    RuntimeAck,
    RuntimeCollection,
    RuntimeHandle,
    RuntimeInput,
    RuntimeInspection,
    RuntimeLease,
    RuntimeOwnership,
    RuntimePoll,
    RuntimeReadiness,
)
from aegis.sandbox.runner_wire import armor_frame, encode_frame
from apps.adapters._sandbox_wire import PROTOCOL as PROTOCOL
from apps.adapters._sandbox_wire import RuntimeOperation, RuntimeRPCRequest, json_metadata
from apps.adapters.sandbox_docker import DockerSandboxDesign, MockSandboxImage, render_docker_create


class MockRuntimeClientConfig(Contract):
    operation_timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=5)] = 1.0
    max_request_bytes: Annotated[int, Field(strict=True, ge=1, le=8_388_608)] = 6_291_456
    max_response_bytes: Annotated[int, Field(strict=True, ge=1, le=8_388_608)] = 4_194_304


class MockLauncherRuntimeClient:
    """No endpoint argument, live transport default, socket or environment fallback.

    This is a restricted launcher protocol, not Docker's HTTP wire protocol or an
    operational launcher server. Calls are single-attempt with safe typed failures.
    """

    def __init__(
        self,
        *,
        design: DockerSandboxDesign,
        image: MockSandboxImage,
        transport: httpx.MockTransport,
        config: MockRuntimeClientConfig | None = None,
    ) -> None:
        if type(transport) is not httpx.MockTransport:
            raise InvalidInputError()
        self._design = validate_contract(DockerSandboxDesign, design)
        self._image = validate_contract(MockSandboxImage, image)
        if self._design.image_ref is None:
            raise ProviderUnavailableError()
        self._config = validate_contract(
            MockRuntimeClientConfig, config or MockRuntimeClientConfig()
        )
        self._client = httpx.AsyncClient(
            base_url="http://sandbox.invalid",
            transport=transport,
            trust_env=False,
            follow_redirects=False,
            timeout=None,
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _call[T: Contract](
        self, operation: RuntimeOperation, payload: dict[str, object], kind: type[T]
    ) -> T:
        rpc = validate_contract(
            RuntimeRPCRequest,
            {
                "protocol": PROTOCOL,
                "request_id": uuid4().hex,
                "operation": operation,
                "payload": payload,
            },
        )
        request = canonical_json(rpc.model_dump(mode="json")).encode("utf-8")
        if len(request) > self._config.max_request_bytes:
            raise BudgetExceededError()
        try:
            async with asyncio.timeout(self._config.operation_timeout_seconds):
                async with self._client.stream(
                    "POST",
                    "/v1/runtime/" + operation,
                    content=request,
                    headers={
                        "Content-Type": "application/json",
                        "Accept": "application/json",
                        "Accept-Encoding": "identity",
                    },
                ) as response:
                    if response.status_code == 403:
                        raise ForbiddenError()
                    if response.status_code in {408, 504}:
                        raise OperationTimeoutError()
                    if response.status_code >= 500:
                        raise ProviderUnavailableError()
                    if response.status_code != 200 or not json_metadata(
                        response.headers.get("content-type", ""),
                        response.headers.get("content-encoding", ""),
                    ):
                        raise VerificationFailedError()
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(body) + len(chunk) > self._config.max_response_bytes:
                            raise VerificationFailedError()
                        body.extend(chunk)
                    decoded = parse_json(body.decode("utf-8"))
                    if (
                        not isinstance(decoded, dict)
                        or set(decoded) != {"protocol", "request_id", "operation", "result"}
                        or decoded["protocol"] != PROTOCOL
                        or decoded["request_id"] != rpc.request_id
                        or decoded["operation"] != operation
                    ):
                        raise VerificationFailedError()
                    return kind.model_validate(decoded["result"])
        except TimeoutError:
            raise OperationTimeoutError() from None
        except httpx.HTTPError:
            raise ProviderUnavailableError() from None
        except (ValueError, UnicodeError, ValidationError, RecursionError):
            raise VerificationFailedError() from None

    def _check_plan(self, plan: SandboxLaunchPlan) -> SandboxLaunchPlan:
        plan = validate_contract(SandboxLaunchPlan, plan)
        render_docker_create(
            plan, self._design, self._image
        )  # regenerate, never accept caller JSON
        return plan

    async def preflight(self, plan: SandboxLaunchPlan) -> RuntimeReadiness:
        plan = self._check_plan(plan)
        ready = await self._call(
            "preflight", {"plan": plan.model_dump(mode="json")}, RuntimeReadiness
        )
        assert self._design.image_ref is not None
        if (
            ready.profile_checksum != plan.profile_checksum
            or ready.image_digest != self._design.image_ref.rsplit(":", 1)[1]
        ):
            raise VerificationFailedError()
        return ready

    async def create(self, lease: RuntimeLease, plan: SandboxLaunchPlan) -> RuntimeHandle:
        lease = validate_contract(RuntimeLease, lease)
        plan = self._check_plan(plan)
        if lease.plan_checksum != plan.checksum:
            raise VerificationFailedError()
        handle = await self._call(
            "create",
            {"lease": lease.model_dump(mode="json"), "plan": plan.model_dump(mode="json")},
            RuntimeHandle,
        )
        if handle.lease != lease:
            raise VerificationFailedError()
        return handle

    async def _for_handle[T: Contract](
        self, op: RuntimeOperation, handle: RuntimeHandle, kind: type[T], **extra: object
    ) -> T:
        handle = validate_contract(RuntimeHandle, handle)
        result = await self._call(op, {"handle": handle.model_dump(mode="json"), **extra}, kind)
        if getattr(result, "handle", None) != handle:
            raise VerificationFailedError()
        if (
            isinstance(result, RuntimeInspection)
            and result.runtime_instance_id != handle.lease.runtime_instance_id
        ):
            raise VerificationFailedError()
        return result

    async def inspect(self, handle: RuntimeHandle) -> RuntimeInspection:
        return await self._for_handle("inspect", handle, RuntimeInspection)

    async def stage(self, handle: RuntimeHandle, payload: RuntimeInput) -> RuntimeAck:
        payload = validate_contract(RuntimeInput, payload)
        handle = validate_contract(RuntimeHandle, handle)
        frame = RunnerFrame(
            kind="INPUT", sequence=0, plan_checksum=handle.lease.plan_checksum, input=payload
        )
        return await self._for_handle(
            "stage", handle, RuntimeAck, runner_frame=armor_frame(encode_frame(frame))
        )

    async def start(self, handle: RuntimeHandle) -> RuntimeAck:
        return await self._for_handle("start", handle, RuntimeAck)

    async def poll(self, handle: RuntimeHandle) -> RuntimePoll:
        return await self._for_handle("poll", handle, RuntimePoll)

    async def collect(self, handle: RuntimeHandle) -> RuntimeCollection:
        return await self._for_handle("collect", handle, RuntimeCollection)

    async def signal(self, handle: RuntimeHandle, signal: Literal["TERM", "KILL"]) -> RuntimeAck:
        if not isinstance(signal, str) or signal not in {"TERM", "KILL"}:
            raise InvalidInputError()
        return await self._for_handle("signal", handle, RuntimeAck, signal=signal)

    async def remove(self, handle: RuntimeHandle) -> RuntimeAck:
        return await self._for_handle("remove", handle, RuntimeAck)

    async def reconcile(self, lease: RuntimeLease) -> RuntimeOwnership:
        lease = validate_contract(RuntimeLease, lease)
        owner = await self._call(
            "reconcile", {"lease": lease.model_dump(mode="json")}, RuntimeOwnership
        )
        if owner.lease != lease:
            raise VerificationFailedError()
        return owner
