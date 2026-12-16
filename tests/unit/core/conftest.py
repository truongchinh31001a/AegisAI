from decimal import Decimal

import pytest

from aegis.core.contracts import (
    Artifact,
    Budget,
    Contract,
    Evidence,
    Principal,
    TaskRequest,
    ToolCall,
    ToolResult,
    Usage,
)


@pytest.fixture
def contract_payloads() -> dict[type[Contract], dict[str, object]]:
    """Synthetic section 0.6 envelopes; no credentials or real BNPL data."""
    return {
        Budget: {"max_cost_usd": "0.25"},
        Usage: {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
        Principal: {
            "user_id": "analyst-1",
            "tenant_id": "tenant-a",
            "roles": ["analyst"],
            "scopes": ["policy:read", "bnpl:read"],
            "policy_version": "policy-v1",
        },
        TaskRequest: {
            "task_id": "task-1",
            "user_id": "analyst-1",
            "tenant_id": "tenant-a",
            "task_type": "risk_report",
            "input": {"query": "Summarize synthetic Q3 data", "limit": 10},
            "budget": {"max_cost_usd": Decimal("0.25")},
            "snapshot_id": "synthetic-s1",
        },
        Evidence: {
            "id": "evidence-1",
            "source_type": "document",
            "source_ref": "policy://synthetic/v1/chunk-1",
            "version": "v1",
            "checksum": "a" * 64,
        },
        ToolCall: {
            "call_id": "call-1",
            "tool_name": "get_risk_summary",
            "arguments": {"snapshot_id": "synthetic-s1", "groups": ["month"]},
            "idempotency_key": "task-1-operation-1",
        },
        ToolResult: {
            "status": "success",
            "data_ref": "workspace://tenant-a/task-1/summary.json",
            "evidence_refs": ["evidence-1"],
            "usage": {"tool_calls": 1},
        },
        Artifact: {
            "id": "artifact-1",
            "tenant_id": "tenant-a",
            "task_id": "task-1",
            "path_ref": "workspace://tenant-a/task-1/report.pdf",
            "mime_type": "application/pdf",
            "checksum": "b" * 64,
        },
    }
