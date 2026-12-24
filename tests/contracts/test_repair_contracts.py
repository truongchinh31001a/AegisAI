"""Typed bounded repair configuration and candidate/report binding."""

import pytest
from pydantic import ValidationError

from aegis.core.repair import SummaryRepairConfig, SummaryRepairRequest
from apps.summary_repair_smoke import build_demo


@pytest.mark.parametrize(
    "field,value",
    [
        ("max_repairs", -1),
        ("max_repairs", 5),
        ("max_repairs", True),
        ("max_repairs", 1.0),
        ("max_candidate_chars", 0),
        ("max_candidate_chars", 131073),
        ("timeout_seconds", 0),
        ("timeout_seconds", 181),
        ("timeout_seconds", float("nan")),
    ],
)
def test_repair_config_rejects_unbounded_or_coerced_values(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        SummaryRepairConfig.model_validate({field: value})


@pytest.mark.parametrize("mutation", ["text", "scope", "pass", "incomplete"])
@pytest.mark.asyncio
async def test_only_exact_failed_candidate_is_a_repair_request(mutation: str) -> None:
    c = build_demo([])
    text = c.reference.expected.model_dump_json() if mutation == "pass" else "invalid-output"
    if mutation == "incomplete":
        data = c.reference.expected.model_dump(mode="json")
        data["summary"].update(status="unavailable", missing_fields=["amount_minor"], groups=[])
        from aegis.core.json import canonical_json

        text = canonical_json(data)
    report = await c.verifier.verify(c.reference.scope, text, c.principal)
    scope = c.reference.scope
    if mutation == "text":
        text += " "
    if mutation == "scope":
        scope = scope.model_copy(update={"task_id": "different"})
    with pytest.raises(ValidationError):
        SummaryRepairRequest(scope=scope, candidate=text, report=report)
