"""Deterministic views of scoped synthetic BNPL DTOs, not independent verification.

Callers still own authorization and point-of-use source checks. No model prose,
FX conversion or cross-currency amount aggregation enters this formatter.
"""

from typing import Any

from pydantic import ValidationError

from aegis.core.bnpl import (
    BNPLFlaggedResult,
    BNPLManifest,
    BNPLManifestResult,
    BNPLProvenance,
    BNPLSummaryResult,
    BNPLTransaction,
    utc_instant,
)
from aegis.core.errors import VerificationFailedError


def money_display(amount_minor: int | None, currency: str) -> str | None:
    if currency not in {"USD", "EUR"} or (
        amount_minor is not None and (type(amount_minor) is not int or amount_minor < 0)
    ):
        raise VerificationFailedError()
    if amount_minor is None:
        return None
    major, minor = divmod(amount_minor, 100)
    return f"{major}.{minor:02d} {currency}"


def validate_tool_data(
    operation: str,
    data: object,
    tenant: str,
    arguments: dict[str, Any],
) -> BNPLManifestResult | BNPLSummaryResult | BNPLFlaggedResult:
    result: BNPLManifestResult | BNPLSummaryResult | BNPLFlaggedResult
    identity: BNPLManifest | BNPLProvenance
    try:
        if not isinstance(data, dict) or not isinstance(arguments, dict):
            raise VerificationFailedError()
        if operation == "bnpl.get_data_manifest":
            result = BNPLManifestResult.model_validate(data)
            identity = result.manifest
        else:
            provenance = data.get("provenance")
            if (
                not isinstance(provenance, dict)
                or not set(BNPLProvenance.model_fields) <= provenance.keys()
            ):
                raise VerificationFailedError()
            if operation == "bnpl.get_risk_summary":
                result = BNPLSummaryResult.model_validate(data)
                if result.group_by != arguments.get("group_by"):
                    raise VerificationFailedError()
            elif operation == "bnpl.list_flagged_transactions":
                result = BNPLFlaggedResult.model_validate(data)
                if list(result.columns) != arguments.get("columns"):
                    raise VerificationFailedError()
                limit = arguments.get("limit")
                if type(limit) is not int or result.returned_rows > limit:
                    raise VerificationFailedError()
            else:
                raise VerificationFailedError()
            if result.start != arguments.get("start") or result.end != arguments.get("end"):
                raise VerificationFailedError()
            identity = result.provenance
        if identity.tenant_id != tenant or identity.snapshot_id != arguments.get("snapshot_id"):
            raise VerificationFailedError()
        return result
    except (ValidationError, TypeError, ValueError):
        raise VerificationFailedError() from None


def financial_model_view(data: dict[str, Any]) -> dict[str, Any]:
    """Convert major-unit displays once. Unknown currency keeps explicit minor units.

    The original DTO must already be validated and retained as evidence. This
    display projection is deliberately not accepted as a numerical DTO/oracle.
    """
    result: dict[str, Any] = {}
    for key, value in data.items():
        if key in {"data_checksum", "manifest_checksum"}:
            continue
        if key in {"amount_minor", "flagged_amount_minor"} and data.get("currency") in {
            "USD",
            "EUR",
        }:
            result[key.removesuffix("_minor") + "_display"] = money_display(value, data["currency"])
        elif isinstance(value, dict):
            result[key] = financial_model_view(value)
        elif isinstance(value, list):
            result[key] = [
                financial_model_view(row) if isinstance(row, dict) else row for row in value
            ]
        else:
            result[key] = value
    return result


def render_tool_data(
    operation: str,
    data: object,
    tenant: str,
    arguments: dict[str, Any],
) -> str:
    result = validate_tool_data(operation, data, tenant, arguments)
    identity = result.manifest if isinstance(result, BNPLManifestResult) else result.provenance
    prefix = f"Tenant {identity.tenant_id}, snapshot {identity.snapshot_id}. "
    if isinstance(result, BNPLManifestResult):
        manifest = result.manifest
        return (
            prefix + f"Manifest {manifest.manifest_version}, schema {manifest.schema_version}, "
            f"dataset {manifest.dataset_id}, {manifest.row_count} dòng snapshot "
            "(không phải số dòng kỳ truy vấn). "
            f"Model: {', '.join(manifest.model_versions)}; đơn vị {manifest.amount_unit}. "
            f"Nhãn {manifest.label_semantics}, horizon {manifest.prediction_horizon}: "
            "không suy ra rủi ro tín dụng thật."
        )
    prefix += (
        f"[{result.start}, {result.end}), status={result.status}; "
        f"matched_rows={result.matched_rows}. "
    )
    if result.status == "unavailable":
        extra = (
            "groups=[]" if isinstance(result, BNPLSummaryResult) else "rows=[], flagged_rows=null"
        )
        return (
            prefix
            + f"Dữ liệu chưa khả dụng; missing_fields={','.join(result.missing_fields)}; "
            + f"{extra}. Không suy ra giá trị 0."
        )
    if isinstance(result, BNPLSummaryResult):
        if not result.groups:
            return (
                prefix
                + "groups=[]; khoảng hợp lệ không có giao dịch, không phải dữ liệu thiếu. "
                + "Không tự tạo nhóm tiền tệ."
            )
        lines = []
        for group in result.groups:
            lines.append(
                f"Nhóm {group.group}/{group.currency}: "
                f"transaction_count={group.transaction_count}; "
                f"tổng {money_display(group.amount_minor, group.currency)}; "
                f"flagged_count={group.flagged_count}; tổng flagged "
                f"{money_display(group.flagged_amount_minor, group.currency)}"
            )
        return prefix + "; ".join(lines) + ". Không cộng số tiền khác currency."
    lines = []
    for row in result.rows:
        cells = []
        for key, value in row.items():
            if key == "amount_minor":
                currency = row.get("currency")
                if type(value) is not int:
                    raise VerificationFailedError()
                cells.append(
                    f"amount={money_display(value, currency)}"
                    if isinstance(currency, str)
                    else f"amount_minor={value} (minor units, chưa được cung cấp currency)"
                )
            else:
                cells.append(f"{key}={value}")
        lines.append(", ".join(cells))
    caveat = (
        "Chỉ phần đã trả, không phải toàn bộ danh sách."
        if result.truncated
        else "Projection đầy đủ."
    )
    return (
        prefix + f"returned_rows={result.returned_rows}; flagged_rows={result.flagged_rows}; "
        f"truncated={str(result.truncated).lower()}; columns={','.join(result.columns)}. "
        + (" | ".join(lines) if lines else "rows=[]; không có flagged trong khoảng hợp lệ.")
        + " "
        + caveat
    )


def render_inspected_rows(
    data: object,
    tenant: str,
    snapshot: str,
    query_start: str | None = None,
    query_end: str | None = None,
) -> str:
    if (
        not isinstance(data, dict)
        or data.get("mode") != "authorized_synthetic_fixture_inspection_not_mcp_tool"
    ):
        raise VerificationFailedError()
    rows = data.get("rows")
    if not isinstance(rows, list) or len(rows) > 100:
        raise VerificationFailedError()
    lines = []
    if query_start is not None or query_end is not None:
        if query_start is None or query_end is None:
            raise VerificationFailedError()
        try:
            if utc_instant(query_start) >= utc_instant(query_end):
                raise VerificationFailedError()
        except ValueError:
            raise VerificationFailedError() from None
    for raw in rows:
        try:
            row = BNPLTransaction.model_validate(raw)
        except ValidationError:
            raise VerificationFailedError() from None
        if row.tenant_id != tenant or row.snapshot_id != snapshot:
            raise VerificationFailedError()
        amount = money_display(row.amount_minor, row.currency) if row.currency else None
        boundary = ""
        if query_start is not None and query_end is not None:
            if row.event_time < query_start:
                boundary = " Loại: event_time trước start."
            elif row.event_time >= query_end:
                boundary = " Loại: event_time tại/sau end exclusive."
            elif row.event_time == query_start:
                boundary = " Được tính: event_time đúng start inclusive."
            else:
                boundary = " Được tính: event_time trong kỳ."
        lines.append(
            f"{row.transaction_id}: event_time={row.event_time}; "
            f"amount={amount if amount is not None else 'chưa biết'}; "
            f"predicted_label={row.predicted_label}; prediction_score={row.prediction_score}. "
            "Flagged dựa trên predicted_label, không dựa ngưỡng score. "
            "Lọc kỳ theo event_time, start inclusive/end exclusive." + boundary
        )
    return " | ".join(lines) if lines else "Không có dòng được yêu cầu trong scope hiện được cấp."
