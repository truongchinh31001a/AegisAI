"""Versioned synthetic BNPL contracts; no assumptions about a real BNPL schema."""

from datetime import UTC, datetime
from hashlib import sha256
from typing import Annotated, Literal, Self

from pydantic import (
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    TypeAdapter,
    field_validator,
    model_validator,
)

from aegis.core.contracts import SHA256, Contract, Identifier, NonNegativeInt
from aegis.core.json import canonical_json
from aegis.core.mcp import MCPName

UTC_PATTERN = (
    r"^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T"
    r"([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]Z$"
)
type BNPLTimestamp = Annotated[
    str, Field(strict=True, pattern=UTC_PATTERN, min_length=20, max_length=20)
]
type BNPLColumn = Literal[
    "transaction_id",
    "event_time",
    "amount_minor",
    "currency",
    "predicted_label",
    "prediction_score",
    "prediction_time",
    "model_version",
    "customer_pseudonym",
]
type BNPLCurrency = Literal["USD", "EUR"]
type BNPLStatus = Literal["complete", "partial", "unavailable"]
type BNPLGroupBy = Literal["currency", "day"]
type MinorAmount = Annotated[int, Field(strict=True, ge=0, le=99_999_999_999)]
type PredictionScore = Annotated[
    str, Field(strict=True, pattern=r"^(0(?:\.[0-9]{1,6})?|1(?:\.0{1,6})?)$")
]

COLUMNS: tuple[BNPLColumn, ...] = (
    "transaction_id",
    "event_time",
    "amount_minor",
    "currency",
    "predicted_label",
    "prediction_score",
    "prediction_time",
    "model_version",
    "customer_pseudonym",
)


def utc_instant(value: str) -> datetime:
    """Canonical UTC seconds only: no naive dates, offsets or numeric coercion."""
    parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    if len(value) != 20 or parsed.strftime("%Y-%m-%dT%H:%M:%SZ") != value:
        raise ValueError("Expected a canonical UTC timestamp")
    return parsed


def bnpl_digest(value: object) -> str:
    return sha256(canonical_json(value).encode("utf-8")).hexdigest()


class BNPLLimits(Contract):
    max_date_range_days: Annotated[int, Field(strict=True, ge=1, le=366)] = 92
    max_rows: Annotated[int, Field(strict=True, ge=1, le=1000)] = 100
    max_columns: Annotated[int, Field(strict=True, ge=1, le=9)] = 6
    max_snapshot_rows: Annotated[int, Field(strict=True, ge=1, le=10_000)] = 1000
    max_snapshots: Annotated[int, Field(strict=True, ge=1, le=64)] = 16


class BNPLTransaction(Contract):
    tenant_id: Identifier
    snapshot_id: MCPName
    transaction_id: MCPName
    event_time: BNPLTimestamp
    amount_minor: MinorAmount | None = None
    currency: BNPLCurrency | None = None
    predicted_label: Literal["flagged", "clear"] | None = None
    prediction_score: PredictionScore | None = None
    prediction_time: BNPLTimestamp | None = None
    model_version: MCPName | None = None
    customer_pseudonym: MCPName | None = Field(default=None, repr=False)

    @field_validator("event_time", "prediction_time")
    @classmethod
    def calendar_timestamp(cls, value: str | None) -> str | None:
        if value is not None:
            utc_instant(value)
        return value

    @model_validator(mode="after")
    def prediction_follows_event(self) -> Self:
        if self.prediction_time is not None and self.prediction_time < self.event_time:
            raise ValueError("Synthetic prediction time cannot precede its event")
        return self


def _column_adapter(column: BNPLColumn) -> TypeAdapter[object]:
    annotation = BNPLTransaction.model_fields[column].annotation
    assert annotation is not None
    return TypeAdapter[object](annotation)


_COLUMN_VALIDATORS = {column: _column_adapter(column) for column in COLUMNS}


class BNPLSnapshotSource(Contract):
    """Explicit source mapping. Missing/null values remain unknown."""

    tenant_id: Identifier
    snapshot_id: MCPName
    captured_at: BNPLTimestamp
    coverage_start: BNPLTimestamp
    coverage_end: BNPLTimestamp
    available_columns: Annotated[tuple[BNPLColumn, ...], Field(min_length=2, max_length=9)]
    rows: Annotated[tuple[BNPLTransaction, ...], Field(max_length=10_000, repr=False)]

    @field_validator("captured_at", "coverage_start", "coverage_end")
    @classmethod
    def calendar_timestamp(cls, value: str) -> str:
        utc_instant(value)
        return value

    @model_validator(mode="after")
    def consistent_source(self) -> Self:
        if not self.coverage_start < self.coverage_end <= self.captured_at:
            raise ValueError("Synthetic coverage must end at or before capture")
        if len(set(self.available_columns)) != len(self.available_columns) or not {
            "transaction_id",
            "event_time",
        } <= set(self.available_columns):
            raise ValueError("Unique source columns must include identity and event time")
        seen: set[str] = set()
        for row in self.rows:
            if (
                row.tenant_id != self.tenant_id
                or row.snapshot_id != self.snapshot_id
                or row.transaction_id in seen
                or not self.coverage_start <= row.event_time < self.coverage_end
                or (row.prediction_time is not None and row.prediction_time > self.captured_at)
            ):
                raise ValueError("Rows must match their unique scoped snapshot and coverage")
            seen.add(row.transaction_id)
            if any(
                getattr(row, column) is not None
                for column in COLUMNS
                if column not in self.available_columns
            ):
                raise ValueError("Unavailable source columns cannot contain invented mappings")
        object.__setattr__(
            self,
            "available_columns",
            tuple(column for column in COLUMNS if column in self.available_columns),
        )
        object.__setattr__(
            self,
            "rows",
            tuple(sorted(self.rows, key=lambda row: (row.event_time, row.transaction_id))),
        )
        return self


class BNPLManifest(Contract):
    manifest_version: Literal["v1"] = "v1"
    schema_version: Literal["bnpl-synthetic-v1"] = "bnpl-synthetic-v1"
    dataset_id: Literal["bnpl-synthetic"] = "bnpl-synthetic"
    synthetic: Literal[True] = True
    tenant_id: Identifier
    snapshot_id: MCPName
    captured_at: BNPLTimestamp
    coverage_start: BNPLTimestamp
    coverage_end: BNPLTimestamp
    available_columns: Annotated[tuple[BNPLColumn, ...], Field(min_length=2, max_length=9)]
    row_count: Annotated[int, Field(strict=True, ge=0, le=10_000)]
    amount_unit: Literal["minor_units_scale_2"] = "minor_units_scale_2"
    timestamp_semantics: Literal["event_time_utc_start_inclusive_end_exclusive"] = (
        "event_time_utc_start_inclusive_end_exclusive"
    )
    label_semantics: Literal["synthetic_flag_not_credit_risk"] = "synthetic_flag_not_credit_risk"
    prediction_horizon: Literal["not_applicable_synthetic"] = "not_applicable_synthetic"
    model_versions: Annotated[tuple[MCPName, ...], Field(max_length=64)]
    data_checksum: SHA256
    manifest_checksum: SHA256

    @model_validator(mode="after")
    def consistent_metadata(self) -> Self:
        for value in (self.captured_at, self.coverage_start, self.coverage_end):
            utc_instant(value)
        if (
            not self.coverage_start < self.coverage_end <= self.captured_at
            or len(set(self.available_columns)) != len(self.available_columns)
            or not {"transaction_id", "event_time"} <= set(self.available_columns)
            or self.model_versions != tuple(sorted(set(self.model_versions)))
        ):
            raise ValueError("Manifest intervals, columns and model versions must be canonical")
        return self


class BNPLSnapshot(Contract):
    manifest: BNPLManifest
    rows: Annotated[tuple[BNPLTransaction, ...], Field(max_length=10_000, repr=False)]

    @model_validator(mode="after")
    def verified_snapshot(self) -> Self:
        manifest = self.manifest
        source = BNPLSnapshotSource(
            tenant_id=manifest.tenant_id,
            snapshot_id=manifest.snapshot_id,
            captured_at=manifest.captured_at,
            coverage_start=manifest.coverage_start,
            coverage_end=manifest.coverage_end,
            available_columns=manifest.available_columns,
            rows=self.rows,
        )
        if (
            self.rows != source.rows
            or manifest.available_columns != source.available_columns
            or manifest.row_count != len(self.rows)
            or manifest.model_versions
            != tuple(
                sorted({row.model_version for row in self.rows if row.model_version is not None})
            )
            or manifest.data_checksum != bnpl_digest([r.model_dump(mode="json") for r in self.rows])
            or manifest.manifest_checksum
            != bnpl_digest(manifest.model_dump(mode="json", exclude={"manifest_checksum"}))
        ):
            raise ValueError("Snapshot data, manifest, order and checksums must agree")
        return self


class BNPLFixture(Contract):
    version: Literal["bnpl-synthetic-v1"]
    snapshots: Annotated[tuple[BNPLSnapshotSource, ...], Field(min_length=1, max_length=64)]

    @model_validator(mode="after")
    def unique_snapshot_keys(self) -> Self:
        if len({(s.tenant_id, s.snapshot_id) for s in self.snapshots}) != len(self.snapshots):
            raise ValueError("Snapshot keys are immutable and cannot be overwritten")
        return self


class BNPLManifestArgs(Contract):
    snapshot_id: MCPName


class BNPLQueryArgs(BNPLManifestArgs):
    start: BNPLTimestamp
    end: BNPLTimestamp

    @model_validator(mode="after")
    def ordered_calendar_range(self) -> Self:
        if utc_instant(self.end) <= utc_instant(self.start):
            raise ValueError("The query interval must be nonempty and ordered")
        return self


class BNPLSummaryArgs(BNPLQueryArgs):
    group_by: BNPLGroupBy


class BNPLFlaggedArgs(BNPLQueryArgs):
    limit: Annotated[int, Field(strict=True, ge=1, le=1000)]
    columns: Annotated[tuple[BNPLColumn, ...], Field(min_length=1, max_length=9)]

    @model_validator(mode="after")
    def unique_columns(self) -> Self:
        if len(set(self.columns)) != len(self.columns):
            raise ValueError("Projection columns must be unique")
        return self


class BNPLProvenance(Contract):
    tenant_id: Identifier
    snapshot_id: MCPName
    schema_version: Literal["bnpl-synthetic-v1"] = "bnpl-synthetic-v1"
    manifest_version: Literal["v1"] = "v1"
    data_checksum: SHA256
    manifest_checksum: SHA256
    model_versions: Annotated[tuple[MCPName, ...], Field(max_length=64)]


class BNPLManifestResult(Contract):
    manifest: BNPLManifest
    limits: BNPLLimits


class BNPLSummaryGroup(Contract):
    group: Annotated[str, Field(strict=True, min_length=1, max_length=10)]
    currency: BNPLCurrency
    transaction_count: NonNegativeInt
    amount_minor: NonNegativeInt
    flagged_count: NonNegativeInt
    flagged_amount_minor: NonNegativeInt

    @model_validator(mode="after")
    def consistent_totals(self) -> Self:
        if (
            self.flagged_count > self.transaction_count
            or self.flagged_amount_minor > self.amount_minor
            or (self.flagged_count == 0 and self.flagged_amount_minor != 0)
        ):
            raise ValueError("Flagged totals cannot exceed the full group")
        return self


class BNPLQueryResult(Contract):
    provenance: BNPLProvenance
    start: BNPLTimestamp
    end: BNPLTimestamp
    status: BNPLStatus
    missing_fields: tuple[BNPLColumn, ...] = ()

    @model_validator(mode="after")
    def consistent_range(self) -> Self:
        if utc_instant(self.start) >= utc_instant(self.end):
            raise ValueError("Result range must be nonempty and ordered")
        if len(set(self.missing_fields)) != len(self.missing_fields):
            raise ValueError("Missing fields must be unique")
        return self


class BNPLSummaryResult(BNPLQueryResult):
    group_by: BNPLGroupBy
    matched_rows: NonNegativeInt
    groups: Annotated[tuple[BNPLSummaryGroup, ...], Field(max_length=1000)]

    @model_validator(mode="after")
    def unavailable_has_no_numbers(self) -> Self:
        if self.status == "unavailable":
            if not self.missing_fields or self.groups:
                raise ValueError("Unavailable summary cannot supply numeric groups")
        elif self.status != "complete" or self.missing_fields:
            raise ValueError("Summary is complete or unavailable, never silently truncated")
        elif (
            sum(group.transaction_count for group in self.groups) != self.matched_rows
            or len({(g.group, g.currency) for g in self.groups}) != len(self.groups)
            or any(g.group != g.currency for g in self.groups)
            and self.group_by == "currency"
        ):
            raise ValueError("Complete group counts and keys must match the query")
        return self


class BNPLFlaggedResult(BNPLQueryResult):
    columns: Annotated[tuple[BNPLColumn, ...], Field(min_length=1, max_length=9)]
    matched_rows: NonNegativeInt
    flagged_rows: NonNegativeInt | None
    returned_rows: NonNegativeInt
    rows: Annotated[
        tuple[dict[BNPLColumn, StrictStr | StrictInt | None], ...],
        Field(max_length=1000, repr=False),
    ]
    truncated: StrictBool

    @model_validator(mode="after")
    def explicit_completeness(self) -> Self:
        if len(self.columns) != len(set(self.columns)) or self.returned_rows != len(self.rows):
            raise ValueError("Returned rows and unique projection must agree")
        if any(set(row) != set(self.columns) for row in self.rows):
            raise ValueError("Every row must contain exactly the requested columns")
        for row in self.rows:
            for column, value in row.items():
                if value is None:
                    raise ValueError("Unknown projected values require an unavailable result")
                _COLUMN_VALIDATORS[column].validate_python(value)
                if column in {"event_time", "prediction_time"}:
                    if not isinstance(value, str):
                        raise ValueError("Timestamp cells require canonical UTC strings")
                    utc_instant(value)
            event, prediction = row.get("event_time"), row.get("prediction_time")
            if isinstance(event, str) and isinstance(prediction, str) and prediction < event:
                raise ValueError("Projected prediction time cannot precede its event")
        if self.status == "unavailable":
            if (
                not self.missing_fields
                or self.rows
                or self.truncated
                or self.flagged_rows is not None
            ):
                raise ValueError("Unavailable results cannot invent rows or flagged counts")
        elif (
            self.missing_fields
            or self.flagged_rows is None
            or not self.returned_rows <= self.flagged_rows <= self.matched_rows
            or self.truncated != (self.returned_rows < self.flagged_rows)
            or self.status != ("partial" if self.truncated else "complete")
        ):
            raise ValueError("Partial/truncated counts must agree")
        return self
