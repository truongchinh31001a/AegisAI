"""Explicit offline composition of pinned synthetic metadata tools and policy."""

import asyncio
from dataclasses import dataclass

from pydantic import JsonValue

from aegis.core.contracts import Principal, Role, ToolCall
from aegis.core.errors import ForbiddenError, InvalidInputError
from aegis.core.json import canonical_json
from aegis.core.mcp import MCPCatalog, MCPCategory, MCPGrant, MCPToolBinding, MCPToolDescriptor
from aegis.mcp.fake import FakeMCPClient, InMemoryMCPAuditSink
from aegis.mcp.gateway import ReadOnlyMCPGateway
from aegis.mcp.policy import InMemoryReadOnlyPolicy


def demo_principal(role: Role) -> Principal:
    return Principal(
        user_id=f"synthetic-{role.value}",
        tenant_id="demo-tenant",
        roles=(role,),
        scopes=("mcp:discover", "mcp:invoke", "mcp:knowledge:read", "mcp:bnpl:read"),
        policy_version="demo-v1",
    )


def demo_call(alias: str = "bnpl.manifest") -> ToolCall:
    return ToolCall(
        call_id="synthetic-call",
        tool_name=alias,
        arguments={"snapshot_id": "synthetic-v1"},
        idempotency_key="synthetic-key",
    )


@dataclass(frozen=True)
class MCPDemo:
    gateway: ReadOnlyMCPGateway
    client: FakeMCPClient
    policy: InMemoryReadOnlyPolicy
    audit: InMemoryMCPAuditSink
    bindings: tuple[MCPToolBinding, ...]


def build_demo() -> MCPDemo:
    input_schema: dict[str, JsonValue] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"snapshot_id": {"type": "string", "enum": ["synthetic-v1"]}},
        "required": ["snapshot_id"],
    }
    output_schema: dict[str, JsonValue] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "kind": {"type": "string", "enum": ["synthetic-policy", "synthetic-bnpl"]},
            "record_count": {"type": "integer", "minimum": 0, "maximum": 100},
            "schema_version": {"type": "string", "const": "synthetic-v1"},
        },
        "required": ["kind", "record_count", "schema_version"],
    }
    categories: tuple[MCPCategory, ...] = ("knowledge", "bnpl")
    bindings = tuple(
        MCPToolBinding(
            alias=f"{category}.manifest",
            server_id="fake-metadata",
            server_version="v1",
            category=category,
            descriptor=MCPToolDescriptor(
                name=f"get_{category}_manifest",
                version="v1",
                read_only=True,
                description=f"Synthetic {category} metadata only; no real data mapping.",
                input_schema=input_schema,
                output_schema=output_schema,
            ),
        )
        for category in categories
    )
    client = FakeMCPClient(
        MCPCatalog(
            server_id="fake-metadata",
            server_version="v1",
            tools=tuple(binding.descriptor for binding in bindings),
        ),
        data={
            ("demo-tenant", binding.descriptor.name, "synthetic-v1"): {
                "kind": f"synthetic-{'policy' if binding.category == 'knowledge' else 'bnpl'}",
                "record_count": 3,
                "schema_version": "synthetic-v1",
            }
            for binding in bindings
        },
    )
    policy = InMemoryReadOnlyPolicy(
        version="demo-v1",
        grants=tuple(
            MCPGrant(
                tenant_id="demo-tenant",
                tool_alias=binding.alias,
                roles=(Role.VIEWER, Role.ANALYST, Role.ADMIN),
                snapshot_ids=("synthetic-v1",),
            )
            for binding in bindings
        ),
    )
    audit = InMemoryMCPAuditSink()
    gateway = ReadOnlyMCPGateway(
        clients={"fake-metadata": client},
        bindings=bindings,
        policy=policy,
        audit=audit,
    )
    return MCPDemo(gateway, client, policy, audit, bindings)


async def run_smoke() -> dict[str, JsonValue]:
    demo = build_demo()
    analyst = demo_principal(Role.ANALYST)
    viewer = demo_principal(Role.VIEWER)
    analyst_tools = await demo.gateway.list_tools(analyst)
    viewer_tools = await demo.gateway.list_tools(viewer)
    result = await demo.gateway.invoke(demo_call(), analyst)
    before = len(demo.client.requests)
    try:
        await demo.gateway.invoke(demo_call(), viewer)
    except ForbiddenError:
        viewer_denied = True
    else:
        viewer_denied = False
    spoof = demo_call().model_copy(
        update={"arguments": {"snapshot_id": "synthetic-v1", "tenant_id": "other-tenant"}}
    )
    try:
        await demo.gateway.invoke(spoof, analyst)
    except InvalidInputError:
        spoof_denied = True
    else:
        spoof_denied = False
    return {
        "mode": "synthetic-offline",
        "analyst_tools": [t.alias for t in analyst_tools],
        "viewer_tools": [t.alias for t in viewer_tools],
        "status": result.status.value,
        "pin": result.pin.descriptor_hash,
        "viewer_bnpl_denied": viewer_denied,
        "spoofed_tenant_denied": spoof_denied,
        "denied_invocations": len(demo.client.requests) - before,
        "tool_calls": len(demo.client.requests),
        "audit_events": len(demo.audit.events),
    }


def main() -> None:
    print(canonical_json(asyncio.run(run_smoke())))


if __name__ == "__main__":
    main()
