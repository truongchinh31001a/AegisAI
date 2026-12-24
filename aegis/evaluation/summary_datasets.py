"""Independent structural validation and split-leakage guards for summary fixtures."""

import unicodedata

from aegis.core.contracts import validate_contract
from aegis.core.errors import ErrorCode, InvalidInputError
from aegis.core.json import canonical_json, parse_json
from aegis.core.summary_evaluation import SummaryEvalDataset
from aegis.core.verification import verification_digest, verification_principal_hash


def _normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


def _validated(value: object) -> SummaryEvalDataset:
    dataset = validate_contract(SummaryEvalDataset, value).model_copy(deep=True)
    references = {a.reference_id: a for a in dataset.references}
    if (
        len(references) != len(dataset.references)
        or len({c.case_id for c in dataset.cases}) != len(dataset.cases)
        or len({verification_digest(a.reference.scope) for a in dataset.references})
        != len(dataset.references)
    ):
        raise InvalidInputError()
    for configured in dataset.references:
        principal, reference = configured.principal, configured.reference
        if (
            verification_principal_hash(principal) != reference.principal_hash
            or principal.tenant_id != reference.scope.provenance.tenant_id
            or "verification:read" not in principal.scopes
            or not {"analyst", "admin"}.intersection(principal.roles)
        ):
            raise InvalidInputError()
    families: dict[str, str] = {}
    snapshots: dict[str, str] = {}
    inputs: set[str] = set()
    used: set[str] = set()
    for case in dataset.cases:
        authority = references.get(case.reference_id)
        if authority is None or case.input.scope != authority.reference.scope:
            raise InvalidInputError()
        used.add(case.reference_id)
        allowed = (
            verification_principal_hash(case.input.principal) == authority.reference.principal_hash
        )
        if (case.oracle.error_code == ErrorCode.FORBIDDEN) != (not allowed):
            raise InvalidInputError()
        # Scope aliases and renamed families cannot hide the same source content
        # across splits. This detects declared leakage, not semantic similarity.
        for registry, key in (
            (families, _normalized(case.family)),
            (snapshots, authority.reference.scope.provenance.data_checksum),
        ):
            if key in registry and registry[key] != case.split:
                raise InvalidInputError()
            registry[key] = case.split
        try:
            candidate = canonical_json(parse_json(case.input.candidate))
        except (ValueError, TypeError, RecursionError):
            candidate = unicodedata.normalize("NFC", case.input.candidate).strip()
        try:
            key = canonical_json(
                {
                    "candidate": candidate,
                    "principal": verification_principal_hash(case.input.principal),
                    "data": authority.reference.scope.provenance.data_checksum,
                    "query": authority.reference.scope.query.model_dump(
                        mode="json", exclude={"snapshot_id"}
                    ),
                }
            )
            key.encode("utf-8")
        except (ValueError, TypeError, UnicodeError):
            raise InvalidInputError() from None
        if key in inputs:
            raise InvalidInputError()
        inputs.add(key)
    if used != references.keys():
        raise InvalidInputError()
    return dataset


def validate_summary_dataset(value: object) -> SummaryEvalDataset:
    try:
        return _validated(value)
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise InvalidInputError() from None
