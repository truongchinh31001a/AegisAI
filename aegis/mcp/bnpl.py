"""Pure synthetic read-only business tools; no SQL, network or real BNPL mapping."""

import asyncio
from copy import deepcopy
from datetime import timedelta
from time import monotonic
from typing import Literal

from pydantic import JsonValue, ValidationError

from aegis.core.bnpl import (
    COLUMNS,
    BNPLColumn,
    BNPLFlaggedArgs,
    BNPLFlaggedResult,
    BNPLLimits,
    BNPLManifest,
    BNPLManifestArgs,
    BNPLManifestResult,
    BNPLProvenance,
    BNPLQueryArgs,
    BNPLSnapshot,
    BNPLSnapshotSource,
    BNPLSummaryArgs,
    BNPLSummaryGroup,
    BNPLSummaryResult,
    BNPLTransaction,
    bnpl_digest,
    utc_instant,
)
from aegis.core.contracts import Contract, Usage, validate_contract
from aegis.core.errors import (
    AegisError,
    BudgetExceededError,
    ForbiddenError,
    InvalidInputError,
    OperationTimeoutError,
    VerificationFailedError,
)
from aegis.core.json import canonical_json, parse_json
from aegis.core.mcp import (
    MCPCatalog,
    MCPDataRefLimits,
    MCPInvocation,
    MCPLimits,
    MCPPolicy,
    MCPReply,
    MCPToolBinding,
    MCPToolDescriptor,
)
from aegis.mcp.schema import checked_schema, tool_pin

SERVER_ID = "synthetic-bnpl"
SERVER_VERSION = "v1"
type BNPLTool = Literal["get_data_manifest", "get_risk_summary", "list_flagged_transactions"]
_TOOLS: tuple[BNPLTool, ...] = (
    "get_data_manifest",
    "get_risk_summary",
    "list_flagged_transactions",
)


def prepare_bnpl_snapshot(source: BNPLSnapshotSource) -> BNPLSnapshot:
    """Seal a validated source; duplicate tenant/snapshot publication is rejected later."""
    source = validate_contract(BNPLSnapshotSource, source)
    payload = source.model_dump(mode="json", exclude={"rows"})
    payload.update(
        {
            "manifest_version": "v1",
            "schema_version": "bnpl-synthetic-v1",
            "dataset_id": "bnpl-synthetic",
            "synthetic": True,
            "row_count": len(source.rows),
            "amount_unit": "minor_units_scale_2",
            "timestamp_semantics": "event_time_utc_start_inclusive_end_exclusive",
            "label_semantics": "synthetic_flag_not_credit_risk",
            "prediction_horizon": "not_applicable_synthetic",
            "model_versions": sorted(
                {r.model_version for r in source.rows if r.model_version is not None}
            ),
            "data_checksum": bnpl_digest([r.model_dump(mode="json") for r in source.rows]),
        }
    )
    payload["manifest_checksum"] = bnpl_digest(payload)
    return BNPLSnapshot(manifest=BNPLManifest.model_validate(payload), rows=source.rows)


def _inline_schema(model: type[Contract]) -> dict[str, JsonValue]:
    """Inline only locally generated DTO definitions, never discovered references."""
    schema = deepcopy(model.model_json_schema(mode="serialization"))
    definitions = schema.pop("$defs", {})

    def expand(value: object) -> object:
        if isinstance(value, list):
            return [expand(child) for child in value]
        if isinstance(value, dict):
            if "$ref" in value:
                reference = value["$ref"]
                if not isinstance(reference, str) or not reference.startswith("#/$defs/"):
                    raise InvalidInputError()
                return expand(definitions[reference.removeprefix("#/$defs/")])
            return {key: expand(child) for key, child in value.items()}
        return value

    expanded = expand(schema)
    assert isinstance(expanded, dict)
    schema = expanded
    if model is BNPLFlaggedResult:
        # A generic scalar dictionary loses each selected column's type and
        # permits undeclared projections on the wire. Keep the trusted DTO's
        # exact cell constraints in the pinned schema, without remote refs.
        transaction = _inline_schema(BNPLTransaction)
        fields = transaction["properties"]
        assert isinstance(fields, dict)
        cells: dict[str, JsonValue] = {}
        for column in COLUMNS:
            field = deepcopy(fields[column])
            assert isinstance(field, dict)
            field.pop("default", None)
            alternatives = field.pop("anyOf", None)
            if isinstance(alternatives, list):
                nonnull = [item for item in alternatives if item != {"type": "null"}]
                assert len(nonnull) == 1 and isinstance(nonnull[0], dict)
                field.update(nonnull[0])
            cells[column] = field
        schema["properties"]["rows"]["items"] = {
            "type": "object",
            "properties": cells,
            "additionalProperties": False,
        }
        schema["properties"]["columns"]["uniqueItems"] = True
        schema["allOf"] = [
            {
                "if": {"properties": {"columns": {"contains": {"const": column}}}},
                "then": {"properties": {"rows": {"items": {"required": [column]}}}},
                "else": {"properties": {"rows": {"items": {"not": {"required": [column]}}}}},
            }
            for column in COLUMNS
        ]
    descriptor = MCPToolDescriptor.model_validate(
        {
            "name": "schema",
            "version": "v1",
            "description": "Local DTO schema",
            "read_only": True,
            "input_schema": schema,
            "output_schema": schema,
        }
    )
    checked_schema(descriptor.input_schema, MCPLimits().max_schema_chars)
    return descriptor.input_schema


def bnpl_bindings(limits: BNPLLimits | None = None) -> tuple[MCPToolBinding, ...]:
    limits = validate_contract(BNPLLimits, BNPLLimits() if limits is None else limits)
    inputs: dict[BNPLTool, type[Contract]] = {
        "get_data_manifest": BNPLManifestArgs,
        "get_risk_summary": BNPLSummaryArgs,
        "list_flagged_transactions": BNPLFlaggedArgs,
    }
    outputs: dict[BNPLTool, type[Contract]] = {
        "get_data_manifest": BNPLManifestResult,
        "get_risk_summary": BNPLSummaryResult,
        "list_flagged_transactions": BNPLFlaggedResult,
    }
    bindings: list[MCPToolBinding] = []
    for name in _TOOLS:
        schema = _inline_schema(inputs[name])
        if name == "list_flagged_transactions":
            # All defaults and semantic range checks still run in the server.
            properties = schema["properties"]
            assert isinstance(properties, dict)
            limit = properties["limit"]
            columns = properties["columns"]
            assert isinstance(limit, dict) and isinstance(columns, dict)
            limit["maximum"] = limits.max_rows
            columns.update({"maxItems": limits.max_columns, "uniqueItems": True})
        output_schema = _inline_schema(outputs[name])
        output_properties = output_schema["properties"]
        assert isinstance(output_properties, dict)
        if name == "list_flagged_transactions":
            for field_name, keyword, cap in (
                ("rows", "maxItems", limits.max_rows),
                ("returned_rows", "maximum", limits.max_rows),
                ("columns", "maxItems", limits.max_columns),
            ):
                field_schema = output_properties[field_name]
                assert isinstance(field_schema, dict)
                field_schema[keyword] = cap
        elif name == "get_risk_summary":
            groups_schema = output_properties["groups"]
            assert isinstance(groups_schema, dict)
            groups_schema["maxItems"] = limits.max_rows
        bindings.append(
            MCPToolBinding(
                alias=f"bnpl.{name}",
                server_id=SERVER_ID,
                server_version=SERVER_VERSION,
                category="bnpl",
                descriptor=MCPToolDescriptor(
                    name=name,
                    version="v1",
                    read_only=True,
                    description=(
                        f"Synthetic read-only {name}. UTC [start,end), no FX. "
                        f"Limits: {canonical_json(limits.model_dump(mode='json'))}"
                    ),
                    input_schema=schema,
                    output_schema=output_schema,
                ),
            )
        )
    return tuple(bindings)


class SyntheticBNPLClient:
    """In-memory MCPClient with immutable snapshots and independent per-call policy.

    Snapshots are canonical strings, not caller-owned mutable records. Counters
    are offline test observations, not durable audit or external DB measurements.
    """

    def __init__(
        self,
        snapshots: tuple[BNPLSnapshot, ...],
        *,
        policy: MCPPolicy,
        limits: BNPLLimits | None = None,
        result_limits: MCPDataRefLimits | None = None,
    ) -> None:
        self._limits = validate_contract(BNPLLimits, BNPLLimits() if limits is None else limits)
        if len(snapshots) > self._limits.max_snapshots:
            raise BudgetExceededError()
        self._bindings = {b.descriptor.name: b for b in bnpl_bindings(self._limits)}
        self._policy = policy
        self._result_limits = (
            validate_contract(MCPDataRefLimits, result_limits)
            if result_limits is not None
            else None
        )
        self._payloads: dict[tuple[str, str], str] = {}
        for original in snapshots:
            snapshot = validate_contract(BNPLSnapshot, original)
            key = (snapshot.manifest.tenant_id, snapshot.manifest.snapshot_id)
            if key in self._payloads:
                raise InvalidInputError()
            if len(snapshot.rows) > self._limits.max_snapshot_rows:
                raise BudgetExceededError()
            self._payloads[key] = canonical_json(snapshot.model_dump(mode="json"))
        self.invocation_count = 0
        self.snapshot_reads = 0
        self.rows_scanned = 0

    async def list_tools(self, *, timeout_seconds: float) -> MCPCatalog:
        validate_contract(MCPLimits, {"timeout_seconds": timeout_seconds})
        return MCPCatalog(
            server_id=SERVER_ID,
            server_version=SERVER_VERSION,
            tools=tuple(b.descriptor.model_copy(deep=True) for b in self._bindings.values()),
        )

    def _arguments(self, request: MCPInvocation) -> BNPLManifestArgs:
        name = request.pin.tool_name
        arguments = request.call.arguments
        contract: type[BNPLManifestArgs]
        if name == "get_data_manifest":
            contract = BNPLManifestArgs
        elif name == "get_risk_summary":
            contract = BNPLSummaryArgs
        else:
            contract = BNPLFlaggedArgs
        parsed = validate_contract(contract, arguments)
        if parsed.snapshot_id != request.snapshot_id:
            raise InvalidInputError()
        if isinstance(parsed, BNPLQueryArgs):
            if utc_instant(parsed.end) - utc_instant(parsed.start) > timedelta(
                days=self._limits.max_date_range_days
            ):
                raise InvalidInputError()
        if isinstance(parsed, BNPLFlaggedArgs) and (
            parsed.limit > self._limits.max_rows or len(parsed.columns) > self._limits.max_columns
        ):
            raise InvalidInputError()
        return parsed

    def _read(self, tenant_id: str, snapshot_id: str) -> BNPLSnapshot:
        payload = self._payloads.get((tenant_id, snapshot_id))
        if payload is None:
            raise ForbiddenError()
        self.snapshot_reads += 1
        try:
            snapshot = BNPLSnapshot.model_validate(parse_json(payload))
        except (ValidationError, ValueError, TypeError, RecursionError):
            raise VerificationFailedError() from None
        if (snapshot.manifest.tenant_id, snapshot.manifest.snapshot_id) != (tenant_id, snapshot_id):
            raise VerificationFailedError()
        return snapshot

    async def invoke(self, request: MCPInvocation) -> MCPReply:
        request = validate_contract(MCPInvocation, request).model_copy(deep=True)
        deadline = monotonic() + request.timeout_seconds
        self.invocation_count += 1
        try:
            binding = self._bindings.get(request.pin.tool_name)
            if (
                binding is None
                or request.pin != tool_pin(binding)
                or request.call.tool_name != binding.alias
            ):
                raise ForbiddenError()
            authorization = self._policy.authorize(
                binding,
                request.principal,
                operation="invoke",
                snapshot_id=request.snapshot_id,
            )
            arguments = self._arguments(request)
            async with asyncio.timeout(request.timeout_seconds):
                await asyncio.sleep(0)
                self._policy.check(authorization, binding, request.principal)
                snapshot = self._read(request.principal.tenant_id, request.snapshot_id)
                if isinstance(arguments, BNPLQueryArgs):
                    if (
                        not snapshot.manifest.coverage_start
                        <= arguments.start
                        < arguments.end
                        <= (snapshot.manifest.coverage_end)
                    ):
                        raise InvalidInputError()
                    self.rows_scanned += len(snapshot.rows)
                    rows = tuple(
                        r for r in snapshot.rows if arguments.start <= r.event_time < arguments.end
                    )
                    data: Contract = (
                        self._summary(snapshot, rows, arguments)
                        if isinstance(arguments, BNPLSummaryArgs)
                        else self._flagged(
                            snapshot, rows, BNPLFlaggedArgs.model_validate(arguments)
                        )
                    )
                else:
                    data = BNPLManifestResult(manifest=snapshot.manifest, limits=self._limits)
                payload = data.model_dump(mode="json")
                text = canonical_json(payload)
                if self._result_limits is None:
                    if len(text) > MCPLimits().max_output_chars:
                        raise BudgetExceededError()
                elif len(text.encode("utf-8")) > self._result_limits.max_result_bytes:
                    raise BudgetExceededError()
                await asyncio.sleep(0)
                self._policy.check(authorization, binding, request.principal)
                if monotonic() >= deadline:
                    raise OperationTimeoutError()
                return MCPReply.model_validate(
                    {
                        "pin": request.pin,
                        "call_id": request.call.call_id,
                        "tenant_id": request.principal.tenant_id,
                        "snapshot_id": request.snapshot_id,
                        "data": payload,
                    }
                )
        except TimeoutError:
            raise OperationTimeoutError(usage=Usage(tool_calls=1)) from None
        except AegisError as error:
            raise type(error)(usage=Usage(tool_calls=1)) from None

    @staticmethod
    def _provenance(snapshot: BNPLSnapshot) -> BNPLProvenance:
        manifest = snapshot.manifest
        return BNPLProvenance(
            tenant_id=manifest.tenant_id,
            snapshot_id=manifest.snapshot_id,
            data_checksum=manifest.data_checksum,
            manifest_checksum=manifest.manifest_checksum,
            model_versions=manifest.model_versions,
        )

    @staticmethod
    def _missing(
        snapshot: BNPLSnapshot,
        rows: tuple[BNPLTransaction, ...],
        columns: tuple[BNPLColumn, ...],
    ) -> tuple[BNPLColumn, ...]:
        return tuple(
            column
            for column in COLUMNS
            if column in columns
            and (
                column not in snapshot.manifest.available_columns
                or any(getattr(row, column) is None for row in rows)
            )
        )

    def _summary(
        self,
        snapshot: BNPLSnapshot,
        rows: tuple[BNPLTransaction, ...],
        arguments: BNPLSummaryArgs,
    ) -> BNPLSummaryResult:
        required: tuple[BNPLColumn, ...] = ("amount_minor", "currency", "predicted_label")
        missing = self._missing(snapshot, rows, required)
        groups: dict[tuple[str, str], list[BNPLTransaction]] = {}
        if not missing:
            for row in rows:
                assert row.currency is not None
                group = row.currency if arguments.group_by == "currency" else row.event_time[:10]
                key = (group, row.currency)
                if key not in groups and len(groups) >= self._limits.max_rows:
                    raise BudgetExceededError()
                groups.setdefault(key, []).append(row)
        values = tuple(
            BNPLSummaryGroup.model_validate(
                {
                    "group": group,
                    "currency": currency,
                    "transaction_count": len(members),
                    "amount_minor": sum(
                        r.amount_minor for r in members if r.amount_minor is not None
                    ),
                    "flagged_count": sum(r.predicted_label == "flagged" for r in members),
                    "flagged_amount_minor": sum(
                        r.amount_minor
                        for r in members
                        if r.predicted_label == "flagged" and r.amount_minor is not None
                    ),
                }
            )
            for (group, currency), members in sorted(groups.items())
        )
        return BNPLSummaryResult(
            provenance=self._provenance(snapshot),
            start=arguments.start,
            end=arguments.end,
            status="unavailable" if missing else "complete",
            missing_fields=missing,
            group_by=arguments.group_by,
            matched_rows=len(rows),
            groups=values,
        )

    def _flagged(
        self,
        snapshot: BNPLSnapshot,
        rows: tuple[BNPLTransaction, ...],
        arguments: BNPLFlaggedArgs,
    ) -> BNPLFlaggedResult:
        flagged = tuple(r for r in rows if r.predicted_label == "flagged")
        missing_set = set(
            self._missing(snapshot, rows, ("predicted_label",))
            + self._missing(snapshot, flagged, arguments.columns)
        )
        missing = tuple(column for column in COLUMNS if column in missing_set)
        selected = () if missing else flagged[: arguments.limit]
        truncated = not missing and len(selected) < len(flagged)
        return BNPLFlaggedResult.model_validate(
            {
                "provenance": self._provenance(snapshot),
                "start": arguments.start,
                "end": arguments.end,
                "status": "unavailable" if missing else ("partial" if truncated else "complete"),
                "missing_fields": missing,
                "columns": arguments.columns,
                "matched_rows": len(rows),
                "flagged_rows": None if missing else len(flagged),
                "returned_rows": len(selected),
                "truncated": truncated,
                "rows": [
                    {column: getattr(row, column) for column in arguments.columns}
                    for row in selected
                ],
            }
        )
