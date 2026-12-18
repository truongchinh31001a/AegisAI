"""Bounded immutable local result storage; references are IDs, not capabilities."""

from hashlib import sha256
from threading import Lock
from uuid import uuid4

from aegis.core.contracts import validate_contract
from aegis.core.errors import BudgetExceededError, ForbiddenError
from aegis.core.mcp import MCPDataContext, MCPDataRef, MCPDataRefLimits


class InMemoryMCPDataStore:
    """Ephemeral storage for an application-owned gateway, with no public write API.

    Access policy is enforced by the resolver before body access. This storage port
    additionally compares every field with its authoritative registered descriptor.
    No eviction, URL fetch, filesystem, database or durable retention is implied.
    """

    def __init__(self, limits: MCPDataRefLimits | None = None) -> None:
        self._limits = validate_contract(
            MCPDataRefLimits,
            MCPDataRefLimits() if limits is None else limits,
        )
        self._entries: dict[str, tuple[MCPDataRef, bytes]] = {}
        self._total_bytes = 0
        self._lock = Lock()
        self.body_reads = 0

    @property
    def limits(self) -> MCPDataRefLimits:
        return self._limits

    @property
    def entry_count(self) -> int:
        with self._lock:
            return len(self._entries)

    @property
    def total_bytes(self) -> int:
        with self._lock:
            return self._total_bytes

    async def put(self, context: MCPDataContext, payload: bytes) -> MCPDataRef:
        context = validate_contract(MCPDataContext, context)
        if not isinstance(payload, bytes) or not 2 <= len(payload) <= self._limits.max_result_bytes:
            raise BudgetExceededError()
        with self._lock:
            if (
                len(self._entries) >= self._limits.max_entries
                or self._total_bytes + len(payload) > self._limits.max_total_bytes
            ):
                raise BudgetExceededError()
            ref_id = uuid4().hex
            if ref_id in self._entries:
                # Never overwrite even in the event of a broken ID generator.
                raise BudgetExceededError()
            reference = MCPDataRef(
                **context.model_dump(),
                ref_id=ref_id,
                checksum=sha256(payload).hexdigest(),
                size_bytes=len(payload),
            )
            self._entries[ref_id] = (reference, payload)
            self._total_bytes += len(payload)
            return reference.model_copy(deep=True)

    async def read(self, reference: MCPDataRef) -> bytes:
        reference = validate_contract(MCPDataRef, reference)
        with self._lock:
            entry = self._entries.get(reference.ref_id)
            if entry is None or entry[0] != reference:
                raise ForbiddenError()
            self.body_reads += 1
            return entry[1]

    async def discard(self, reference: MCPDataRef) -> None:
        with self._lock:
            entry = self._entries.get(reference.ref_id)
            if entry is not None and entry[0] == reference:
                del self._entries[reference.ref_id]
                # Release the committed reservation, even if corrupt stored bytes
                # changed length before the resolver detected the corruption.
                self._total_bytes -= entry[0].size_bytes
