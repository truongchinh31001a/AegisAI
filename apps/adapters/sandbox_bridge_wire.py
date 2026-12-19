"""Mock-only authenticated bridge wire; redacted receipts, no effect endpoint/listener."""

import asyncio
from types import TracebackType
from typing import Annotated, Literal, Self
from uuid import uuid4

import httpx
from pydantic import Field, JsonValue, SecretStr

from aegis.core.contracts import Contract, validate_contract
from aegis.core.errors import (
    AegisError,
    BudgetExceededError,
    ErrorCode,
    ForbiddenError,
    InternalError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.json import canonical_json, parse_json
from aegis.core.sandbox_bridge import BridgeLookup, BridgeReceipt, bridge_receipt
from aegis.core.sandbox_launcher import SandboxLaunchPlan
from aegis.core.sandbox_runtime import RuntimeID, RuntimeLease
from aegis.sandbox.bridge import AuthenticatedBridgeDesign
from apps.adapters._sandbox_wire import json_metadata

BRIDGE_PROTOCOL = "aegis-bridge-review-v1"
type BridgeOperation = Literal["prepare_create", "prepare_start", "confirm", "reconcile", "status"]


class BridgeWireRequest(Contract):
    protocol: Literal["aegis-bridge-review-v1"]
    request_id: RuntimeID
    operation: BridgeOperation
    payload: dict[str, JsonValue] = Field(repr=False)


class _LeasePayload(Contract):
    lease: RuntimeLease = Field(repr=False)


class _CreatePayload(_LeasePayload):
    plan: SandboxLaunchPlan


class _RevisionPayload(_LeasePayload):
    revision: Annotated[int, Field(strict=True, ge=1)]


class BridgeWireLimits(Contract):
    max_request_bytes: Annotated[int, Field(strict=True, ge=1, le=2_097_152)] = 1_048_576
    max_response_bytes: Annotated[int, Field(strict=True, ge=1, le=65_536)] = 32_768
    operation_timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=5)] = 1.0


_ERRORS: dict[ErrorCode, tuple[int, type[AegisError]]] = {
    ErrorCode.INVALID_INPUT: (400, InvalidInputError),
    ErrorCode.FORBIDDEN: (403, ForbiddenError),
    ErrorCode.VERIFICATION_FAILED: (409, VerificationFailedError),
    ErrorCode.BUDGET_EXCEEDED: (429, BudgetExceededError),
    ErrorCode.PROVIDER_UNAVAILABLE: (503, ProviderUnavailableError),
    ErrorCode.TIMEOUT: (504, OperationTimeoutError),
    ErrorCode.INTERNAL_ERROR: (500, InternalError),
}


def _credential(value: object) -> SecretStr:
    if not isinstance(value, SecretStr):
        raise ForbiddenError()
    token = value.get_secret_value()
    if not 32 <= len(token) <= 256 or any(ord(c) <= 32 or ord(c) >= 127 for c in token):
        raise ForbiddenError()
    return value


class MockBridgeWireServer:
    """In-process MockTransport handler only. All authority remains in bridge ports."""

    def __init__(
        self, bridge: AuthenticatedBridgeDesign, *, limits: BridgeWireLimits | None = None
    ) -> None:
        self._bridge = bridge
        self._limits = validate_contract(
            BridgeWireLimits, BridgeWireLimits() if limits is None else limits
        )

    async def handle_request(self, request: httpx.Request) -> httpx.Response:
        if (
            request.method != "POST"
            or request.url.query
            or request.url.fragment
            or len(request.content) > self._limits.max_request_bytes
            or not json_metadata(
                request.headers.get("content-type", ""), request.headers.get("content-encoding", "")
            )
        ):
            return httpx.Response(400)
        try:
            wire = validate_contract(BridgeWireRequest, parse_json(request.content.decode("utf-8")))
            if request.url.path != "/v1/bridge/" + wire.operation:
                raise InvalidInputError()
        except (ValueError, RecursionError, AegisError):
            return httpx.Response(400)
        envelope: dict[str, object] = {
            "protocol": BRIDGE_PROTOCOL,
            "request_id": wire.request_id,
            "operation": wire.operation,
        }
        try:
            headers = request.headers.get_list("authorization")
            if len(headers) != 1 or not headers[0].startswith("Bearer "):
                raise ForbiddenError()
            credential = _credential(SecretStr(headers[0][7:]))
            if wire.operation == "prepare_create":
                payload = validate_contract(_CreatePayload, wire.payload)
                result = bridge_receipt(
                    self._bridge.prepare_create(credential, payload.plan, payload.lease).record
                )
            elif wire.operation == "prepare_start":
                revision = validate_contract(_RevisionPayload, wire.payload)
                result = bridge_receipt(
                    self._bridge.prepare_start(
                        credential, revision.lease, revision=revision.revision
                    ).record
                )
            elif wire.operation == "confirm":
                revision = validate_contract(_RevisionPayload, wire.payload)
                result = bridge_receipt(
                    self._bridge.confirm(credential, revision.lease, revision=revision.revision)
                )
            elif wire.operation == "reconcile":
                leased = validate_contract(_LeasePayload, wire.payload)
                result = bridge_receipt(self._bridge.reconcile(credential, leased.lease))
            else:
                lookup = validate_contract(BridgeLookup, wire.payload)
                result = self._bridge.recovery_status(credential, lookup.lease_id)
            envelope["result"] = result.model_dump(mode="json")
            status = 200
        except AegisError as exc:
            status = _ERRORS[exc.code][0]
            # A retryable internal exception never grants wire replay authority.
            envelope["error"] = _ERRORS[exc.code][1]().to_dict()
        except Exception:
            status = 500
            envelope["error"] = InternalError().to_dict()
        raw = canonical_json(envelope).encode("utf-8")
        if len(raw) > self._limits.max_response_bytes:
            # Outcome may already be committed. No partial/redacted success or retry.
            return httpx.Response(500)
        return httpx.Response(status, content=raw, headers={"Content-Type": "application/json"})


class MockBridgeWireClient:
    def __init__(
        self, transport: httpx.MockTransport, *, limits: BridgeWireLimits | None = None
    ) -> None:
        if type(transport) is not httpx.MockTransport:
            raise InvalidInputError()
        self._limits = validate_contract(
            BridgeWireLimits, BridgeWireLimits() if limits is None else limits
        )
        self._client = httpx.AsyncClient(
            base_url="http://bridge.invalid",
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
        await self._client.aclose()

    async def request(
        self, operation: BridgeOperation, payload: dict[str, object], credential: SecretStr
    ) -> BridgeReceipt:
        credential = _credential(credential)
        wire = validate_contract(
            BridgeWireRequest,
            {
                "protocol": BRIDGE_PROTOCOL,
                "request_id": uuid4().hex,
                "operation": operation,
                "payload": payload,
            },
        )
        raw = canonical_json(wire.model_dump(mode="json")).encode("utf-8")
        if len(raw) > self._limits.max_request_bytes:
            raise BudgetExceededError()
        try:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + self._limits.operation_timeout_seconds
            async with asyncio.timeout_at(deadline):
                async with self._client.stream(
                    "POST",
                    "/v1/bridge/" + operation,
                    content=raw,
                    headers={
                        "Authorization": "Bearer " + credential.get_secret_value(),
                        "Content-Type": "application/json",
                        "Accept": "application/json",
                        "Accept-Encoding": "identity",
                    },
                ) as response:
                    if not json_metadata(
                        response.headers.get("content-type", ""),
                        response.headers.get("content-encoding", ""),
                    ):
                        raise VerificationFailedError()
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(body) + len(chunk) > self._limits.max_response_bytes:
                            raise VerificationFailedError()
                        body.extend(chunk)
                    value = parse_json(body.decode("utf-8"))
                    terminal = "result" if response.status_code == 200 else "error"
                    if (
                        not isinstance(value, dict)
                        or set(value) != {"protocol", "request_id", "operation", terminal}
                        or value["protocol"] != BRIDGE_PROTOCOL
                        or value["request_id"] != wire.request_id
                        or value["operation"] != operation
                    ):
                        raise VerificationFailedError()
                    if loop.time() >= deadline:
                        raise TimeoutError()
                    if terminal == "error":
                        error = value["error"]
                        if not isinstance(error, dict):
                            raise VerificationFailedError()
                        spec = _ERRORS.get(ErrorCode(error.get("code", "")))
                        if (
                            spec is None
                            or spec[0] != response.status_code
                            or type(error.get("retryable")) is not bool
                            or error != spec[1]().to_dict()
                        ):
                            raise VerificationFailedError()
                        raise spec[1]()
                    result = BridgeReceipt.model_validate(value["result"])
                    allowed = {
                        "prepare_create": {"CREATE_PENDING"},
                        "prepare_start": {"START_PENDING"},
                        "confirm": {"CREATED", "RUNNING", "QUARANTINED"},
                        "reconcile": {"CLEANED", "QUARANTINED"},
                    }
                    if operation != "status" and result.state not in allowed[operation]:
                        raise VerificationFailedError()
                    if operation == "status":
                        if result.lease_id != validate_contract(BridgeLookup, payload).lease_id:
                            raise VerificationFailedError()
                    else:
                        leased = validate_contract(_LeasePayload, {"lease": payload.get("lease")})
                        if (
                            result.lease_id != leased.lease.lease_id
                            or result.runtime_instance_id != leased.lease.runtime_instance_id
                            or result.plan_checksum != leased.lease.plan_checksum
                        ):
                            raise VerificationFailedError()
                    return result
        except TimeoutError:
            raise OperationTimeoutError() from None
        except httpx.HTTPError:
            raise ProviderUnavailableError() from None
        except (ValueError, RecursionError, TypeError):
            raise VerificationFailedError() from None
        except AegisError:
            raise
        except Exception:
            raise ProviderUnavailableError() from None
