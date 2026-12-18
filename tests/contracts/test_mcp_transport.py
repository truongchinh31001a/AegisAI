"""MCP-01/02/03/04: mock Streamable HTTP, never a live server or BNPL resource."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from copy import deepcopy
from typing import Any

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from aegis.core.contracts import Role
from aegis.core.errors import (
    AegisError,
    BudgetExceededError,
    ErrorCode,
    ForbiddenError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.json import canonical_json, parse_json
from aegis.core.mcp import MCPClient, MCPGrant, MCPInvocation
from aegis.mcp.gateway import ReadOnlyMCPGateway
from aegis.mcp.schema import tool_pin
from apps.adapters.mcp_http import (
    ERROR_CODE,
    PROTOCOL_VERSION,
    SCOPE,
    SERVER_INFO,
    TOOL_VERSION,
    MCPHTTPConfig,
    StreamableHTTPMCPClient,
)
from apps.mcp_smoke import MCPDemo, build_demo, demo_call, demo_principal


def config(**changes: object) -> MCPHTTPConfig:
    return MCPHTTPConfig.model_validate(
        {
            "endpoint": "https://mcp.example.invalid/mcp",
            "tenant_id": "demo-tenant",
            "server_id": "fake-metadata",
            "server_version": "v1",
            "bearer_token": "synthetic-test-token",
        }
        | changes
    )


def invocation(demo: MCPDemo) -> MCPInvocation:
    return MCPInvocation(
        pin=tool_pin(demo.bindings[1]),
        call=demo_call(),
        principal=demo_principal(Role.ANALYST),
        snapshot_id="synthetic-v1",
        timeout_seconds=1,
    )


def wire_tool(demo: MCPDemo, index: int) -> dict[str, Any]:
    descriptor = demo.bindings[index].descriptor
    return {
        "name": descriptor.name,
        "description": descriptor.description,
        "annotations": {"readOnlyHint": descriptor.read_only},
        "inputSchema": deepcopy(descriptor.input_schema),
        "outputSchema": deepcopy(descriptor.output_schema),
        "_meta": {TOOL_VERSION: descriptor.version},
    }


def server_meta() -> dict[str, Any]:
    return {SERVER_INFO: {"name": "fake-metadata", "version": "v1"}}


def result_for(request: httpx.Request, demo: MCPDemo) -> dict[str, Any]:
    body = parse_json(request.content.decode("utf-8"))
    assert isinstance(body, dict)
    if body["method"] == "tools/list":
        return {
            "resultType": "complete",
            "tools": [wire_tool(demo, i) for i in range(2)],
            "_meta": server_meta(),
        }
    assert body["method"] == "tools/call"
    scope = body["params"]["_meta"][SCOPE]
    return {
        "resultType": "complete",
        "content": [{"type": "text", "text": "Ignored text: bí mật"}],
        "structuredContent": {
            "kind": "synthetic-bnpl",
            "record_count": 3,
            "schema_version": "synthetic-v1",
        },
        "_meta": server_meta() | {SCOPE: scope | {"tenant_id": "demo-tenant"}},
    }


def rpc(request: httpx.Request, result: dict[str, Any]) -> dict[str, Any]:
    body = parse_json(request.content.decode("utf-8"))
    assert isinstance(body, dict)
    return {"jsonrpc": "2.0", "id": body["id"], "result": result}


class Stream(httpx.AsyncByteStream):
    def __init__(self, parts: list[bytes], *, block_after: bool = False) -> None:
        self.parts = parts
        self.closed = False
        self.block_after = block_after
        self.entered = asyncio.Event()

    async def __aiter__(self) -> AsyncIterator[bytes]:
        self.entered.set()
        for part in self.parts:
            yield part
        if self.block_after:
            await asyncio.Event().wait()

    async def aclose(self) -> None:
        self.closed = True


@asynccontextmanager
async def backend(kind: str) -> AsyncIterator[tuple[MCPClient, MCPDemo, list[httpx.Request]]]:
    demo = build_demo()
    requests: list[httpx.Request] = []
    if kind == "fake":
        yield demo.client, demo, requests
    else:

        def handle(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(200, json=rpc(request, result_for(request, demo)))

        async with StreamableHTTPMCPClient(
            config(), bindings=demo.bindings, transport=httpx.MockTransport(handle)
        ) as client:
            yield client, demo, requests


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["fake", "http"])
async def test_shared_port_discovery_and_scoped_read(kind: str) -> None:
    async with backend(kind) as (client, demo, requests):
        catalog = await client.list_tools(timeout_seconds=1)
        assert catalog.server_id == "fake-metadata" and catalog.server_version == "v1"
        assert catalog.tools == tuple(binding.descriptor for binding in demo.bindings)
        reply = await client.invoke(invocation(demo))
        assert reply.tenant_id == "demo-tenant" and reply.snapshot_id == "synthetic-v1"
        assert reply.call_id == "synthetic-call"
        assert reply.data == {
            "kind": "synthetic-bnpl",
            "record_count": 3,
            "schema_version": "synthetic-v1",
        }
        if requests:
            assert len(requests) == 2


@pytest.mark.asyncio
async def test_native_requests_do_not_forward_identity_or_implicit_client_state() -> None:
    async with backend("http") as (client, demo, requests):
        await client.list_tools(timeout_seconds=1)
        await client.invoke(invocation(demo))
    bodies = [parse_json(r.content.decode("utf-8")) for r in requests]
    assert len({body["id"] for body in bodies}) == 2
    for request, body in zip(requests, bodies, strict=True):
        assert request.method == "POST" and str(request.url) == config().endpoint
        assert request.headers["Authorization"] == "Bearer synthetic-test-token"
        assert request.headers["MCP-Protocol-Version"] == PROTOCOL_VERSION
        assert request.headers["Mcp-Method"] == body["method"]
        assert request.headers["Accept"] == "application/json, text/event-stream"
        assert request.headers["Accept-Encoding"] == "identity"
        assert "cookie" not in request.headers and "mcp-session-id" not in request.headers
        assert body["params"]["_meta"]["io.modelcontextprotocol/clientCapabilities"] == {}
        assert (
            body["params"]["_meta"]["io.modelcontextprotocol/protocolVersion"] == PROTOCOL_VERSION
        )
        assert "synthetic-analyst" not in request.content.decode("utf-8")
        assert all(word not in body["params"] for word in ("principal", "roles", "scopes"))
    assert requests[1].headers["Mcp-Name"] == demo.bindings[1].descriptor.name
    assert bodies[1]["params"]["arguments"] == {"snapshot_id": "synthetic-v1"}
    assert "tenant_id" not in bodies[1]["params"]["_meta"][SCOPE]


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r"])
async def test_sse_utf8_chunk_boundaries_notifications_and_prompt_final_close(ending: str) -> None:
    demo = build_demo()
    streams: list[Stream] = []

    def handle(request: httpx.Request) -> httpx.Response:
        notice = {
            "jsonrpc": "2.0",
            "method": "notifications/message",
            "params": {"level": "info", "data": "bí mật - ignored"},
        }
        data = ending.join(
            [
                "\ufeff: keepalive",
                "",
                "data: " + canonical_json(notice),
                "",
                "event: message",
                "data: " + canonical_json(rpc(request, result_for(request, demo))),
                "",
                "",
            ]
        ).encode("utf-8")
        stream = Stream([data[i : i + 1] for i in range(len(data))], block_after=True)
        streams.append(stream)
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=stream)

    async with StreamableHTTPMCPClient(
        config(), bindings=demo.bindings, transport=httpx.MockTransport(handle)
    ) as client:
        reply = await client.invoke(invocation(demo))
        assert reply.data["record_count"] == 3
    assert streams and all(stream.closed for stream in streams)


@pytest.mark.asyncio
async def test_paginated_catalog_with_unknown_tools_and_inert_urls() -> None:
    demo = build_demo()
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        body = parse_json(request.content.decode("utf-8"))
        assert body["method"] == "tools/list"
        assert body["params"].get("cursor") == (None if len(requests) == 1 else "page-2")
        result = {"resultType": "complete", "_meta": server_meta()}
        if len(requests) == 1:
            result |= {
                "tools": [
                    wire_tool(demo, 0),
                    {
                        "name": "unapproved_write",
                        "icons": [{"src": "https://do-not-fetch.invalid"}],
                        "inputSchema": {"$ref": "https://do-not-fetch.invalid/schema"},
                    },
                ],
                "nextCursor": "page-2",
            }
        else:
            result |= {"tools": [wire_tool(demo, 1)]}
        return httpx.Response(200, json=rpc(request, result))

    async with StreamableHTTPMCPClient(
        config(), bindings=demo.bindings, transport=httpx.MockTransport(handle)
    ) as client:
        catalog = await client.list_tools(timeout_seconds=1)
    assert [t.name for t in catalog.tools] == [b.descriptor.name for b in demo.bindings]
    assert len(requests) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["repeat_cursor", "duplicate_tool", "page_cap", "tool_cap"])
async def test_discovery_is_bounded_and_rejects_duplicates(case: str) -> None:
    demo = build_demo()
    calls = 0

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        tools = [wire_tool(demo, 0)] if case == "duplicate_tool" else []
        if case == "tool_cap":
            tools = [{"name": f"unknown-{i}"} for i in range(65)]
        result = {
            "resultType": "complete",
            "_meta": server_meta(),
            "tools": tools,
            "nextCursor": "same" if case == "repeat_cursor" else str(calls),
        }
        return httpx.Response(200, json=rpc(request, result))

    async with StreamableHTTPMCPClient(
        config(max_pages=2), bindings=demo.bindings, transport=httpx.MockTransport(handle)
    ) as client:
        with pytest.raises(
            VerificationFailedError
            if case in {"repeat_cursor", "duplicate_tool"}
            else BudgetExceededError
        ):
            await client.list_tools(timeout_seconds=1)
    assert calls <= 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"description": "Changed instructions"},
        {"annotations": {"readOnlyHint": False}},
        {"inputSchema": {"type": "object"}},
        {"outputSchema": {"type": "object"}},
        {"_meta": {TOOL_VERSION: "v2"}},
        {"_meta": {}},
        {"annotations": {"readOnlyHint": "true"}},
        {"execution": {"taskSupport": "required"}},
    ],
)
async def test_native_descriptor_drift_fails_before_tools_call(changes: dict[str, object]) -> None:
    demo = build_demo()
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json=rpc(
                request,
                {
                    "resultType": "complete",
                    "_meta": server_meta(),
                    "tools": [wire_tool(demo, 1) | changes],
                },
            ),
        )

    async with StreamableHTTPMCPClient(
        config(), bindings=demo.bindings, transport=httpx.MockTransport(handle)
    ) as client:
        gateway = ReadOnlyMCPGateway(
            clients={"fake-metadata": client},
            bindings=demo.bindings,
            policy=demo.policy,
            audit=demo.audit,
        )
        with pytest.raises(VerificationFailedError):
            await gateway.invoke(demo_call(), demo_principal(Role.ANALYST))
    assert len(requests) == 1
    assert parse_json(requests[0].content.decode())["method"] == "tools/list"


@pytest.mark.asyncio
@pytest.mark.parametrize("role", [Role.VIEWER, Role.ANALYST])
async def test_gateway_denial_performs_no_http(role: Role) -> None:
    async with backend("http") as (client, demo, requests):
        gateway = ReadOnlyMCPGateway(
            clients={"fake-metadata": client},
            bindings=demo.bindings,
            policy=demo.policy,
            audit=demo.audit,
        )
        identity = demo_principal(role)
        if role == Role.ANALYST:
            identity = identity.model_copy(update={"tenant_id": "unknown"})
        with pytest.raises(ForbiddenError):
            await gateway.invoke(demo_call(), identity)
        assert not requests


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"tenant_id": "other"},
        {"snapshot_id": "other"},
        {"call_id": "other"},
        {},
    ],
)
async def test_server_must_explicitly_confirm_exact_scope(changes: dict[str, object]) -> None:
    demo = build_demo()

    def handle(request: httpx.Request) -> httpx.Response:
        result = result_for(request, demo)
        if changes:
            result["_meta"][SCOPE].update(changes)
        else:
            del result["_meta"][SCOPE]
        return httpx.Response(200, json=rpc(request, result))

    async with StreamableHTTPMCPClient(
        config(), bindings=demo.bindings, transport=httpx.MockTransport(handle)
    ) as client:
        with pytest.raises(VerificationFailedError):
            await client.invoke(invocation(demo))


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["missing", "name", "version"])
async def test_server_metadata_is_required_on_discovery_and_results(change: str) -> None:
    demo = build_demo()

    def handle(request: httpx.Request) -> httpx.Response:
        result = result_for(request, demo)
        if change == "missing":
            del result["_meta"][SERVER_INFO]
        else:
            result["_meta"][SERVER_INFO][change] = "unexpected"
        return httpx.Response(200, json=rpc(request, result))

    async with StreamableHTTPMCPClient(
        config(), bindings=demo.bindings, transport=httpx.MockTransport(handle)
    ) as client:
        with pytest.raises(VerificationFailedError):
            await client.list_tools(timeout_seconds=1)
        with pytest.raises(VerificationFailedError):
            await client.invoke(invocation(demo))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,expected",
    [
        (301, ForbiddenError),
        (307, ForbiddenError),
        (401, ForbiddenError),
        (403, ForbiddenError),
        (400, InvalidInputError),
        (404, InvalidInputError),
        (405, InvalidInputError),
        (413, BudgetExceededError),
        (422, InvalidInputError),
        (408, OperationTimeoutError),
        (504, OperationTimeoutError),
        (429, ProviderUnavailableError),
        (500, ProviderUnavailableError),
        (202, VerificationFailedError),
        (204, VerificationFailedError),
    ],
)
async def test_http_errors_are_typed_redacted_and_not_retried(
    status: int,
    expected: type[AegisError],
) -> None:
    demo = build_demo()
    calls = 0
    streams: list[Stream] = []

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        stream = Stream([b"token=private; internal SQL failure"])
        streams.append(stream)
        return httpx.Response(
            status,
            headers={"Location": "https://evil.invalid", "Set-Cookie": "sid=private"},
            stream=stream,
        )

    async with StreamableHTTPMCPClient(
        config(), bindings=demo.bindings, transport=httpx.MockTransport(handle)
    ) as client:
        with pytest.raises(expected) as caught:
            await client.invoke(invocation(demo))
        assert "private" not in str(caught.value.to_dict())
        assert caught.value.usage is not None and caught.value.usage.tool_calls == 1
        assert not caught.value.retryable
    assert calls == 1 and all(s.closed for s in streams)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code,expected",
    [
        (-32600, InvalidInputError),
        (-32601, InvalidInputError),
        (-32602, InvalidInputError),
        (-32020, VerificationFailedError),
        (-32021, VerificationFailedError),
        (-32000, ProviderUnavailableError),
        (-32603, ProviderUnavailableError),
    ],
)
async def test_json_rpc_error_mapping(code: int, expected: type[AegisError]) -> None:
    demo = build_demo()

    def handle(request: httpx.Request) -> httpx.Response:
        body = parse_json(request.content.decode())
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": body["id"],
                "error": {"code": code, "message": "private"},
            },
        )

    async with StreamableHTTPMCPClient(
        config(), bindings=demo.bindings, transport=httpx.MockTransport(handle)
    ) as client:
        with pytest.raises(expected):
            await client.invoke(invocation(demo))


@pytest.mark.asyncio
@pytest.mark.parametrize("code", list(ErrorCode))
async def test_typed_tool_errors_are_normalized_without_partial_data(code: ErrorCode) -> None:
    demo = build_demo()

    def handle(request: httpx.Request) -> httpx.Response:
        result = result_for(request, demo)
        result.pop("structuredContent")
        result["isError"] = True
        result["_meta"][ERROR_CODE] = code.value
        return httpx.Response(200, json=rpc(request, result))

    async with StreamableHTTPMCPClient(
        config(), bindings=demo.bindings, transport=httpx.MockTransport(handle)
    ) as client:
        with pytest.raises(AegisError) as caught:
            await client.invoke(invocation(demo))
        assert caught.value.code == code and not caught.value.retryable


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        "wrong_id",
        "missing_id",
        "version",
        "batch",
        "both",
        "empty",
        "input_required",
        "invalid_output",
        "text_only",
        "resource",
        "error_with_data",
        "wrong_error_flag",
    ],
)
async def test_malformed_or_unsupported_results_are_never_published(change: str) -> None:
    demo = build_demo()

    def handle(request: httpx.Request) -> httpx.Response:
        result = result_for(request, demo)
        payload: Any = rpc(request, result)
        if change == "wrong_id":
            payload["id"] = "wrong"
        elif change == "missing_id":
            del payload["id"]
        elif change == "version":
            payload["jsonrpc"] = "1.0"
        elif change == "batch":
            payload = [payload]
        elif change == "both":
            payload["error"] = {"code": -32603, "message": "failure"}
        elif change == "empty":
            payload = {}
        elif change == "input_required":
            result["resultType"] = "input_required"
            result["inputRequests"] = {"external": {"method": "elicitation/create"}}
        elif change == "invalid_output":
            result["structuredContent"]["record_count"] = "three"
        elif change == "text_only":
            del result["structuredContent"]
        elif change == "resource":
            result["content"] = [{"type": "resource_link", "uri": "file:///do-not-read"}]
        elif change == "error_with_data":
            result["isError"] = True
        else:
            result["isError"] = "false"
        return httpx.Response(200, json=payload)

    async with StreamableHTTPMCPClient(
        config(), bindings=demo.bindings, transport=httpx.MockTransport(handle)
    ) as client:
        with pytest.raises(VerificationFailedError):
            await client.invoke(invocation(demo))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "data",
    [
        b'{"jsonrpc":"2.0","id":"a","id":"b"}',
        b'{"result":NaN}',
        b'{"result":1e999}',
        b"\xff",
        b"not-json",
    ],
)
async def test_strict_json_utf8_and_finite_numbers(data: bytes) -> None:
    demo = build_demo()
    async with StreamableHTTPMCPClient(
        config(),
        bindings=demo.bindings,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200, headers={"Content-Type": "application/json"}, content=data
            )
        ),
    ) as client:
        with pytest.raises(VerificationFailedError):
            await client.invoke(invocation(demo))


@pytest.mark.asyncio
@pytest.mark.parametrize("feature", ["bytes", "declared_bytes", "request_bytes", "catalog_bytes"])
async def test_wire_byte_caps(feature: str) -> None:
    demo = build_demo()
    calls = 0
    streams: list[Stream] = []

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if feature == "declared_bytes":
            stream = Stream([], block_after=True)
            streams.append(stream)
            return httpx.Response(
                200,
                headers={"Content-Type": "application/json", "Content-Length": "999999"},
                stream=stream,
            )
        return httpx.Response(200, json=rpc(request, result_for(request, demo)))

    changes: dict[str, object] = {
        {
            "bytes": "max_response_bytes",
            "declared_bytes": "max_response_bytes",
            "request_bytes": "max_request_bytes",
            "catalog_bytes": "max_catalog_bytes",
        }[feature]: 1
    }
    async with StreamableHTTPMCPClient(
        config(**changes), bindings=demo.bindings, transport=httpx.MockTransport(handle)
    ) as client:
        with pytest.raises(BudgetExceededError) as caught:
            if feature == "catalog_bytes":
                await client.list_tools(timeout_seconds=1)
            else:
                await client.invoke(invocation(demo))
        assert caught.value.usage is not None
        assert caught.value.usage.tool_calls == int(
            feature not in {"request_bytes", "catalog_bytes"}
        )
    assert calls == int(feature != "request_bytes")
    assert all(s.closed for s in streams)


@pytest.mark.asyncio
@pytest.mark.parametrize("feature", ["notification_cap", "server_request", "endpoint_event", "eof"])
async def test_sse_unsupported_messages_do_not_execute_or_reconnect(feature: str) -> None:
    demo = build_demo()
    calls = 0
    stream = Stream([])

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if feature == "endpoint_event":
            stream.parts = [b"event: endpoint\ndata: https://do-not-fetch.invalid/mcp\n\n"]
        elif feature != "eof":
            msg = {"jsonrpc": "2.0", "method": "notifications/message", "params": {}}
            if feature == "server_request":
                msg |= {"id": "server-id", "method": "sampling/createMessage"}
            stream.parts = [("data: " + canonical_json(msg) + "\n\n").encode()]
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=stream)

    async with StreamableHTTPMCPClient(
        config(max_notifications=0), bindings=demo.bindings, transport=httpx.MockTransport(handle)
    ) as client:
        expected = {"notification_cap": BudgetExceededError, "eof": ProviderUnavailableError}.get(
            feature, VerificationFailedError
        )
        with pytest.raises(expected):
            await client.invoke(invocation(demo))
    assert calls == 1 and stream.closed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exception,expected",
    [
        (httpx.ReadTimeout, OperationTimeoutError),
        (httpx.ConnectError, ProviderUnavailableError),
        (httpx.RemoteProtocolError, ProviderUnavailableError),
    ],
)
async def test_transport_failures_are_safe_and_single_attempt(
    exception: type[httpx.RequestError],
    expected: type[AegisError],
) -> None:
    demo = build_demo()
    calls = 0

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise exception("private endpoint token", request=request)

    async with StreamableHTTPMCPClient(
        config(), bindings=demo.bindings, transport=httpx.MockTransport(handle)
    ) as client:
        with pytest.raises(expected) as caught:
            await client.invoke(invocation(demo))
        assert "private" not in str(caught.value.to_dict())
    assert calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_deadline_and_cancellation_close_pending_stream(cancel: bool) -> None:
    demo = build_demo()
    stream = Stream([b": waiting\n\n"], block_after=True)
    async with StreamableHTTPMCPClient(
        config(),
        bindings=demo.bindings,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200, headers={"Content-Type": "text/event-stream"}, stream=stream
            )
        ),
    ) as client:
        request = invocation(demo).model_copy(update={"timeout_seconds": 1 if cancel else 0.02})
        task = asyncio.create_task(client.invoke(request))
        await asyncio.wait_for(stream.entered.wait(), timeout=1)
        if cancel:
            task.cancel()
        with pytest.raises(asyncio.CancelledError if cancel else OperationTimeoutError):
            await task
    assert stream.closed


@pytest.mark.asyncio
async def test_revocation_during_mock_read_suppresses_gateway_release() -> None:
    demo = build_demo()
    admin = demo_principal(Role.ADMIN).model_copy(update={"scopes": ("mcp:manage_grants",)})
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if parse_json(request.content.decode())["method"] == "tools/call":
            demo.policy.set_grant(
                MCPGrant(tenant_id="demo-tenant", tool_alias="bnpl.manifest"), admin
            )
        return httpx.Response(200, json=rpc(request, result_for(request, demo)))

    async with StreamableHTTPMCPClient(
        config(), bindings=demo.bindings, transport=httpx.MockTransport(handle)
    ) as client:
        gateway = ReadOnlyMCPGateway(
            clients={"fake-metadata": client},
            bindings=demo.bindings,
            policy=demo.policy,
            audit=demo.audit,
        )
        with pytest.raises(ForbiddenError):
            await gateway.invoke(demo_call(), demo_principal(Role.ANALYST))
        assert demo.audit.events[-1].phase == "denied"
    assert len(requests) == 2


@pytest.mark.asyncio
async def test_scoped_client_refuses_other_tenant_before_http() -> None:
    async with backend("http") as (client, demo, requests):
        request = invocation(demo)
        request = request.model_copy(
            update={"principal": request.principal.model_copy(update={"tenant_id": "other-tenant"})}
        )
        with pytest.raises(ForbiddenError) as caught:
            await client.invoke(request)
        assert not requests and caught.value.usage is not None
        assert caught.value.usage.tool_calls == 0


@pytest.mark.parametrize(
    "endpoint",
    [
        "file:///tmp/mcp",
        "ftp://example.invalid/mcp",
        "http://example.invalid/mcp",
        "https://user:secret@example.invalid/mcp",
        "https://example.invalid/mcp?token=secret",
        "https://example.invalid/mcp#fragment",
        " https://example.invalid/mcp",
        "https://a\r\nb/mcp",
    ],
)
def test_endpoint_configuration_rejects_unsafe_values(endpoint: str) -> None:
    with pytest.raises(ValidationError):
        config(endpoint=endpoint)


@pytest.mark.parametrize("token", ["", "with space", "bad\r\nvalue", "non-ascii-đ"])
def test_secret_config_and_header_injection_are_rejected(token: str) -> None:
    with pytest.raises(ValidationError):
        config(bearer_token=SecretStr(token))
    assert "synthetic-test-token" not in repr(config())


def test_header_mirroring_schema_requires_explicit_future_support() -> None:
    demo = build_demo()
    descriptor = demo.bindings[1].descriptor
    descriptor.input_schema["properties"]["snapshot_id"]["x-mcp-header"] = "Tenant"
    with pytest.raises(InvalidInputError):
        StreamableHTTPMCPClient(
            config(),
            bindings=demo.bindings,
            transport=httpx.MockTransport(lambda request: httpx.Response(500)),
        )


@pytest.mark.asyncio
async def test_success_does_not_store_server_cookie_as_future_authority() -> None:
    demo = build_demo()
    calls = 0

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert "cookie" not in request.headers
        return httpx.Response(
            200,
            json=rpc(request, result_for(request, demo)),
            headers={"Set-Cookie": "session=untrusted; Path=/"},
        )

    async with StreamableHTTPMCPClient(
        config(), bindings=demo.bindings, transport=httpx.MockTransport(handle)
    ) as client:
        await client.list_tools(timeout_seconds=1)
        await client.invoke(invocation(demo))
    assert calls == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["pin", "alias", "snapshot", "arguments"])
async def test_local_invalid_invocations_fail_before_http(change: str) -> None:
    async with backend("http") as (client, demo, requests):
        request = invocation(demo)
        if change == "pin":
            request = request.model_copy(
                update={"pin": request.pin.model_copy(update={"descriptor_hash": "0" * 64})}
            )
        elif change == "alias":
            request = request.model_copy(
                update={"call": request.call.model_copy(update={"tool_name": "unapproved"})}
            )
        elif change == "snapshot":
            request = request.model_copy(update={"snapshot_id": "other"})
        else:
            request.call.arguments["tenant_id"] = "other"
        with pytest.raises(InvalidInputError if change == "arguments" else ForbiddenError):
            await client.invoke(request)
        assert requests == []


@pytest.mark.asyncio
async def test_pagination_consumes_one_remaining_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    demo = build_demo()
    now = [100.0]
    timeouts: list[float] = []
    monkeypatch.setattr("apps.adapters.mcp_http.monotonic", lambda: now[0])

    def handle(request: httpx.Request) -> httpx.Response:
        timeouts.append(request.extensions["timeout"]["read"])
        result: dict[str, Any] = {"resultType": "complete", "_meta": server_meta(), "tools": []}
        if len(timeouts) == 1:
            now[0] = 100.6
            result["nextCursor"] = "page-2"
        return httpx.Response(200, json=rpc(request, result))

    async with StreamableHTTPMCPClient(
        config(), bindings=demo.bindings, transport=httpx.MockTransport(handle)
    ) as client:
        await client.list_tools(timeout_seconds=1)
    assert timeouts == pytest.approx([1, 0.4])


@pytest.mark.asyncio
async def test_late_complete_response_fails_whole_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    demo = build_demo()
    now = [0.0]
    monkeypatch.setattr("apps.adapters.mcp_http.monotonic", lambda: now[0])

    def handle(request: httpx.Request) -> httpx.Response:
        now[0] = 2.0
        return httpx.Response(200, json=rpc(request, result_for(request, demo)))

    async with StreamableHTTPMCPClient(
        config(), bindings=demo.bindings, transport=httpx.MockTransport(handle)
    ) as client:
        with pytest.raises(OperationTimeoutError):
            await client.invoke(invocation(demo))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "headers",
    [
        {"Content-Type": "application/json", "Content-Encoding": "gzip"},
        {"Content-Type": "text/plain"},
        {"Content-Type": "application/json", "Content-Length": "bad"},
        {"Content-Type": "application/json", "Content-Length": "0"},
    ],
)
async def test_invalid_http_framing_closes_response(headers: dict[str, str]) -> None:
    demo = build_demo()
    streams: list[Stream] = []

    def handle(request: httpx.Request) -> httpx.Response:
        stream = Stream([canonical_json(rpc(request, result_for(request, demo))).encode("utf-8")])
        streams.append(stream)
        return httpx.Response(200, headers=headers, stream=stream)

    async with StreamableHTTPMCPClient(
        config(), bindings=demo.bindings, transport=httpx.MockTransport(handle)
    ) as client:
        with pytest.raises(VerificationFailedError):
            await client.invoke(invocation(demo))
    assert all(stream.closed for stream in streams)


@pytest.mark.asyncio
async def test_cumulative_discovery_cap_is_applied_before_decoding_next_page() -> None:
    demo = build_demo()
    streams: list[Stream] = []
    calls = 0

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            result = {
                "resultType": "complete",
                "_meta": server_meta(),
                "tools": [],
                "nextCursor": "second",
            }
            return httpx.Response(200, json=rpc(request, result))
        # The remainder is smaller than this declared body; fail without reading it.
        stream = Stream([], block_after=True)
        streams.append(stream)
        return httpx.Response(
            200,
            headers={"Content-Type": "application/json", "Content-Length": "500"},
            stream=stream,
        )

    async with StreamableHTTPMCPClient(
        config(max_catalog_bytes=500), bindings=demo.bindings, transport=httpx.MockTransport(handle)
    ) as client:
        with pytest.raises(BudgetExceededError):
            await client.list_tools(timeout_seconds=1)
    assert calls == 2 and streams[0].closed and not streams[0].entered.is_set()


@pytest.mark.asyncio
async def test_client_close_is_idempotent_and_does_not_reopen_transport() -> None:
    demo = build_demo()
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(500)

    client = StreamableHTTPMCPClient(
        config(), bindings=demo.bindings, transport=httpx.MockTransport(handle)
    )
    await client.aclose()
    await client.aclose()
    with pytest.raises(ProviderUnavailableError):
        await client.list_tools(timeout_seconds=1)
    with pytest.raises(ProviderUnavailableError) as caught:
        await client.invoke(invocation(demo))
    assert caught.value.usage is not None and caught.value.usage.tool_calls == 0
    assert requests == []


@pytest.mark.parametrize(
    "changes",
    [
        {"max_pages": 0},
        {"max_pages": 17},
        {"max_notifications": -1},
        {"max_response_bytes": True},
        {"max_request_bytes": 0},
        {"max_catalog_bytes": 0},
    ],
)
def test_wire_limits_are_strict_and_bounded(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        config(**changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"server_id": "other"},
        {"server_version": "v2"},
    ],
)
def test_configuration_must_match_reviewed_bindings(changes: dict[str, object]) -> None:
    demo = build_demo()
    with pytest.raises(InvalidInputError):
        StreamableHTTPMCPClient(
            config(**changes),
            bindings=demo.bindings,
            transport=httpx.MockTransport(lambda request: httpx.Response(500)),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("overflow", [False, True])
async def test_raw_json_stream_is_bounded_and_closed(overflow: bool) -> None:
    demo = build_demo()
    streams: list[Stream] = []

    def handle(request: httpx.Request) -> httpx.Response:
        data = canonical_json(rpc(request, result_for(request, demo))).encode("utf-8")
        stream = Stream([data[:20], data[20:]], block_after=overflow)
        streams.append(stream)
        return httpx.Response(200, headers={"Content-Type": "application/json"}, stream=stream)

    async with StreamableHTTPMCPClient(
        config(max_response_bytes=21 if overflow else 262144),
        bindings=demo.bindings,
        transport=httpx.MockTransport(handle),
    ) as client:
        if overflow:
            with pytest.raises(BudgetExceededError):
                await client.invoke(invocation(demo))
        else:
            assert (await client.invoke(invocation(demo))).data["record_count"] == 3
    assert streams[0].closed
