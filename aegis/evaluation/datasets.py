"""Dataset/oracle validation independent of the retrieval implementation."""

import hashlib
import unicodedata

from aegis.core.contracts import Contract, validate_contract
from aegis.core.errors import InvalidInputError
from aegis.core.evaluation import RetrievalCase, RetrievalDataset
from aegis.core.json import canonical_json
from aegis.core.rag import Citation, ReadGrants


def content_hash(value: Contract) -> str:
    return hashlib.sha256(canonical_json(value.model_dump(mode="json")).encode()).hexdigest()


def authorized_citations(dataset: RetrievalDataset, case: RetrievalCase) -> frozenset[Citation]:
    """Independent metadata oracle, never a call to the system being evaluated."""
    if "rag:read" not in case.principal.scopes:
        return frozenset()
    snapshot = next(item for item in dataset.snapshots if item.snapshot_id == case.snapshot_id)
    grants = {item.fixture_id: item.grants for item in snapshot.grants}
    active: dict[str, list[str]] = {}
    documents = {item.fixture_id: item for item in dataset.documents}
    for identity in snapshot.documents:
        meta = documents[identity].metadata
        if (
            meta.tenant_id == case.principal.tenant_id
            and meta.effective_from <= case.as_of
            and (meta.effective_until is None or case.as_of < meta.effective_until)
        ):
            active.setdefault(meta.document_id, []).append(identity)
    permitted: set[Citation] = set()
    for group in active.values():
        if len(group) != 1:
            continue
        doc = documents[group[0]]
        access = grants.get(
            doc.fixture_id,
            ReadGrants(
                reader_roles=doc.metadata.reader_roles, reader_user_ids=doc.metadata.reader_user_ids
            ),
        )
        if case.principal.user_id in access.reader_user_ids or set(case.principal.roles) & set(
            access.reader_roles
        ):
            permitted.update(doc.citations)
    return frozenset(permitted)


def _query_key(query: str) -> str:
    return " ".join(unicodedata.normalize("NFC", query).casefold().split())


def validate_dataset(value: object) -> RetrievalDataset:
    dataset = validate_contract(RetrievalDataset, value).model_copy(deep=True)
    documents = {doc.fixture_id: doc for doc in dataset.documents}
    snapshots = {item.snapshot_id: item for item in dataset.snapshots}
    if (
        len(documents) != len(dataset.documents)
        or len(snapshots) != len(dataset.snapshots)
        or len({case.case_id for case in dataset.cases}) != len(dataset.cases)
    ):
        raise InvalidInputError()
    identities = [
        (doc.metadata.tenant_id, doc.metadata.document_id, doc.metadata.version)
        for doc in dataset.documents
    ]
    if len(set(identities)) != len(identities):
        raise InvalidInputError()
    known = {ref for doc in dataset.documents for ref in doc.citations}
    if len(known) != sum(len(doc.citations) for doc in dataset.documents):
        raise InvalidInputError()
    snapshot_keys: dict[str, str] = {}
    for snap in dataset.snapshots:
        overrides = {item.fixture_id: item.grants for item in snap.grants}
        if (
            len(set(snap.documents)) != len(snap.documents)
            or not set(snap.documents) <= documents.keys()
            or len(overrides) != len(snap.grants)
            or not overrides.keys() <= set(snap.documents)
        ):
            raise InvalidInputError()
        effective_grants = []
        for identity in snap.documents:
            doc = documents[identity]
            access = overrides.get(
                identity,
                ReadGrants(
                    reader_roles=doc.metadata.reader_roles,
                    reader_user_ids=doc.metadata.reader_user_ids,
                ),
            )
            effective_grants.append((doc.fingerprint, access.model_dump(mode="json")))
        snapshot_keys[snap.snapshot_id] = canonical_json(
            sorted(effective_grants, key=lambda item: item[0])
        )
    families: dict[str, str] = {}
    queries: dict[str, str] = {}
    snapshot_splits: dict[str, str] = {}
    inputs: set[str] = set()
    for case in dataset.cases:
        if case.snapshot_id not in snapshots:
            raise InvalidInputError()
        if not set((*case.relevant, *case.forbidden)) <= known:
            raise InvalidInputError()
        allowed = authorized_citations(dataset, case)
        if not set(case.relevant) <= allowed or set(case.forbidden) & allowed:
            raise InvalidInputError()
        if ("rag:read" not in case.principal.scopes) != (case.expectation == "error"):
            raise InvalidInputError()
        query_key = _query_key(case.query)
        for groups, key in (
            (families, case.family),
            (queries, query_key),
            (snapshot_splits, snapshot_keys[case.snapshot_id]),
        ):
            if key in groups and groups[key] != case.split:
                raise InvalidInputError()
            groups[key] = case.split
        input_key = canonical_json(
            {
                "query": query_key,
                "principal": case.principal.model_dump(mode="json"),
                "as_of": case.as_of.isoformat(),
                "snapshot": snapshot_keys[case.snapshot_id],
            }
        )
        if input_key in inputs:
            raise InvalidInputError()
        inputs.add(input_key)
    return dataset
