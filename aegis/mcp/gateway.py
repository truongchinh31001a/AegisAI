"""Allowlisted, pinned, fail-closed read-only gateway without a transport dependency."""

import asyncio
from collections.abc import Mapping
from hashlib import sha256
from time import monotonic

from pydantic import ValidationError

from aegis.core.contracts import Principal, ToolCall, ToolStatus, Usage, validate_contract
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
from aegis.core.mcp import (
    MCPAuditEvent,
    MCPAuditSink,
    MCPAuthorization,
    MCPCatalog,
    MCPClient,
    MCPDataContext,
    MCPDataRef,
    MCPDataRefLimits,
    MCPDataStore,
    MCPInvocation,
    MCPLimits,
    MCPOperation,
    MCPPolicy,
    MCPReply,
    MCPResolvedData,
    MCPToolBinding,
    MCPToolResult,
    MCPToolView,
)
from aegis.mcp.policy import principal_hash
from aegis.mcp.schema import (
    RESERVED_ARGUMENTS,
    check_binding,
    checked_schema,
    descriptor_hash,
    tool_pin,
)

_ERRORS: dict[ErrorCode, type[AegisError]] = {
    ErrorCode.INVALID_INPUT: InvalidInputError,
    ErrorCode.FORBIDDEN: ForbiddenError,
    ErrorCode.TIMEOUT: OperationTimeoutError,
    ErrorCode.PROVIDER_UNAVAILABLE: ProviderUnavailableError,
    ErrorCode.BUDGET_EXCEEDED: BudgetExceededError,
    ErrorCode.VERIFICATION_FAILED: VerificationFailedError,
    ErrorCode.INTERNAL_ERROR: InternalError,
}


class ReadOnlyMCPGateway:
    """Pins and policy come from the composition root, never from tool discovery.

    One monotonic deadline covers discovery and invocation. There is no automatic
    replay, retry, writable business operation or remote reference fetching.
    """

    def __init__(
        self,
        *,
        clients: Mapping[str, MCPClient],
        bindings: tuple[MCPToolBinding, ...],
        policy: MCPPolicy,
        audit: MCPAuditSink,
        limits: MCPLimits | None = None,
        data_store: MCPDataStore | None = None,
    ) -> None:
        self._limits = MCPLimits.model_validate(MCPLimits() if limits is None else limits)
        self._clients = dict(clients)
        self._bindings: dict[str, MCPToolBinding] = {}
        self._policy = policy
        self._audit = audit
        self._data_store = data_store
        self._data_limits = (
            validate_contract(MCPDataRefLimits, data_store.limits)
            if data_store is not None
            else None
        )
        versions: dict[str, str] = {}
        native_tools: set[tuple[str, str]] = set()
        try:
            for original in bindings:
                binding = MCPToolBinding.model_validate_json(
                    canonical_json(original.model_dump(mode="json"))
                )
                check_binding(binding, self._limits.max_schema_chars)
                native = (binding.server_id, binding.descriptor.name)
                if (
                    binding.alias in self._bindings
                    or binding.server_id not in self._clients
                    or native in native_tools
                    or versions.get(binding.server_id, binding.server_version)
                    != binding.server_version
                ):
                    raise InvalidInputError()
                self._bindings[binding.alias] = binding
                versions[binding.server_id] = binding.server_version
                native_tools.add(native)
        except (ValueError, TypeError, RecursionError):
            raise InvalidInputError() from None

    def _record(
        self,
        principal: Principal,
        binding: MCPToolBinding | None,
        operation: MCPOperation,
        phase: str,
        *,
        call: ToolCall | None = None,
        error: AegisError | None = None,
        dispatched: int = 0,
        reference: MCPDataRef | None = None,
    ) -> None:
        try:
            self._audit.append(
                MCPAuditEvent.model_validate(
                    {
                        "principal_hash": principal_hash(principal),
                        "tenant_id": principal.tenant_id,
                        "policy_version": principal.policy_version,
                        "tool_alias": binding.alias if binding else None,
                        "call_hash": sha256(call.call_id.encode("utf-8")).hexdigest()
                        if call
                        else None,
                        "operation": operation,
                        "ref_hash": sha256(reference.ref_id.encode("ascii")).hexdigest()
                        if reference is not None
                        else None,
                        "phase": phase,
                        "error_code": error.code if error else None,
                        "tool_calls": dispatched,
                    }
                )
            )
        except Exception:
            raise InternalError(usage=Usage(tool_calls=dispatched)) from None

    async def _discover(self, binding: MCPToolBinding, deadline: float) -> None:
        remaining = self._remaining(deadline)
        try:
            raw = await self._clients[binding.server_id].list_tools(timeout_seconds=remaining)
        except (AegisError, TimeoutError):
            raise
        except Exception:
            raise ProviderUnavailableError() from None
        try:
            catalog = MCPCatalog.model_validate(raw)
            names = [tool.name for tool in catalog.tools]
            if (
                catalog.server_id != binding.server_id
                or catalog.server_version != binding.server_version
                or len(set(names)) != len(names)
            ):
                raise VerificationFailedError()
            descriptor = next((t for t in catalog.tools if t.name == binding.descriptor.name), None)
            if (
                descriptor is None
                or descriptor_hash(descriptor) != tool_pin(binding).descriptor_hash
            ):
                raise VerificationFailedError()
        except (ValueError, TypeError, RecursionError):
            raise VerificationFailedError() from None

    @staticmethod
    def _remaining(deadline: float) -> float:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise OperationTimeoutError()
        return remaining

    async def list_tools(self, principal: Principal) -> tuple[MCPToolView, ...]:
        principal = Principal.model_validate(principal)
        if "mcp:discover" not in principal.scopes:
            forbidden = ForbiddenError(usage=Usage(tool_calls=0))
            self._record(principal, None, "discover", "denied", error=forbidden)
            raise forbidden
        deadline = monotonic() + self._limits.timeout_seconds
        views: list[MCPToolView] = []
        stamps: list[tuple[MCPToolBinding, MCPAuthorization]] = []
        for binding in self._bindings.values():
            try:
                authorization = self._policy.authorize(
                    binding, principal, operation="discover", snapshot_id=None
                )
            except ForbiddenError as denied:
                self._record(principal, binding, "discover", "denied", error=denied)
                continue
            except Exception as cause:
                policy_error = self._safe_error(cause, 0)
                self._record(principal, binding, "discover", "failed", error=policy_error)
                raise policy_error from None
            try:
                self._record(principal, binding, "discover", "authorized")
                async with asyncio.timeout(self._remaining(deadline)):
                    self._policy.check(authorization, binding, principal)
                    await self._discover(binding, deadline)
                self._policy.check(authorization, binding, principal)
                self._remaining(deadline)
                views.append(
                    MCPToolView(
                        alias=binding.alias,
                        category=binding.category,
                        pin=tool_pin(binding),
                        descriptor=binding.descriptor.model_copy(deep=True),
                    )
                )
                stamps.append((binding, authorization))
                self._record(principal, binding, "discover", "completed")
                self._remaining(deadline)
            except asyncio.CancelledError:
                self._cancel(principal, binding, "discover")
                raise
            except Exception as cause:
                error = self._safe_error(cause, 0)
                self._record(principal, binding, "discover", "failed", error=error)
                raise error from None
        # Earlier tools may have lost access while a later catalog was awaited.
        for binding, authorization in stamps:
            try:
                self._policy.check(authorization, binding, principal)
            except Exception as cause:
                policy_error = self._safe_error(cause, 0)
                self._record(
                    principal,
                    binding,
                    "discover",
                    "denied" if isinstance(policy_error, ForbiddenError) else "failed",
                    error=policy_error,
                )
                raise policy_error from None
        return tuple(views)

    async def invoke(self, call: ToolCall, principal: Principal) -> MCPToolResult:
        deadline = monotonic() + self._limits.timeout_seconds
        principal = Principal.model_validate(principal)
        binding: MCPToolBinding | None = None
        dispatched = 0
        pending_ref: MCPDataRef | None = None
        try:
            # Detach nested caller-owned arguments before the first await.
            call = ToolCall.model_validate_json(canonical_json(call.model_dump(mode="json")))
            binding = self._bindings.get(call.tool_name)
            if binding is None:
                raise ForbiddenError()
            # Authorize before validation/discovery to avoid revealing inaccessible schemas.
            snapshot = call.arguments.get("snapshot_id")
            if not isinstance(snapshot, str):
                raise InvalidInputError()
            authorization = self._policy.authorize(
                binding, principal, operation="invoke", snapshot_id=snapshot
            )
            if RESERVED_ARGUMENTS.intersection(call.arguments):
                raise InvalidInputError()
            if len(canonical_json(call.arguments)) > self._limits.max_input_chars:
                raise BudgetExceededError()
            validator = checked_schema(
                binding.descriptor.input_schema, self._limits.max_schema_chars
            )
            if not validator.is_valid(call.arguments):
                raise InvalidInputError()
            self._record(principal, binding, "invoke", "authorized", call=call)
            async with asyncio.timeout(self._remaining(deadline)):
                self._policy.check(authorization, binding, principal)
                await self._discover(binding, deadline)
                self._policy.check(authorization, binding, principal)
                request = MCPInvocation(
                    pin=tool_pin(binding),
                    call=call,
                    principal=principal,
                    snapshot_id=snapshot,
                    timeout_seconds=self._remaining(deadline),
                )
                # Client gets detached data; it cannot mutate our expected identity/pins.
                dispatched = 1
                try:
                    raw = await self._clients[binding.server_id].invoke(
                        request.model_copy(deep=True)
                    )
                except (AegisError, TimeoutError):
                    raise
                except Exception:
                    raise ProviderUnavailableError() from None
            self._remaining(deadline)
            self._policy.check(authorization, binding, principal)
            result = self._validate_reply(raw, request, binding)
            async with asyncio.timeout(self._remaining(deadline)):
                result = await self._deliver(result, call, principal)
            pending_ref = result.reference
            self._policy.check(authorization, binding, principal)
            self._record(
                principal,
                binding,
                "invoke",
                "completed",
                call=call,
                dispatched=1,
                reference=pending_ref,
            )
            self._policy.check(authorization, binding, principal)
            self._remaining(deadline)
            return result
        except asyncio.CancelledError:
            await self._discard(pending_ref)
            self._cancel(principal, binding, "invoke", call, dispatched)
            raise
        except Exception as cause:
            await self._discard(pending_ref)
            error = self._safe_error(cause, dispatched)
            self._record(
                principal,
                binding,
                "invoke",
                "denied" if isinstance(error, ForbiddenError) else "failed",
                call=call,
                error=error,
                dispatched=dispatched,
            )
            raise error from None

    def _validate_reply(
        self, raw: MCPReply, request: MCPInvocation, binding: MCPToolBinding
    ) -> MCPToolResult:
        try:
            reply = MCPReply.model_validate_json(
                canonical_json(MCPReply.model_validate(raw).model_dump(mode="json"))
            )
            if (
                reply.pin != request.pin
                or reply.call_id != request.call.call_id
                or reply.tenant_id != request.principal.tenant_id
                or reply.snapshot_id != request.snapshot_id
            ):
                raise VerificationFailedError()
            encoded = canonical_json(reply.data)
            if self._data_limits is not None:
                if len(encoded.encode("utf-8")) > self._data_limits.max_result_bytes:
                    raise BudgetExceededError()
            elif len(encoded) > self._limits.max_output_chars:
                raise BudgetExceededError()
            if reply.error_code is not None:
                if reply.data:
                    raise VerificationFailedError()
                raise _ERRORS[reply.error_code]()
            validator = checked_schema(
                binding.descriptor.output_schema, self._limits.max_schema_chars
            )
            if not validator.is_valid(reply.data):
                raise VerificationFailedError()
            return MCPToolResult(
                status=ToolStatus.SUCCESS,
                pin=reply.pin,
                call_id=reply.call_id,
                tenant_id=reply.tenant_id,
                snapshot_id=reply.snapshot_id,
                data=reply.data,
                usage=Usage(tool_calls=1),
            )
        except (ValueError, TypeError, RecursionError):
            raise VerificationFailedError() from None

    async def _deliver(
        self,
        result: MCPToolResult,
        call: ToolCall,
        principal: Principal,
    ) -> MCPToolResult:
        if self._data_store is None or self._data_limits is None:
            return result
        text = canonical_json(result.data)
        payload = text.encode("utf-8")
        if (
            len(payload) <= self._data_limits.inline_max_bytes
            and len(text) <= self._limits.max_output_chars
        ):
            return result
        context = MCPDataContext(
            tenant_id=result.tenant_id,
            snapshot_id=result.snapshot_id,
            tool_alias=call.tool_name,
            pin=result.pin,
            call_id=result.call_id,
            request_hash=sha256(
                canonical_json(call.model_dump(mode="json")).encode("utf-8")
            ).hexdigest(),
            policy_version=principal.policy_version,
        )
        reference = await self._data_store.put(context, payload)
        try:
            reference = MCPDataRef.model_validate(reference)
            if (
                MCPDataContext.model_validate(
                    reference.model_dump(include=set(MCPDataContext.model_fields))
                )
                != context
                or reference.checksum != sha256(payload).hexdigest()
                or reference.size_bytes != len(payload)
            ):
                raise VerificationFailedError()
            return MCPToolResult(
                status=ToolStatus.SUCCESS,
                pin=result.pin,
                call_id=result.call_id,
                tenant_id=result.tenant_id,
                snapshot_id=result.snapshot_id,
                data={},
                data_ref=reference.ref_id,
                reference=reference,
                usage=result.usage,
            )
        except Exception:
            await self._discard(reference)
            raise VerificationFailedError() from None

    async def _discard(self, reference: MCPDataRef | None) -> None:
        if reference is not None and self._data_store is not None:
            try:
                async with asyncio.timeout(0.25):
                    await self._data_store.discard(reference)
            except Exception:
                # Cleanup cannot mask denial/cancellation; storage is bounded.
                pass

    async def resolve_data(
        self,
        reference: MCPDataRef,
        principal: Principal,
        *,
        timeout_seconds: float = 30.0,
    ) -> MCPResolvedData:
        principal = validate_contract(Principal, principal)
        reference = validate_contract(MCPDataRef, reference).model_copy(deep=True)
        seconds = validate_contract(MCPLimits, {"timeout_seconds": timeout_seconds}).timeout_seconds
        deadline = monotonic() + seconds
        binding = self._bindings.get(reference.tool_alias)
        try:
            if (
                self._data_store is None
                or self._data_limits is None
                or binding is None
                or reference.tenant_id != principal.tenant_id
                or reference.policy_version != principal.policy_version
                or reference.pin != tool_pin(binding)
            ):
                raise ForbiddenError()
            authorization = self._policy.authorize(
                binding,
                principal,
                operation="resolve",
                snapshot_id=reference.snapshot_id,
            )
            if reference.size_bytes > self._data_limits.max_result_bytes:
                raise BudgetExceededError()
            self._record(principal, binding, "resolve", "authorized", reference=reference)
            async with asyncio.timeout(self._remaining(deadline)):
                self._policy.check(authorization, binding, principal)
                payload = await self._data_store.read(reference)
                self._policy.check(authorization, binding, principal)
                if (
                    not isinstance(payload, bytes)
                    or len(payload) != reference.size_bytes
                    or len(payload) > self._data_limits.max_result_bytes
                    or sha256(payload).hexdigest() != reference.checksum
                ):
                    raise VerificationFailedError()
                try:
                    data = parse_json(payload.decode("utf-8"))
                    if (
                        not isinstance(data, dict)
                        or canonical_json(data).encode("utf-8") != payload
                    ):
                        raise VerificationFailedError()
                    validator = checked_schema(
                        binding.descriptor.output_schema,
                        self._limits.max_schema_chars,
                    )
                    if not validator.is_valid(data):
                        raise VerificationFailedError()
                    resolved = MCPResolvedData.model_validate(
                        {"reference": reference, "data": data}
                    )
                except (ValueError, TypeError, RecursionError):
                    raise VerificationFailedError() from None
            self._record(principal, binding, "resolve", "completed", reference=reference)
            self._policy.check(authorization, binding, principal)
            self._remaining(deadline)
            return resolved
        except asyncio.CancelledError:
            self._cancel(principal, binding, "resolve", reference=reference)
            raise
        except Exception as cause:
            error = self._safe_error(cause, 0)
            self._record(
                principal,
                binding,
                "resolve",
                "denied" if isinstance(error, ForbiddenError) else "failed",
                error=error,
                reference=reference,
            )
            raise error from None

    @staticmethod
    def _safe_error(cause: Exception, dispatched: int) -> AegisError:
        if isinstance(cause, (TimeoutError, OperationTimeoutError)):
            error_type: type[AegisError] = OperationTimeoutError
        elif isinstance(cause, ValidationError):
            error_type = InvalidInputError if not dispatched else VerificationFailedError
        elif isinstance(cause, AegisError):
            error_type = _ERRORS[cause.code]
        elif isinstance(cause, (ValueError, TypeError, RecursionError)) and not dispatched:
            error_type = InvalidInputError
        else:
            error_type = ProviderUnavailableError
        return error_type(usage=Usage(tool_calls=dispatched))

    def _cancel(
        self,
        principal: Principal,
        binding: MCPToolBinding | None,
        operation: MCPOperation,
        call: ToolCall | None = None,
        dispatched: int = 0,
        reference: MCPDataRef | None = None,
    ) -> None:
        try:
            self._record(
                principal,
                binding,
                operation,
                "cancelled",
                call=call,
                dispatched=dispatched,
                reference=reference,
            )
        except AegisError:
            # An unavailable audit sink must not swallow task cancellation.
            pass
