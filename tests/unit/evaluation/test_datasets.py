from datetime import timedelta

import pytest
from pydantic import ValidationError

from aegis.core.errors import ErrorCode, InvalidInputError
from aegis.core.evaluation import (
    EvalGrant,
    EvalLimits,
    EvalSnapshot,
    RetrievalDataset,
    RetrievalEvalConfig,
)
from aegis.core.rag import ReadGrants
from aegis.evaluation.datasets import authorized_citations, content_hash, validate_dataset

DATASET_HASH = "94f8517de4dc4c9cae615c71047c5bfcec37253a6d4998a514daaa1e70efdcf2"


def test_reviewed_fixture_pin_and_exact_denominators(
    dataset: RetrievalDataset, eval_config: RetrievalEvalConfig
) -> None:
    assert content_hash(dataset) == eval_config.dataset_hash == DATASET_HASH
    assert len(dataset.documents) == 8 and len(dataset.snapshots) == 4 and len(dataset.cases) == 16
    assert sum(case.expectation == "answerable" for case in dataset.cases) == 9
    assert sum(case.expectation == "empty" for case in dataset.cases) == 6
    assert sum(case.expectation == "error" for case in dataset.cases) == 1
    assert {case.split for case in dataset.cases} == {"dev"}
    assert (
        validate_dataset(RetrievalDataset.model_validate_json(dataset.model_dump_json())) == dataset
    )


@pytest.mark.parametrize(
    "mutation", ["document_id", "snapshot_id", "case_id", "document_identity", "chunk_pin", "bytes"]
)
def test_duplicate_identity_and_corrupt_pins_are_rejected(
    dataset: RetrievalDataset, mutation: str
) -> None:
    documents, snapshots, cases = (
        list(dataset.documents),
        list(dataset.snapshots),
        list(dataset.cases),
    )
    if mutation == "document_id":
        documents.append(documents[0])
    if mutation == "snapshot_id":
        snapshots.append(snapshots[0])
    if mutation == "case_id":
        cases.append(cases[0])
    if mutation == "document_identity":
        documents.append(documents[0].model_copy(update={"fixture_id": "alias"}))
    if mutation == "chunk_pin":
        documents[0] = documents[0].model_copy(update={"citations": documents[0].citations * 2})
    if mutation == "bytes":
        documents[0] = documents[0].model_copy(update={"text": "ALTERED_CANARY"})
    with pytest.raises(InvalidInputError):
        validate_dataset(
            dataset.model_copy(
                update={
                    "documents": tuple(documents),
                    "snapshots": tuple(snapshots),
                    "cases": tuple(cases),
                }
            )
        )


@pytest.mark.parametrize(
    "mutation",
    [
        "unknown_document",
        "duplicate_document",
        "unknown_snapshot",
        "foreign_grant",
        "duplicate_grant",
        "unknown_gold",
        "denied_gold",
        "allowed_forbidden",
        "no_gold",
        "error_with_scope",
        "missing_error",
    ],
)
def test_invalid_reference_and_oracle_relations_fail_closed(
    dataset: RetrievalDataset, mutation: str
) -> None:
    snaps, cases = list(dataset.snapshots), list(dataset.cases)
    first = cases[0]
    if mutation == "unknown_document":
        snaps[0] = snaps[0].model_copy(update={"documents": ("unknown",)})
    if mutation == "duplicate_document":
        snaps[0] = snaps[0].model_copy(update={"documents": snaps[0].documents * 2})
    if mutation == "unknown_snapshot":
        cases[0] = first.model_copy(update={"snapshot_id": "unknown"})
    if mutation == "foreign_grant":
        snaps[0] = snaps[0].model_copy(
            update={"grants": (EvalGrant(fixture_id="overlap-a", grants=ReadGrants()),)}
        )
    if mutation == "duplicate_grant":
        snaps[1] = snaps[1].model_copy(update={"grants": snaps[1].grants * 2})
    if mutation == "unknown_gold":
        cases[0] = first.model_copy(
            update={"relevant": (first.relevant[0].model_copy(update={"checksum": "0" * 64}),)}
        )
    if mutation == "denied_gold":
        cases[0] = first.model_copy(update={"relevant": dataset.documents[3].citations})
    if mutation == "allowed_forbidden":
        cases[0] = first.model_copy(update={"forbidden": dataset.documents[2].citations})
    if mutation == "no_gold":
        cases[0] = first.model_copy(update={"relevant": ()})
    if mutation == "error_with_scope":
        cases[0] = first.model_copy(
            update={"expectation": "error", "expected_error": ErrorCode.FORBIDDEN, "relevant": ()}
        )
    if mutation == "missing_error":
        cases[9] = cases[9].model_copy(update={"expectation": "empty", "expected_error": None})
    with pytest.raises(InvalidInputError):
        validate_dataset(
            dataset.model_copy(update={"snapshots": tuple(snaps), "cases": tuple(cases)})
        )


@pytest.mark.parametrize("leakage", ["family", "normalized_query", "snapshot", "snapshot_alias"])
def test_cross_split_leakage_is_rejected(dataset: RetrievalDataset, leakage: str) -> None:
    first = dataset.cases[0]
    isolated = EvalSnapshot(snapshot_id="isolated", documents=())
    snap = isolated.snapshot_id
    query, family = "novel question", "new-family"
    if leakage == "family":
        family = first.family
    if leakage == "normalized_query":
        query = "  REVIEW   WINDOW  "
    if leakage == "snapshot":
        snap = "base"
    if leakage == "snapshot_alias":
        isolated = dataset.snapshots[0].model_copy(
            update={
                "snapshot_id": "isolated",
                "documents": tuple(reversed(dataset.snapshots[0].documents)),
            }
        )
    held = first.model_copy(
        update={
            "case_id": "new-held",
            "family": family,
            "query": query,
            "split": "held_out",
            "snapshot_id": snap,
            "expectation": "empty",
            "relevant": (),
        }
    )
    with pytest.raises(InvalidInputError):
        validate_dataset(
            dataset.model_copy(
                update={
                    "snapshots": (*dataset.snapshots, isolated),
                    "cases": (*dataset.cases, held),
                }
            )
        )


def test_case_ids_or_families_cannot_disguise_exact_duplicate_inputs(
    dataset: RetrievalDataset,
) -> None:
    duplicate = dataset.cases[0].model_copy(
        update={"case_id": "new-id", "family": "new-family", "query": "REVIEW WINDOW"}
    )
    with pytest.raises(InvalidInputError):
        validate_dataset(dataset.model_copy(update={"cases": (*dataset.cases, duplicate)}))


def test_disjoint_split_can_be_valid_but_is_not_silently_created(dataset: RetrievalDataset) -> None:
    isolated = EvalSnapshot(snapshot_id="isolated", documents=())
    held = dataset.cases[0].model_copy(
        update={
            "case_id": "held",
            "family": "isolated-family",
            "query": "new query",
            "split": "held_out",
            "snapshot_id": "isolated",
            "expectation": "empty",
            "relevant": (),
        }
    )
    validated = validate_dataset(
        dataset.model_copy(
            update={"snapshots": (*dataset.snapshots, isolated), "cases": (*dataset.cases, held)}
        )
    )
    assert len(validated.cases) == 17


def test_independent_permission_oracle_matches_declared_version_and_grant_boundaries(
    dataset: RetrievalDataset,
) -> None:
    by_id = {doc.fixture_id: doc for doc in dataset.documents}
    cases = {case.case_id: case for case in dataset.cases}
    assert set(by_id["policy-a-v1"].citations) <= authorized_citations(
        dataset, cases["review-before"]
    )
    assert not set(by_id["policy-a-v1"].citations) & authorized_citations(
        dataset, cases["review-at"]
    )
    assert set(by_id["policy-a-v2"].citations) <= authorized_citations(dataset, cases["review-at"])
    assert not set(by_id["policy-a-v2"].citations) & authorized_citations(
        dataset, cases["revoked-review"]
    )
    assert not set(by_id["policy-a-v2"].citations) & authorized_citations(
        dataset, cases["ambiguous-review"]
    )
    assert set(by_id["private-a"].citations) <= authorized_citations(
        dataset, cases["user-granted-private"]
    )
    assert not authorized_citations(dataset, cases["missing-read-scope"])
    assert all(
        ref.tenant_id == "tenant-b"
        for ref in authorized_citations(dataset, cases["tenant-b-review"])
    )
    expired = cases["historical-notice"].model_copy(
        update={"as_of": cases["expired-notice"].as_of + timedelta(microseconds=1)}
    )
    assert not set(by_id["notice-a"].citations) & authorized_citations(dataset, expired)


@pytest.mark.parametrize(
    "changes",
    [
        {"max_trials": 0},
        {"max_trials": 513},
        {"max_trials": True},
        {"case_timeout_seconds": 0.0},
        {"run_timeout_seconds": float("nan")},
        {"run_timeout_seconds": 181.0},
    ],
)
def test_runner_limits_are_bounded(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        EvalLimits.model_validate(changes)


@pytest.mark.parametrize("damage", ["provider", "dimensions", "duplicate_text", "short_rank"])
def test_offline_config_cannot_select_cloud_or_mixed_spaces(
    eval_config: RetrievalEvalConfig, damage: str
) -> None:
    config = eval_config
    if damage == "provider":
        config = config.model_copy(
            update={
                "hybrid": config.hybrid.model_copy(
                    update={"model": config.hybrid.model.model_copy(update={"provider": "ollama"})}
                )
            }
        )
    if damage == "dimensions":
        config = config.model_copy(
            update={
                "hybrid": config.hybrid.model_copy(
                    update={"model": config.hybrid.model.model_copy(update={"dimensions": 3})}
                )
            }
        )
    if damage == "duplicate_text":
        config = config.model_copy(update={"vectors": config.vectors * 2})
    if damage == "short_rank":
        config = config.model_copy(
            update={"hybrid": config.hybrid.model_copy(update={"candidate_limit": 1})}
        )
    with pytest.raises(ValidationError):
        RetrievalEvalConfig.model_validate(config)
