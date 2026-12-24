"""EVAL-03: fixed public conformance labels and declared split/input isolation."""

from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import pytest

from aegis.core.errors import InvalidInputError
from aegis.core.json import canonical_json, parse_json
from aegis.core.summary_evaluation import SummaryEvalDataset
from aegis.core.verification import verification_digest
from aegis.evaluation.summary_datasets import validate_summary_dataset
from apps.summary_eval import CONFIG_SHA256, DATASET_SHA256, load_inputs


def test_original_pins_explicit_counts_and_no_claimed_held_out() -> None:
    dataset, config = load_inputs()
    root = Path(__file__).resolve().parents[3]
    for kind, pin in (("datasets", DATASET_SHA256), ("configs", CONFIG_SHA256)):
        assert (
            sha256((root / "evals" / kind / "summary_smoke_v1.json").read_bytes()).hexdigest()
            == pin
        )
    assert (
        verification_digest(dataset)
        == config.dataset_hash
        == "1e51f07543cbd5c5580f61ba07f92d3163102a327ff13e2eba9b6a810c5778d1"
    )
    assert len(dataset.cases) == 16 and len(dataset.references) == 3
    assert {c.split for c in dataset.cases} == {"dev"}
    assert sum(c.oracle.status == "PASSED" for c in dataset.cases) == 3
    assert sum(c.oracle.status == "FAILED" for c in dataset.cases) == 10
    assert sum(c.oracle.status == "INCOMPLETE" for c in dataset.cases) == 1
    assert sum(c.oracle.error_code is not None for c in dataset.cases) == 2
    assert (
        validate_summary_dataset(SummaryEvalDataset.model_validate_json(dataset.model_dump_json()))
        == dataset
    )


@pytest.mark.parametrize(
    "change",
    [
        "case_id",
        "reference_id",
        "scope_alias",
        "unknown_reference",
        "foreign_scope",
        "unused",
        "oracle_principal",
        "oracle_tenant",
        "oracle_scope",
        "oracle_role",
        "ungranted_report",
        "allowed_denial",
    ],
)
def test_invalid_dataset_authority_and_identity_fail_before_trials(change: str) -> None:
    data = load_inputs()[0].model_dump(mode="json")
    if change == "case_id":
        data["cases"].append(deepcopy(data["cases"][0]))
    elif change in {"reference_id", "scope_alias", "unused"}:
        ref = deepcopy(data["references"][0])
        if change != "reference_id":
            ref["reference_id"] = "alias"
        if change == "unused":
            ref["reference"]["scope"]["task_id"] = "unused-task"
        data["references"].append(ref)
    elif change == "unknown_reference":
        data["cases"][0]["reference_id"] = "missing"
    elif change == "foreign_scope":
        data["cases"][0]["input"]["scope"]["task_id"] = "other"
    elif change == "oracle_principal":
        data["references"][0]["reference"]["principal_hash"] = "0" * 64
    elif change == "oracle_tenant":
        data["references"][0]["principal"]["tenant_id"] = "B"
    elif change == "oracle_scope":
        data["references"][0]["principal"]["scopes"] = []
    elif change == "oracle_role":
        data["references"][0]["principal"]["roles"] = ["viewer"]
    elif change == "ungranted_report":
        data["cases"][0]["input"]["principal"]["user_id"] = "other"
    else:
        data["cases"][0]["oracle"] = {"error_code": "FORBIDDEN"}
    with pytest.raises(InvalidInputError):
        validate_summary_dataset(data)


@pytest.mark.parametrize("change", ["raw", "json_format", "role_order", "task_alias"])
def test_duplicate_inputs_cannot_hide_behind_metadata_or_json_order(change: str) -> None:
    data = load_inputs()[0].model_dump(mode="json")
    duplicate = deepcopy(data["cases"][0])
    duplicate["case_id"] = "duplicate"
    if change == "json_format":
        duplicate["input"]["candidate"] = (
            "\n " + canonical_json(parse_json(duplicate["input"]["candidate"])) + " \n"
        )
    elif change == "role_order":
        duplicate["input"]["principal"]["scopes"].reverse()
    elif change == "task_alias":
        ref = deepcopy(data["references"][0])
        ref["reference_id"] = "alias"
        ref["reference"]["scope"]["task_id"] = "alias-task"
        data["references"].append(ref)
        duplicate["reference_id"] = "alias"
        duplicate["input"]["scope"] = ref["reference"]["scope"]
    data["cases"].append(duplicate)
    with pytest.raises(InvalidInputError):
        validate_summary_dataset(data)


def test_same_source_cannot_cross_split_even_with_new_task_and_case_names() -> None:
    data = load_inputs()[0].model_dump(mode="json")
    ref = deepcopy(data["references"][0])
    ref["reference_id"] = "new-alias"
    ref["reference"]["scope"]["task_id"] = "different-task"
    data["references"].append(ref)
    row = deepcopy(data["cases"][1])
    row.update(
        case_id="held-alias", family="different-family", split="held_out", reference_id="new-alias"
    )
    row["input"]["scope"] = ref["reference"]["scope"]
    data["cases"].append(row)
    with pytest.raises(InvalidInputError):
        validate_summary_dataset(data)


@pytest.mark.parametrize("family", ["WRONG-AMOUNT", "wrong-amount"])
def test_normalized_family_cannot_cross_split_with_other_snapshot(family: str) -> None:
    data = load_inputs()[0].model_dump(mode="json")
    # A/S2 is distinct content and moves in its entirety; the family alone leaks.
    row = next(c for c in data["cases"] if c["reference_id"] == "A-S2")
    row["family"] = family
    row["split"] = "held_out"
    with pytest.raises(InvalidInputError):
        validate_summary_dataset(data)


def test_isolated_different_source_can_form_a_structurally_valid_split() -> None:
    data = load_inputs()[0].model_dump(mode="json")
    next(c for c in data["cases"] if c["reference_id"] == "A-S2")["split"] = "held_out"
    validated = validate_summary_dataset(data)
    assert sum(c.split == "held_out" for c in validated.cases) == 1
    # This tests the guard; it does not create an unseen held-out fixture.
