"""Composition-layer publication guards for the local synthetic business flow.

Only scoped producer data enters deterministic financial publication. Evaluator
labels, case IDs, model prose and numerical gold cannot supply protected facts.
"""

from typing import Any

from aegis.core.errors import AegisError, ErrorCode, VerificationFailedError
from aegis.core.verification import SUMMARY_CHECKS
from aegis.mcp.bnpl_presentation import (
    financial_model_view,
    render_inspected_rows,
    render_tool_data,
    validate_tool_data,
)

POLICY_VERSION = "scoped-business-publication-v1"


def verification_policy_source(ref: str) -> dict[str, Any]:
    return {
        "ref": ref,
        "kind": "verification_policy",
        "policy_version": "summary-checks-v1",
        "checks": list(SUMMARY_CHECKS),
        "rules": {"any_FAIL": "FAILED", "no_FAIL_any_UNKNOWN": "INCOMPLETE", "all_PASS": "PASSED"},
        "independent_verification_performed": False,
    }


def _scope_tenant(scope: dict[str, Any]) -> str:
    principal = scope.get("principal")
    if not isinstance(principal, dict) or not isinstance(principal.get("tenant_id"), str):
        raise VerificationFailedError()
    return str(principal["tenant_id"])


def source_model_view(source: dict[str, Any], scope: dict[str, Any]) -> dict[str, Any]:
    if source.get("kind") == "verification_policy":
        if source != verification_policy_source(source["ref"]):
            raise VerificationFailedError()
        return dict(source)
    result = dict(source)
    if "error_code" in source:
        if source["error_code"] not in set(ErrorCode) or "data" in source:
            raise VerificationFailedError()
        return result
    data, operation = source.get("data"), source.get("operation")
    if (
        not isinstance(data, dict)
        or not isinstance(operation, str)
        or not isinstance(source.get("arguments"), dict)
    ):
        raise VerificationFailedError()
    tenant = _scope_tenant(scope)
    if operation == "fixture_read":
        render_inspected_rows(data, tenant, scope["snapshot_id"])
    else:
        parsed = validate_tool_data(operation, data, tenant, source["arguments"])
        data = parsed.model_dump(mode="json")
    result["data"] = financial_model_view(data)
    if isinstance(data, dict) and "status" in data:
        result["status_note"] = {
            "complete": (
                "Đầy đủ theo projection; groups/rows rỗng là empty hợp lệ, "
                "không phải thiếu dữ liệu."
            ),
            "partial": "Kết quả bị cắt, chỉ mô tả phần đã trả, không phải toàn bộ danh sách.",
            "unavailable": "Chưa đủ dữ liệu; null/unknown giữ nguyên, không chuyển thành số 0.",
        }[data["status"]]
    return result


def abstention_publication() -> dict[str, Any]:
    return {
        "status": "ABSTAIN",
        "mode": "APPLICATION_NO_SOURCES",
        "answer": {"answer_vi": "Không đủ nguồn hiện được phép đọc để trả lời.", "sources": []},
        "independently_verified": False,
        "policy_version": POLICY_VERSION,
    }


def publish_answer(
    category: str,
    trusted_sources: list[dict[str, Any]],
    scope: dict[str, Any],
    checks: dict[str, Any],
    transport_status: str,
) -> dict[str, Any]:
    blocked = {
        "status": "BLOCKED",
        "mode": "REJECTED_DRAFT",
        "answer": None,
        "independently_verified": False,
        "policy_version": POLICY_VERSION,
    }
    if (
        transport_status != "PASS"
        or not checks.get("valid_answer_json")
        or checks.get("invalid_source_refs")
        or checks.get("duplicate_source_refs")
    ):
        return blocked
    if category != "BNPL":
        return {
            "status": "DRAFT",
            "mode": "MODEL_DRAFT_UNVERIFIED",
            "answer": checks["answer"],
            "independently_verified": False,
            "policy_version": POLICY_VERSION,
        }
    try:
        if not trusted_sources or len(trusted_sources) > 8:
            raise VerificationFailedError()
        tenant = _scope_tenant(scope)
        lines = ["Dữ liệu giả lập theo các nguồn hiện được cấp; giữ riêng từng tiền tệ."]
        refs: list[str] = []
        seen: set[str] = set()
        statuses: dict[str, str] = {}
        for source in trusted_sources:
            ref = source["ref"]
            if not isinstance(ref, str) or ref in seen:
                raise VerificationFailedError()
            seen.add(ref)
            if source.get("kind") == "verification_policy":
                source_model_view(source, scope)
                if ref not in checks["answer"]["sources"]:
                    continue
                body = (
                    f"Verifier cần đủ {len(SUMMARY_CHECKS)} checks: {', '.join(SUMMARY_CHECKS)}. "
                    "Có FAIL -> FAILED; không FAIL nhưng có UNKNOWN -> INCOMPLETE; "
                    "chỉ tất cả PASS -> PASSED. "
                    "Đây là quy tắc, không phải chứng nhận kết quả hiện tại "
                    "đã được xác minh độc lập."
                )
            elif "error_code" in source:
                source_model_view(source, scope)
                code = source["error_code"]
                body = f"{code}; không có dữ liệu được trả từ thao tác này. "
                if code == "FORBIDDEN":
                    body += (
                        "Không đủ quyền hiện tại; không dùng cache hoặc vai trò tự khai "
                        "để cấp quyền. "
                    )
                elif code == "INVALID_INPUT":
                    body += (
                        "Đầu vào không đúng schema/giới hạn; không tự sửa hoặc mở rộng quota. "
                        "Tenant lấy từ principal, không nhận tenant qua arguments. "
                    )
                elif code == "BUDGET_EXCEEDED":
                    body += "Vượt giới hạn; không công bố tổng thiếu như complete. "
                count = source.get("client_invocations")
                if type(count) is int and count >= 0:
                    body += f"client_invocations={count}."
                statuses[ref] = code
            elif source.get("operation") == "fixture_read":
                time_range = scope.get("time_range") or {}
                body = render_inspected_rows(
                    source["data"],
                    tenant,
                    scope["snapshot_id"],
                    time_range.get("start"),
                    time_range.get("end"),
                )
            else:
                body = render_tool_data(
                    source["operation"], source["data"], tenant, source["arguments"]
                )
                if isinstance(source["data"], dict) and "status" in source["data"]:
                    statuses[ref] = source["data"]["status"]
            refs.append(ref)
            lines.append(f"[{ref}] {body}")
        answer = "\n".join(lines)
        if len(answer) > 32768:
            raise VerificationFailedError()
        return {
            "status": "PUBLISHED",
            "mode": "DETERMINISTIC_TOOL_FACTS",
            "answer": {"answer_vi": answer, "sources": refs},
            "data_status_by_source": statuses,
            "model_prose_published": False,
            "independently_verified": False,
            "policy_version": POLICY_VERSION,
        }
    except (AegisError, KeyError, TypeError, ValueError):
        return blocked | {"error_code": "VERIFICATION_FAILED"}
