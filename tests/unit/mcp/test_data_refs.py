"""MCP-06 local refs: scoped publication, point-of-use policy and integrity."""

import asyncio
from collections.abc import Awaitable, Callable
from hashlib import sha256

import pytest
from pydantic import ValidationError

from aegis.core.contracts import Principal, Role
from aegis.core.errors import (
    BudgetExceededError,
    ForbiddenError,
    InternalError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.json import canonical_json
from aegis.core.mcp import (
    MCPDataContext,
    MCPDataRef,
    MCPDataRefLimits,
    MCPGrant,
    MCPToolResult,
)
from aegis.mcp.data_refs import InMemoryMCPDataStore
from aegis.mcp.fake import InMemoryMCPAuditSink
from aegis.mcp.gateway import ReadOnlyMCPGateway
from aegis.mcp.policy import InMemoryReadOnlyPolicy
from apps.bnpl_smoke import (
    QUERY_END,
    QUERY_START,
    BNPLDemo,
    bnpl_call,
    bnpl_principal,
    build_demo,
)
from apps.data_ref_smoke import reader


def small_demo(store: InMemoryMCPDataStore | None = None) -> tuple[BNPLDemo, InMemoryMCPDataStore]:
    store = InMemoryMCPDataStore(MCPDataRefLimits(inline_max_bytes=1)) if store is None else store
    return build_demo(data_store=store), store


async def issue(demo: BNPLDemo) -> MCPToolResult:
    return await demo.gateway.invoke(
        bnpl_call(
            "get_risk_summary",
            start=QUERY_START,
            end=QUERY_END,
            group_by="currency",
        ),
        reader(),
    )


def revoke(demo: BNPLDemo, reference: MCPDataRef, *, restore: bool = False) -> None:

    admin = bnpl_principal(Role.ADMIN).model_copy(update={"scopes": ("mcp:manage_grants",)})
    demo.policy.set_grant(MCPGrant(tenant_id="A", tool_alias=reference.tool_alias), admin)
    if restore:
        demo.policy.set_grant(
            MCPGrant(
                tenant_id="A",
                tool_alias=reference.tool_alias,
                roles=(Role.ANALYST,),
                snapshot_ids=("S1",),
            ),
            admin,
        )


class HookStore(InMemoryMCPDataStore):
    def __init__(self) -> None:
        super().__init__(MCPDataRefLimits(inline_max_bytes=1))
        self.on_put: Callable[[], Awaitable[None]] | None = None
        self.on_read: Callable[[], Awaitable[None]] | None = None
        self.after_put: Callable[[MCPDataRef], None] | None = None
        self.after_read: Callable[[], None] | None = None

    async def put(self, context: MCPDataContext, payload: bytes) -> MCPDataRef:
        if self.on_put:
            await self.on_put()
        reference = await super().put(context, payload)
        if self.after_put:
            self.after_put(reference)
        return reference

    async def read(self, reference: MCPDataRef) -> bytes:
        if self.on_read:
            await self.on_read()
        payload = await super().read(reference)
        if self.after_read:
            self.after_read()
        return payload


@pytest.mark.asyncio
async def test_reference_delivery_and_fresh_resolve_do_not_invoke_tool_again() -> None:
    demo, store = small_demo()
    result = await issue(demo)
    reference = result.reference
    assert reference is not None
    assert result.data == {} and result.data_ref == reference.ref_id
    assert reference.tenant_id == "A" and reference.snapshot_id == "S1"
    assert reference.pin == result.pin and reference.tool_alias == "bnpl.get_risk_summary"
    assert store.entry_count == 1 and store.body_reads == 0
    resolved = await demo.gateway.resolve_data(reference, reader())
    assert resolved.data["groups"][0]["amount_minor"] == 60000
    payload = canonical_json(resolved.data).encode("utf-8")
    assert reference.checksum == sha256(payload).hexdigest() and reference.size_bytes == len(
        payload
    )
    assert resolved.usage.tool_calls == 0 and resolved.usage.cost_usd is None
    resolved.data.clear()
    assert (await demo.gateway.resolve_data(reference, reader())).data["matched_rows"] == 3
    assert demo.client.invocation_count == 1 and store.body_reads == 2
    events = [e for e in demo.audit.events if e.operation == "resolve"]
    assert [e.phase for e in events] == ["authorized", "completed", "authorized", "completed"]
    text = canonical_json([e.model_dump(mode="json") for e in demo.audit.events])
    assert all(secret not in text for secret in (reference.ref_id, "amount_minor", "60000"))


@pytest.mark.asyncio
async def test_inline_threshold_is_exact_and_storage_is_opt_in() -> None:
    legacy = build_demo()
    call = bnpl_call("get_risk_summary", start=QUERY_START, end=QUERY_END, group_by="currency")
    original = await legacy.gateway.invoke(call, reader())
    size = len(canonical_json(original.data).encode("utf-8"))
    for threshold, should_ref in ((size, False), (size - 1, True)):
        demo, store = small_demo(InMemoryMCPDataStore(MCPDataRefLimits(inline_max_bytes=threshold)))
        result = await issue(demo)
        assert (result.reference is not None) is should_ref
        assert store.entry_count == int(should_ref)
    assert original.reference is None and original.data_ref is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "identity",
    [
        bnpl_principal(),  # lacks resolve scope
        reader().model_copy(update={"scopes": ("mcp:invoke", "mcp:resolve")}),
        reader().model_copy(update={"scopes": ("mcp:resolve", "mcp:bnpl:read")}),  # no invoke
        reader().model_copy(update={"roles": (Role.VIEWER,)}),
        reader().model_copy(update={"tenant_id": "B"}),
        reader().model_copy(update={"policy_version": "old"}),
    ],
)
async def test_unauthorized_ref_use_never_reads_body(identity: Principal) -> None:
    demo, store = small_demo()
    reference = (await issue(demo)).reference
    assert reference is not None
    with pytest.raises(ForbiddenError) as caught:
        await demo.gateway.resolve_data(reference, identity)
    assert store.body_reads == 0 and caught.value.usage is not None
    assert caught.value.usage.tool_calls == 0 and demo.client.invocation_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"ref_id": "0" * 32},
        {"checksum": "0" * 64},
        {"size_bytes": 10},
        {"snapshot_id": "S2"},
        {"tenant_id": "B"},
        {"call_id": "other-call"},
        {"request_hash": "0" * 64},
        {"policy_version": "old"},
        {"tool_alias": "unknown"},
    ],
)
async def test_forged_descriptor_is_not_authority(changes: dict[str, object]) -> None:
    demo, store = small_demo()
    reference = (await issue(demo)).reference
    assert reference is not None
    forged = MCPDataRef.model_validate(reference.model_dump() | changes)
    with pytest.raises(ForbiddenError):
        await demo.gateway.resolve_data(forged, reader())
    assert store.body_reads == 0


@pytest.mark.asyncio
async def test_coherent_foreign_scope_edit_cannot_rebind_registered_body() -> None:
    demo, store = small_demo()
    reference = (await issue(demo)).reference
    assert reference is not None
    # B has a valid S1 grant, but cannot relabel A's registered descriptor.
    forged = reference.model_copy(update={"tenant_id": "B"})
    identity = reader().model_copy(update={"tenant_id": "B"})
    with pytest.raises(ForbiddenError):
        await demo.gateway.resolve_data(forged, identity)
    assert store.body_reads == 0


@pytest.mark.asyncio
async def test_revoke_blocks_use_then_new_authorization_can_read_after_regrant() -> None:
    demo, store = small_demo()
    reference = (await issue(demo)).reference
    assert reference is not None
    revoke(demo, reference)
    with pytest.raises(ForbiddenError):
        await demo.gateway.resolve_data(reference, reader())
    assert store.body_reads == 0
    revoke(demo, reference, restore=True)
    other_user = reader().model_copy(update={"user_id": "other-authorized-analyst"})
    assert (await demo.gateway.resolve_data(reference, other_user)).data["matched_rows"] == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("restore", [False, True])
async def test_inflight_revoke_and_regrant_block_resolution_release(restore: bool) -> None:
    store = HookStore()
    demo, _ = small_demo(store)
    reference = (await issue(demo)).reference
    assert reference is not None
    store.after_read = lambda: revoke(demo, reference, restore=restore)
    with pytest.raises(ForbiddenError):
        await demo.gateway.resolve_data(reference, reader())
    assert store.body_reads == 1 and demo.audit.events[-1].phase == "denied"


@pytest.mark.asyncio
async def test_policy_version_and_tool_pin_changes_reject_old_refs() -> None:
    demo, store = small_demo()
    reference = (await issue(demo)).reference
    assert reference is not None
    new = ReadOnlyMCPGateway(
        clients={demo.bindings[0].server_id: demo.client},
        bindings=demo.bindings,
        policy=InMemoryReadOnlyPolicy(
            version="new",
            grants=(
                MCPGrant(
                    tenant_id="A",
                    tool_alias=reference.tool_alias,
                    roles=(Role.ANALYST,),
                    snapshot_ids=("S1",),
                ),
            ),
        ),
        audit=InMemoryMCPAuditSink(),
        data_store=store,
    )
    with pytest.raises(ForbiddenError):
        await new.resolve_data(reference, reader().model_copy(update={"policy_version": "new"}))
    forged = reference.model_copy(
        update={"pin": reference.pin.model_copy(update={"descriptor_hash": "0" * 64})}
    )
    with pytest.raises(ForbiddenError):
        await demo.gateway.resolve_data(forged, reader())
    assert store.body_reads == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [b"{}", b"\xff\xff", b'{"groups":[]}'])
async def test_corrupt_bytes_fail_before_json_is_returned(payload: bytes) -> None:
    demo, store = small_demo()
    reference = (await issue(demo)).reference
    assert reference is not None
    store._entries[reference.ref_id] = (reference, payload)
    with pytest.raises(VerificationFailedError):
        await demo.gateway.resolve_data(reference, reader())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        b'{"x":1,"x":2}',
        b'{"x":NaN}',
        b"[]",
        b'{"invalid":"shape"}',
        b' {"groups": []}',
    ],
)
async def test_registered_bad_json_or_output_schema_cannot_bypass_resolver(payload: bytes) -> None:
    demo, store = small_demo()
    original = (await issue(demo)).reference
    assert original is not None
    context = MCPDataContext.model_validate(
        original.model_dump(include=set(MCPDataContext.model_fields))
    )
    reference = await store.put(context, payload)
    with pytest.raises(VerificationFailedError):
        await demo.gateway.resolve_data(reference, reader())


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["put", "read"])
@pytest.mark.parametrize("cancel", [False, True])
async def test_storage_timeout_cancel_has_safe_usage_and_no_continuation(
    stage: str,
    cancel: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = HookStore()
    demo, _ = small_demo(store)
    entered = asyncio.Event()
    original_timeout = asyncio.timeout
    timeouts: list[asyncio.Timeout] = []

    def capture_timeout(seconds: float | None) -> asyncio.Timeout:
        timeout = original_timeout(seconds)
        timeouts.append(timeout)
        return timeout

    monkeypatch.setattr("aegis.mcp.gateway.asyncio.timeout", capture_timeout)

    async def block() -> None:
        entered.set()
        await asyncio.Event().wait()

    if stage == "read":
        reference = (await issue(demo)).reference
        assert reference is not None
        store.on_read = block
        operation = demo.gateway.resolve_data(reference, reader())
    else:
        store.on_put = block
        operation = issue(demo)
    task = asyncio.create_task(operation)
    await asyncio.wait_for(entered.wait(), timeout=1)
    if cancel:
        task.cancel()
    else:
        # Expire the actual active timeout only after storage is waiting. This
        # exercises cancellation/translation without timing schema preparation.
        timeouts[-1].reschedule(asyncio.get_running_loop().time())
    with pytest.raises(asyncio.CancelledError if cancel else OperationTimeoutError):
        await task
    assert store.body_reads == 0
    assert store.entry_count == int(stage == "read")


@pytest.mark.asyncio
async def test_revoke_at_publication_rolls_back_unreleased_reference() -> None:
    store = HookStore()
    demo, _ = small_demo(store)
    store.after_put = lambda reference: revoke(demo, reference)
    with pytest.raises(ForbiddenError):
        await issue(demo)
    assert store.entry_count == store.total_bytes == 0


@pytest.mark.asyncio
async def test_audit_failure_rolls_back_new_ref_and_blocks_resolve_release() -> None:
    demo, store = small_demo()
    object.__setattr__(demo.gateway, "_audit", InMemoryMCPAuditSink(capacity=1))
    with pytest.raises(InternalError):
        await issue(demo)
    assert store.entry_count == 0
    demo, store = small_demo()
    reference = (await issue(demo)).reference
    assert reference is not None
    object.__setattr__(demo.gateway, "_audit", InMemoryMCPAuditSink(capacity=1))
    with pytest.raises(InternalError):
        await demo.gateway.resolve_data(reference, reader())
    assert store.body_reads == 1  # read happened; unavailable audit suppresses release


@pytest.mark.asyncio
@pytest.mark.parametrize("capacity", ["entry", "total", "result"])
async def test_store_limits_fail_without_evicting_existing_data(capacity: str) -> None:
    caps = MCPDataRefLimits(
        inline_max_bytes=1,
        max_entries=1 if capacity == "entry" else 64,
        max_result_bytes=700 if capacity == "total" else (2 if capacity == "result" else 1048576),
        max_total_bytes=700 if capacity == "total" else 8388608,
    )
    demo, store = small_demo(InMemoryMCPDataStore(caps))
    if capacity == "result":
        with pytest.raises(BudgetExceededError):
            await issue(demo)
        assert store.entry_count == 0
    else:
        reference = (await issue(demo)).reference
        assert reference is not None
        with pytest.raises(BudgetExceededError):
            await issue(demo)
        assert store.entry_count == 1
        assert (await demo.gateway.resolve_data(reference, reader())).data["matched_rows"] == 3


@pytest.mark.asyncio
async def test_store_read_failures_are_safe_and_do_not_reinvoke_tool() -> None:
    store = HookStore()
    demo, _ = small_demo(store)
    reference = (await issue(demo)).reference
    assert reference is not None

    async def fail() -> None:
        raise RuntimeError("private key / raw record")

    store.on_read = fail
    with pytest.raises(ProviderUnavailableError) as caught:
        await demo.gateway.resolve_data(reference, reader())
    assert "private" not in str(caught.value.to_dict())
    assert demo.client.invocation_count == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"inline_max_bytes": 0},
        {"max_result_bytes": 1},
        {"max_entries": True},
        {"inline_max_bytes": 100, "max_result_bytes": 50},
        {"max_total_bytes": 2},
    ],
)
def test_reference_limits_require_strict_ordered_caps(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        MCPDataRefLimits.model_validate(changes)


@pytest.mark.asyncio
@pytest.mark.parametrize("uri", ["../data.json", "file:///tmp/data", "https://evil.invalid/data"])
async def test_references_cannot_be_file_or_http_locations(uri: str) -> None:
    demo, store = small_demo()
    reference = (await issue(demo)).reference
    assert reference is not None
    with pytest.raises(ValidationError):
        MCPDataRef.model_validate(reference.model_dump() | {"ref_id": uri})
    assert store.body_reads == 0


@pytest.mark.asyncio
async def test_reference_result_contract_rejects_mixed_or_mismatched_delivery() -> None:
    demo, _ = small_demo()
    result = await issue(demo)
    for changes in (
        {"data": {"inline": 1}},
        {"data_ref": "wrong"},
        {"snapshot_id": "S2"},
        {"reference": None},
    ):
        with pytest.raises(ValidationError):
            MCPToolResult.model_validate(result.model_dump() | changes)


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [False, True])
async def test_utf8_byte_threshold_and_schema_before_publication(invalid: bool) -> None:
    from aegis.core.mcp import MCPCatalog, MCPToolBinding, MCPToolDescriptor
    from aegis.mcp.fake import FakeMCPClient

    message = {"text": "Tiếng Việt và dữ liệu 🎯"}
    char_size = len(canonical_json(message))
    store = InMemoryMCPDataStore(MCPDataRefLimits(inline_max_bytes=char_size))
    binding = MCPToolBinding(
        alias="knowledge.quote",
        server_id="fake",
        server_version="v1",
        category="knowledge",
        descriptor=MCPToolDescriptor(
            name="quote",
            version="v1",
            description="Synthetic UTF-8 payload",
            read_only=True,
            input_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {"snapshot_id": {"type": "string"}},
                "required": ["snapshot_id"],
            },
            output_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
            },
        ),
    )
    client = FakeMCPClient(
        MCPCatalog(server_id="fake", server_version="v1", tools=(binding.descriptor,)),
        data={("A", "quote", "S1"): {"text": 2} if invalid else message},
    )
    identity = reader().model_copy(update={"scopes": reader().scopes + ("mcp:knowledge:read",)})
    gateway = ReadOnlyMCPGateway(
        clients={"fake": client},
        bindings=(binding,),
        data_store=store,
        policy=InMemoryReadOnlyPolicy(
            version=identity.policy_version,
            grants=(
                MCPGrant(
                    tenant_id="A",
                    tool_alias=binding.alias,
                    roles=(Role.ANALYST,),
                    snapshot_ids=("S1",),
                ),
            ),
        ),
        audit=InMemoryMCPAuditSink(),
    )
    from aegis.core.contracts import ToolCall

    call = ToolCall(
        call_id="unicode",
        tool_name=binding.alias,
        arguments={"snapshot_id": "S1"},
        idempotency_key="unicode",
    )
    if invalid:
        with pytest.raises(VerificationFailedError):
            await gateway.invoke(call, identity)
        assert store.entry_count == 0
    else:
        result = await gateway.invoke(call, identity)
        assert result.reference is not None and result.reference.size_bytes > char_size
        resolved = await gateway.resolve_data(result.reference, identity)
        assert resolved.data == message
        assert (
            result.reference.checksum == sha256(canonical_json(message).encode("utf-8")).hexdigest()
        )


@pytest.mark.asyncio
async def test_changed_approved_tool_pin_denies_previously_issued_ref() -> None:
    demo, store = small_demo()
    reference = (await issue(demo)).reference
    assert reference is not None
    changed = tuple(
        b.model_copy(update={"descriptor": b.descriptor.model_copy(update={"version": "v2"})})
        for b in demo.bindings
    )
    gateway = ReadOnlyMCPGateway(
        clients={changed[0].server_id: demo.client},
        bindings=changed,
        policy=demo.policy,
        audit=demo.audit,
        data_store=store,
    )
    with pytest.raises(ForbiddenError):
        await gateway.resolve_data(reference, reader())
    assert store.body_reads == 0


@pytest.mark.asyncio
async def test_late_storage_completion_cannot_escape_resolve_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = HookStore()
    demo, _ = small_demo(store)
    reference = (await issue(demo)).reference
    assert reference is not None
    now = [0.0]
    monkeypatch.setattr("aegis.mcp.gateway.monotonic", lambda: now[0])

    def late() -> None:
        now[0] = 2.0

    store.after_read = late
    with pytest.raises(OperationTimeoutError):
        await demo.gateway.resolve_data(reference, reader(), timeout_seconds=1)
