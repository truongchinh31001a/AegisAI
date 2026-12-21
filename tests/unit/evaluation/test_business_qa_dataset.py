"""Integrity of the evaluator-facing catalog, not a new business-answer grader."""

import ast
import json
import re
from collections import Counter
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker, ValidationError

from aegis.core.bnpl import BNPLLimits
from aegis.core.evaluation import RetrievalDataset
from apps.bnpl_smoke import load_bnpl_fixture

ROOT = Path(__file__).resolve().parents[3]
DATASET = ROOT / "evals/datasets/synthetic_business_qa_v1.json"
SCHEMA = ROOT / "evals/schemas/synthetic_business_qa_v1.schema.json"


@pytest.fixture
def business_qa() -> dict[str, Any]:
    return json.loads(DATASET.read_text(encoding="utf-8"))


def validator() -> Draft202012Validator:
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


def test_schema_counts_and_original_document_rows(business_qa: dict[str, Any]) -> None:
    validator().validate(business_qa)
    cases = business_qa["cases"]
    assert len({case["case_id"] for case in cases}) == len(cases) == 38
    counts = business_qa["declared_counts"]
    assert Counter(case["category"] for case in cases) == counts["by_category"]
    assert Counter(case["grading"]["support_level"] for case in cases) == counts["by_support_level"]
    assert sum(case["grading"]["full_question_automatic"] for case in cases) == 0
    assert sum(case["grading"]["manual_required"] for case in cases) == 38
    assert sum(case["rubric"]["max_score"] for case in cases) == 38

    document = (ROOT / business_qa["source_document"]).read_text(encoding="utf-8")
    rows = {}
    for line in document.splitlines():
        if re.match(r"^\| (POL|RAG|BNPL)-\d+", line):
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            rows[cells[0].split(" / ")[0]] = cells
    assert set(rows) == {case["case_id"] for case in cases}
    for case in cases:
        row = rows[case["case_id"]]
        assert case["question_vi"] == row[1]
        assert case["expected_answer"]["text_vi"] == row[2]
        assert case["rubric"]["pass_criteria_vi"] == [row[3]]


def test_retrieval_scope_and_gold_match_native_cases(
    business_qa: dict[str, Any], dataset: RetrievalDataset
) -> None:
    native = {case.case_id: case.model_dump(mode="json") for case in dataset.cases}
    rag = [case for case in business_qa["cases"] if case["category"] == "RAG"]
    assert {case["provenance"]["original_case_id"] for case in rag} == set(native)
    for case in rag:
        original = native[case["provenance"]["original_case_id"]]
        for key in ("principal", "snapshot_id", "as_of", "query"):
            assert case["input"][key] == original[key]
        for key in ("expectation", "relevant", "forbidden", "expected_error"):
            assert case["expected_answer"]["structured"][key] == original[key]
            assert key not in case["input"]
        component = case["grading"]["automated_components"][0]
        assert component["native_case_id"] == original["case_id"]
        assert component["reference_dataset"] == "evals/datasets/retrieval_smoke_v1.json"


def test_summary_gold_and_verifier_scope_match_independent_oracle(
    business_qa: dict[str, Any],
) -> None:
    oracle = json.loads((ROOT / "fixtures/bnpl/oracles_v1.json").read_text())
    cases = [
        case
        for case in business_qa["cases"]
        if case["grading"]["support_level"] == "summary_automatic"
    ]
    assert {case["case_id"] for case in cases} == {"BNPL-02", "BNPL-07", "BNPL-09"}
    for case in cases:
        gold = case["expected_answer"]["structured"]
        original = oracle[gold["oracle_key"]]
        assert gold["matched_rows"] == original["matched_rows"]
        assert gold["groups"] == original["groups"]
        assert case["input"]["time_range"] == {**oracle["query"], "interval": "[start,end)"}
        if "flagged_ids" in gold:
            assert gold["flagged_ids"] == original["flagged_ids"]
        scope = case["input"]["verification_requirements"]
        assert gold["oracle_key"] == f"{scope['tenant_id']}_{scope['snapshot_id']}"
        assert scope["principal"]["tenant_id"] == scope["tenant_id"]
        assert scope["group_by"] == "currency"
        assert "verification:read" in scope["principal"]["scopes"]
        assert scope["explicit_current_reference_grant_required"]


def test_bnpl_missing_partial_and_empty_are_distinct(business_qa: dict[str, Any]) -> None:
    cases = {case["case_id"]: case for case in business_qa["cases"]}
    gold = {key: value["expected_answer"]["structured"] for key, value in cases.items()}
    assert gold["BNPL-04"]["status"] == "partial"
    assert gold["BNPL-04"]["truncated"] is True
    assert gold["BNPL-04"]["returned_rows"] < gold["BNPL-04"]["flagged_rows"]
    source = {(s.tenant_id, s.snapshot_id): s for s in load_bnpl_fixture().snapshots}
    assert "amount_minor" not in source["A", "S3"].available_columns
    assert gold["BNPL-11"]["status"] == "unavailable"
    assert gold["BNPL-11"]["missing_fields"] == ["amount_minor"]
    assert gold["BNPL-12"]["default_projection"]["flagged_rows"] is None
    assert gold["BNPL-12"]["id_only_projection"]["rows"] == [
        {"transaction_id": source["A", "S3"].rows[0].transaction_id}
    ]
    assert source["A", "S4"].rows[0].predicted_label is None
    assert gold["BNPL-13"]["summary"]["missing_fields"] == ["predicted_label"]
    assert gold["BNPL-13"]["id_only_list"]["flagged_rows"] is None
    assert gold["BNPL-14"]["flagged_list"]["status"] == "complete"
    assert gold["BNPL-14"]["flagged_list"]["flagged_rows"] == 0
    for identity in ("BNPL-04", "BNPL-10", "BNPL-11", "BNPL-12", "BNPL-13", "BNPL-19"):
        assert cases[identity]["grading"]["support_level"] == "manual_only"
        assert cases[identity]["grading"]["automated_components"] == []
        assert cases[identity]["grading"]["regression_test_node_ids"]


def test_limits_and_source_references_are_explicit(business_qa: dict[str, Any]) -> None:
    profiles = {
        profile["profile_id"]: profile["rules"] for profile in business_qa["data_limit_profiles"]
    }
    assert len(profiles) == 4
    assert profiles["bnpl_read_only"]["default_limits"] == BNPLLimits().model_dump()
    policy = profiles["synthetic_only"]
    assert policy["synthetic_only"] and policy["current_authorization_required"]
    for key in (
        "external_network_allowed",
        "production_data_allowed",
        "real_pii_allowed",
        "secrets_allowed",
        "oracle_to_evaluated_system_allowed",
        "tenant_namespace_join_allowed",
    ):
        assert policy[key] is False
    sources = {source["source_id"]: source for source in business_qa["sources"]}
    assert len(sources) == 7
    assert sources["bnpl_oracle"]["purpose"] == "evaluator_only"
    for source in sources.values():
        assert (ROOT / source["path"]).is_file()
    for case in business_qa["cases"]:
        assert set(case["data_limits"]["source_ids"]) <= sources.keys()
        assert set(case["data_limits"]["profile_ids"]) <= profiles.keys()
        assert "synthetic_only" in case["data_limits"]["profile_ids"]
        expected_profile = {
            "POL": "policy_reading",
            "RAG": "rag_retrieval",
            "BNPL": "bnpl_read_only",
        }[case["category"]]
        assert expected_profile in case["data_limits"]["profile_ids"]
        for node_id in case["grading"]["regression_test_node_ids"]:
            path, symbol = node_id.split("::")
            module = ast.parse((ROOT / path).read_text(encoding="utf-8"))
            assert symbol in {
                node.name
                for node in module.body
                if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
            }
        for component in case["grading"]["automated_components"]:
            assert (ROOT / component["reference_dataset"]).is_file()


@pytest.mark.parametrize(
    "path,value",
    [
        (("synthetic",), False),
        (("split",), "held_out"),
        (("execution", "direct_dataset_runner_available"), True),
        (("execution", "scored_run_included"), True),
        (("cases", 0, "question_vi"), ""),
        (("cases", 0, "expected_answer", "evaluator_only"), False),
        (("cases", 0, "rubric", "max_score"), 2),
        (("cases", 0, "grading", "full_question_automatic"), True),
        (("cases", 0, "grading", "manual_required"), False),
        (("cases", 0, "grading", "support_level"), "summary_automatic"),
        (("cases", 0, "data_limits", "profile_ids"), ["synthetic_only", "unknown"]),
        (("cases", 0, "data_limits", "source_ids"), ["production_database"]),
        (("cases", 3, "grading", "automated_components"), []),
        (("cases", 3, "provenance", "original_case_id"), None),
    ],
)
def test_schema_rejects_unsupported_capabilities_and_incomplete_records(
    business_qa: dict[str, Any], path: tuple[str | int, ...], value: object
) -> None:
    changed = deepcopy(business_qa)
    target = changed
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(ValidationError):
        validator().validate(changed)


def test_schema_rejects_missing_case_and_unknown_fields(business_qa: dict[str, Any]) -> None:
    changed = deepcopy(business_qa)
    changed["cases"].pop()
    with pytest.raises(ValidationError):
        validator().validate(changed)
    changed = deepcopy(business_qa)
    changed["cases"][0]["rubric"]["auto_pass"] = True
    with pytest.raises(ValidationError):
        validator().validate(changed)
