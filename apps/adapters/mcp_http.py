"""Opt-in MCP 2026-07-28 Streamable HTTP translation behind the MCPClient port.

The application owns exact endpoint/binding/tenant approvals and credentials.
Tests inject MockTransport; importing or constructing this adapter performs no I/O.
"""

import asyncio
from collections.abc import AsyncIterator, Callable
from time import monotonic
from types import TracebackType
from typing import Annotated, Literal, Self
from uuid import uuid4

import httpx
from pydantic import Field, SecretStr, ValidationError, field_validator

from aegis.core.contracts import Contract, Identifier, Usage, validate_contract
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
from aegis.core.json import canonical_json
from aegis.core.mcp import (
    MCPCatalog,
    MCPInvocation,
    MCPLimits,
    MCPName,
    MCPReply,
    MCPToolBinding,
    MCPToolDescriptor,
)
from aegis.mcp.schema import RESERVED_ARGUMENTS, check_binding, checked_schema, tool_pin
from apps.adapters._mcp_wire import json_response, rpc_result, sse_response

PROTOCOL_VERSION = "2026-07-28"
SERVER_INFO = "io.modelcontextprotocol/serverInfo"
TOOL_VERSION = "ai.aegis/toolVersion"
SCOPE = "ai.aegis/scope"
ERROR_CODE = "ai.aegis/errorCode"

_ERRORS: dict[ErrorCode, type[AegisError]] = {
    ErrorCode.INVALID_INPUT: InvalidInputError,
    ErrorCode.FORBIDDEN: ForbiddenError,
    ErrorCode.TIMEOUT: OperationTimeoutError,
    ErrorCode.PROVIDER_UNAVAILABLE: ProviderUnavailableError,
    ErrorCode.BUDGET_EXCEEDED: BudgetExceededError,
    ErrorCode.VERIFICATION_FAILED: VerificationFailedError,
    ErrorCode.INTERNAL_ERROR: InternalError,
}


class MCPHTTPConfig(Contract):
    endpoint: Annotated[str, Field(strict=True, min_length=1, max_length=2048)]
    tenant_id: Identifier
    server_id: MCPName
    server_version: MCPName
    bearer_token: SecretStr | None = Field(default=None, repr=False)
    max_request_bytes: Annotated[int, Field(strict=True, gt=0, le=1_048_576)] = 65_536
    max_response_bytes: Annotated[int, Field(strict=True, gt=0, le=4_194_304)] = 262_144
    max_tool_result_chars: Annotated[int, Field(strict=True, gt=0, le=4_194_304)] = 65_536
    max_catalog_bytes: Annotated[int, Field(strict=True, gt=0, le=8_388_608)] = 1_048_576
    max_pages: Annotated[int, Field(strict=True, gt=0, le=16)] = 4
    max_notifications: Annotated[int, Field(strict=True, ge=0, le=128)] = 16

    @field_validator("endpoint")
    @classmethod
    def approved_http_endpoint(cls, value: str) -> str:
        try:
            url = httpx.URL(value)
        except httpx.InvalidURL:
            raise ValueError("Invalid MCP endpoint") from None
        if (
            value != value.strip()
            or any(ord(c) <= 32 or ord(c) == 127 for c in value)
            or url.scheme not in {"https", "http"}
            or not url.host
            or url.username
            or url.password
            or url.query
            or url.fragment
            or (url.port is not None and not 1 <= url.port <= 65535)
            or (url.scheme == "http" and url.host not in {"localhost", "127.0.0.1", "::1"})
        ):
            raise ValueError("MCP endpoint requires HTTPS or explicit loopback HTTP")
        return str(url)

    @field_validator("bearer_token")
    @classmethod
    def safe_token(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None:
            token = value.get_secret_value()
            if not token or len(token) > 8192 or any(ord(c) < 33 or ord(c) > 126 for c in token):
                raise ValueError("Invalid bearer token")
        return value


class StreamableHTTPMCPClient:
    """Single tenant and exact approved endpoint, with no retry or version fallback.

    Server info and version/scope extensions are integrity assertions, not an
    authentication authority. Production identity/token provisioning is external.
    Use as an async context manager or call aclose; it owns its HTTPX client.
    """

    def __init__(
        self,
        config: MCPHTTPConfig,
        *,
        bindings: tuple[MCPToolBinding, ...],
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._config = validate_contract(MCPHTTPConfig, config)
        self._limits = MCPLimits()
        self._bindings: dict[str, MCPToolBinding] = {}
        aliases: set[str] = set()
        if not 1 <= len(bindings) <= 64:
            raise InvalidInputError()
        for original in bindings:
            binding = validate_contract(MCPToolBinding, original).model_copy(deep=True)
            check_binding(binding, self._limits.max_schema_chars)
            if (
                binding.server_id != self._config.server_id
                or binding.server_version != self._config.server_version
                or binding.descriptor.name in self._bindings
                or binding.alias in aliases
                or self._has_header_annotations(binding.descriptor.input_schema)
            ):
                raise InvalidInputError()
            aliases.add(binding.alias)
            self._bindings[binding.descriptor.name] = binding
        self._client = httpx.AsyncClient(
            transport=transport,
            trust_env=False,
            follow_redirects=False,
        )

    @staticmethod
    def _has_header_annotations(value: object) -> bool:
        # This first profile rejects x-mcp-header instead of silently ignoring it.
        if isinstance(value, dict):
            return "x-mcp-header" in value or any(
                StreamableHTTPMCPClient._has_header_annotations(v) for v in value.values()
            )
        if isinstance(value, list):
            return any(StreamableHTTPMCPClient._has_header_annotations(v) for v in value)
        return False

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    @staticmethod
    def _deadline(seconds: float) -> float:
        validated = validate_contract(MCPLimits, {"timeout_seconds": seconds})
        return monotonic() + validated.timeout_seconds

    @staticmethod
    def _remaining(deadline: float) -> float:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise OperationTimeoutError()
        return min(180.0, remaining)

    async def list_tools(self, *, timeout_seconds: float) -> MCPCatalog:
        deadline = self._deadline(timeout_seconds)
        cursor: str | None = None
        cursors: set[str] = set()
        names: set[str] = set()
        approved: list[MCPToolDescriptor] = []
        total_bytes = 0
        try:
            async with asyncio.timeout(self._remaining(deadline)):
                for _ in range(self._config.max_pages):
                    params: dict[str, object] = {"cursor": cursor} if cursor is not None else {}
                    result, size = await self._rpc(
                        "tools/list",
                        params,
                        deadline,
                        response_limit=min(
                            self._config.max_response_bytes,
                            self._config.max_catalog_bytes - total_bytes,
                        ),
                    )
                    total_bytes += size
                    if total_bytes > self._config.max_catalog_bytes:
                        raise BudgetExceededError()
                    self._check_server(result)
                    tools = result.get("tools")
                    if not isinstance(tools, list):
                        raise VerificationFailedError()
                    if len(names) + len(tools) > 64:
                        raise BudgetExceededError()
                    for raw in tools:
                        if not isinstance(raw, dict):
                            raise VerificationFailedError()
                        name = raw.get("name")
                        if (
                            not isinstance(name, str)
                            or not name
                            or len(name) > 128
                            or name in names
                        ):
                            raise VerificationFailedError()
                        names.add(name)
                        if name in self._bindings:
                            approved.append(self._descriptor(raw, self._bindings[name]))
                    next_cursor = result.get("nextCursor")
                    if next_cursor is None:
                        self._remaining(deadline)
                        return MCPCatalog(
                            server_id=self._config.server_id,
                            server_version=self._config.server_version,
                            tools=tuple(approved),
                        )
                    if (
                        not isinstance(next_cursor, str)
                        or not 1 <= len(next_cursor) <= 1024
                        or next_cursor in cursors
                    ):
                        raise VerificationFailedError()
                    cursors.add(next_cursor)
                    cursor = next_cursor
                raise BudgetExceededError()
        except (httpx.TimeoutException, TimeoutError):
            raise OperationTimeoutError(usage=Usage(tool_calls=0)) from None
        except AegisError as error:
            raise type(error)(usage=Usage(tool_calls=0)) from None
        except httpx.RequestError:
            raise ProviderUnavailableError(usage=Usage(tool_calls=0)) from None
        except (ValidationError, ValueError, TypeError, RecursionError):
            raise VerificationFailedError(usage=Usage(tool_calls=0)) from None

    def _descriptor(self, raw: dict[str, object], binding: MCPToolBinding) -> MCPToolDescriptor:
        meta, annotations = raw.get("_meta"), raw.get("annotations")
        if (
            not isinstance(meta, dict)
            or not isinstance(annotations, dict)
            or raw.get("execution") is not None
        ):
            raise VerificationFailedError()
        descriptor = MCPToolDescriptor.model_validate(
            {
                "name": raw.get("name"),
                "version": meta.get(TOOL_VERSION),
                "description": raw.get("description"),
                "read_only": annotations.get("readOnlyHint"),
                "input_schema": raw.get("inputSchema"),
                "output_schema": raw.get("outputSchema"),
            }
        )
        # Never let changed discovered schemas drive validation or header extraction.
        if descriptor != binding.descriptor:
            raise VerificationFailedError()
        return descriptor

    async def invoke(self, request: MCPInvocation) -> MCPReply:
        request = validate_contract(MCPInvocation, request).model_copy(deep=True)
        deadline = self._deadline(request.timeout_seconds)
        dispatched = 0
        try:
            binding = self._bindings.get(request.pin.tool_name)
            if (
                binding is None
                or request.pin != tool_pin(binding)
                or request.call.tool_name != binding.alias
                or request.principal.tenant_id != self._config.tenant_id
                or request.call.arguments.get("snapshot_id") != request.snapshot_id
            ):
                raise ForbiddenError()
            if RESERVED_ARGUMENTS.intersection(request.call.arguments):
                raise InvalidInputError()
            if len(canonical_json(request.call.arguments)) > self._limits.max_input_chars:
                raise BudgetExceededError()
            if not checked_schema(
                binding.descriptor.input_schema, self._limits.max_schema_chars
            ).is_valid(request.call.arguments):
                raise InvalidInputError()
            params: dict[str, object] = {
                "name": binding.descriptor.name,
                "arguments": request.call.arguments,
                "_meta": {
                    SCOPE: {"call_id": request.call.call_id, "snapshot_id": request.snapshot_id}
                },
            }

            def mark_dispatch() -> None:
                nonlocal dispatched
                dispatched = 1

            async with asyncio.timeout(self._remaining(deadline)):
                result, _ = await self._rpc(
                    "tools/call",
                    params,
                    deadline,
                    on_dispatch=mark_dispatch,
                )
            self._check_server(result)
            meta = result.get("_meta")
            assert isinstance(meta, dict)  # checked by _check_server
            if meta.get(SCOPE) != {
                "tenant_id": self._config.tenant_id,
                "snapshot_id": request.snapshot_id,
                "call_id": request.call.call_id,
            }:
                raise VerificationFailedError()
            content = result.get("content")
            if not isinstance(content, list) or any(
                not isinstance(block, dict)
                or block.get("type") != "text"
                or not isinstance(block.get("text"), str)
                for block in content
            ):
                raise VerificationFailedError()
            is_error = result.get("isError", False)
            if type(is_error) is not bool:
                raise VerificationFailedError()
            if is_error:
                if result.get("structuredContent") not in (None, {}):
                    raise VerificationFailedError()
                code = ErrorCode(meta.get(ERROR_CODE, ErrorCode.PROVIDER_UNAVAILABLE.value))
                raise _ERRORS[code]()
            if ERROR_CODE in meta:
                raise VerificationFailedError()
            data = result.get("structuredContent")
            if not isinstance(data, dict) or not checked_schema(
                binding.descriptor.output_schema, self._limits.max_schema_chars
            ).is_valid(data):
                raise VerificationFailedError()
            if len(canonical_json(data)) > self._config.max_tool_result_chars:
                raise BudgetExceededError()
            reply = MCPReply.model_validate(
                {
                    "pin": request.pin,
                    "call_id": request.call.call_id,
                    "tenant_id": self._config.tenant_id,
                    "snapshot_id": request.snapshot_id,
                    "data": data,
                }
            )
            self._remaining(deadline)
            return reply
        except (httpx.TimeoutException, TimeoutError):
            raise OperationTimeoutError(usage=Usage(tool_calls=dispatched)) from None
        except AegisError as error:
            raise type(error)(usage=Usage(tool_calls=dispatched)) from None
        except httpx.RequestError:
            raise ProviderUnavailableError(usage=Usage(tool_calls=dispatched)) from None
        except (ValidationError, ValueError, TypeError, RecursionError):
            raise VerificationFailedError(usage=Usage(tool_calls=dispatched)) from None

    def _check_server(self, result: dict[str, object]) -> None:
        meta = result.get("_meta")
        info = meta.get(SERVER_INFO) if isinstance(meta, dict) else None
        if (
            not isinstance(info, dict)
            or info.get("name") != self._config.server_id
            or info.get("version") != self._config.server_version
        ):
            raise VerificationFailedError()

    async def _rpc(
        self,
        method: Literal["tools/list", "tools/call"],
        params: dict[str, object],
        deadline: float,
        *,
        on_dispatch: Callable[[], None] | None = None,
        response_limit: int | None = None,
    ) -> tuple[dict[str, object], int]:
        limit = self._config.max_response_bytes if response_limit is None else response_limit
        if limit <= 0:
            raise BudgetExceededError()
        request_id = uuid4().hex
        meta = params.setdefault("_meta", {})
        assert isinstance(meta, dict)
        meta.update(
            {
                "io.modelcontextprotocol/protocolVersion": PROTOCOL_VERSION,
                "io.modelcontextprotocol/clientInfo": {"name": "aegis-ai", "version": "0.1.0"},
                "io.modelcontextprotocol/clientCapabilities": {},
            }
        )
        body = canonical_json(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                "params": params,
            }
        ).encode("utf-8")
        if len(body) > self._config.max_request_bytes:
            raise BudgetExceededError()
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "Accept-Encoding": "identity",
            "MCP-Protocol-Version": PROTOCOL_VERSION,
            "Mcp-Method": method,
        }
        if method == "tools/call":
            headers["Mcp-Name"] = str(params["name"])
        if self._config.bearer_token is not None:
            headers["Authorization"] = "Bearer " + self._config.bearer_token.get_secret_value()
        # Raw Request avoids inherited cookie/query/auth/header state. No env proxies.
        request = httpx.Request(
            "POST",
            self._config.endpoint,
            headers=headers,
            content=body,
            extensions={"timeout": httpx.Timeout(self._remaining(deadline)).as_dict()},
        )
        if self._client.is_closed:
            raise ProviderUnavailableError()
        if on_dispatch is not None:
            on_dispatch()
        response = await self._client.send(request, stream=True, follow_redirects=False)
        try:
            self._check_status(response.status_code)
            encoding = response.headers.get("content-encoding", "identity").lower()
            if encoding != "identity":
                raise VerificationFailedError()
            length = response.headers.get("content-length")
            if length is not None:
                if not length.isascii() or not length.isdecimal():
                    raise VerificationFailedError()
                if int(length) > limit:
                    raise BudgetExceededError()
            media = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            count = 0

            # Count raw bytes, including SSE comments and notifications, before parsing.
            async def bounded_chunks() -> AsyncIterator[bytes]:
                nonlocal count
                # MockTransport may return an already-buffered response. Real HTTP
                # responses are streamed raw; non-identity compression is rejected.
                chunks = (
                    response.aiter_bytes() if response.is_stream_consumed else response.aiter_raw()
                )
                async for chunk in chunks:
                    count += len(chunk)
                    yield chunk

            if media == "application/json":
                payload = await json_response(bounded_chunks(), limit)
                if length is not None and count != int(length):
                    raise VerificationFailedError()
            elif media == "text/event-stream":
                payload = await sse_response(
                    bounded_chunks(),
                    limit=limit,
                    max_notifications=self._config.max_notifications,
                )
            else:
                raise VerificationFailedError()
            return rpc_result(payload, request_id), count
        finally:
            await response.aclose()

    @staticmethod
    def _check_status(status: int) -> None:
        if status in {401, 403} or 300 <= status < 400:
            raise ForbiddenError()
        if status in {408, 504}:
            raise OperationTimeoutError()
        if status == 413:
            raise BudgetExceededError()
        if status in {400, 404, 405, 422}:
            raise InvalidInputError()
        if status == 429 or status >= 500:
            raise ProviderUnavailableError()
        if status != 200:
            raise VerificationFailedError()
