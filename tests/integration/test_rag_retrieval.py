import json
import subprocess
import sys
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import UTC, datetime, timedelta
from threading import Event

import pytest

from aegis.core.contracts import Principal, Role
from aegis.core.errors import ForbiddenError, InvalidInputError, VerificationFailedError
from aegis.core.rag import (
    Citation,
    DocumentMetadata,
    EvidenceChunk,
    IngestionConfig,
    IngestReceipt,
    PreparedDocument,
    ReadGrants,
)
from aegis.rag import DocumentIngestor, InMemoryDocumentStore
from aegis.rag.memory import _StoredVersion
from aegis.rag.retrieval import rank_documents

START = datetime(2026, 1, 1, tzinfo=UTC)
CUTOFF = datetime(2026, 6, 1, tzinfo=UTC)


def admin(tenant: str = "a") -> Principal:
    return Principal(
        user_id="admin",
        tenant_id=tenant,
        roles=(Role.ADMIN,),
        scopes=("rag:ingest", "rag:manage_acl"),
        policy_version="p1",
    )


def reader(
    tenant: str = "a", user: str = "viewer", roles: tuple[Role, ...] = (Role.VIEWER,)
) -> Principal:
    return Principal(
        user_id=user, tenant_id=tenant, roles=roles, scopes=("rag:read",), policy_version="p1"
    )


def ingest(
    store: InMemoryDocumentStore,
    identity: str = "policy",
    text: str = "alpha beta",
    **changes: object,
) -> tuple[IngestReceipt, DocumentMetadata]:
    metadata = DocumentMetadata.model_validate(
        {
            "tenant_id": "a",
            "document_id": identity,
            "version": "v1",
            "title": "SYNTHETIC_PRIVATE_TITLE",
            "source_ref": "fixture:private",
            "media_type": "text/plain",
            "effective_from": START,
            "reader_roles": (Role.VIEWER,),
            **changes,
        }
    )
    receipt = DocumentIngestor(store, IngestionConfig(chunk_size_chars=64, overlap_chars=0)).ingest(
        metadata, text.encode(), admin(metadata.tenant_id)
    )
    return receipt, metadata


def test_tenant_acl_time_filtering_happens_before_chunk_decode_or_ranking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = InMemoryDocumentStore()
    ingest(store, "allowed", "alpha")
    ingest(store, "foreign", "alpha beta gamma", tenant_id="b")
    ingest(store, "private", "alpha beta gamma", reader_roles=())
    ingest(store, "future", "alpha beta gamma", effective_from=CUTOFF + timedelta(days=1))
    ingest(store, "expired", "alpha beta gamma", effective_until=CUTOFF)
    decoded: list[str] = []
    original = store._decode

    def decode(stored: _StoredVersion) -> PreparedDocument:
        decoded.append(stored.metadata.document_id)
        return original(stored)

    monkeypatch.setattr(store, "_decode", decode)
    hits = store.search("alpha beta gamma", reader(), CUTOFF)
    assert [hit.citation.document_id for hit in hits] == ["allowed"]
    assert set(decoded) == {"allowed"}
    assert all(hit.citation.tenant_id == "a" for hit in hits)


def test_private_or_foreign_high_score_documents_cannot_change_visible_results() -> None:
    store = InMemoryDocumentStore()
    ingest(store, "allowed", "alpha")
    before = store.search("alpha beta gamma", reader(), START)
    ingest(store, "foreign", "alpha beta gamma", tenant_id="b")
    ingest(store, "private", "alpha beta gamma", reader_roles=())
    assert store.search("alpha beta gamma", reader(), START) == before
    assert before[0].score == 1


@pytest.mark.parametrize("offset,expected", [(-1, False), (0, True), (1, True)])
def test_effective_start_is_inclusive(offset: int, expected: bool) -> None:
    store = InMemoryDocumentStore()
    ingest(store)
    hits = store.search("alpha", reader(), START + timedelta(microseconds=offset))
    assert bool(hits) is expected


@pytest.mark.parametrize("offset,version", [(-1, "v1"), (0, "v2"), (1, "v2")])
def test_effective_end_is_exclusive_and_switches_version_exactly(offset: int, version: str) -> None:
    store = InMemoryDocumentStore()
    ingest(store, text="alpha old seven", effective_until=CUTOFF)
    ingest(store, text="alpha new fourteen", version="v2", effective_from=CUTOFF)
    at = CUTOFF + timedelta(microseconds=offset)
    hits = store.search("alpha", reader(), at)
    assert len(hits) == 1 and hits[0].citation.version == version
    assert hits[0].chunk.text == ("alpha old seven" if version == "v1" else "alpha new fourteen")
    resolved = store.resolve(hits[0].citation, reader(), at)
    assert resolved.chunk == hits[0].chunk
    assert resolved.citation == hits[0].citation
    assert resolved.score is None


@pytest.mark.parametrize("at", [START, CUTOFF])
def test_expired_or_not_yet_effective_citation_is_denied(at: datetime) -> None:
    store = InMemoryDocumentStore()
    ingest(store, effective_from=START + timedelta(days=1), effective_until=CUTOFF)
    hit = store.search("alpha", reader(), START + timedelta(days=2))[0]
    with pytest.raises(ForbiddenError):
        store.resolve(hit.citation, reader(), at)


def test_explicit_user_grant_works_without_role_grant_and_empty_acl_denies() -> None:
    store = InMemoryDocumentStore()
    ingest(store, reader_roles=(), reader_user_ids=("named",))
    assert store.search("alpha", reader(user="named", roles=()), START)
    assert store.search("alpha", reader(user="other"), START) == ()
    store.update_read_access("policy", "v1", ReadGrants(), admin())
    assert store.search("alpha", reader(user="named", roles=()), START) == ()


def test_admin_has_no_implicit_reader_access_and_scope_is_always_required() -> None:
    store = InMemoryDocumentStore()
    ingest(store)
    assert store.search("alpha", reader(user="admin", roles=(Role.ADMIN,)), START) == ()
    with pytest.raises(ForbiddenError):
        store.search("alpha", admin(), START)
    store.update_read_access("policy", "v1", ReadGrants(reader_user_ids=("admin",)), admin())
    assert store.search("alpha", reader(user="admin", roles=(Role.ADMIN,)), START)


def test_revoke_acl_blocks_search_and_old_citations_without_changing_content_identity() -> None:
    store = InMemoryDocumentStore()
    receipt, meta = ingest(store)
    hit = store.search("alpha", reader(), START)[0]
    store.update_read_access("policy", "v1", ReadGrants(), admin())
    assert store.search("alpha", reader(), START) == ()
    with pytest.raises(ForbiddenError):
        store.resolve(hit.citation, reader(), START)
    duplicate = DocumentIngestor(
        store, IngestionConfig(chunk_size_chars=64, overlap_chars=0)
    ).ingest(meta, b"alpha beta", admin())
    assert duplicate.created is False and duplicate.fingerprint == receipt.fingerprint
    assert store.search("alpha", reader(), START) == ()
    store.update_read_access("policy", "v1", ReadGrants(reader_roles=(Role.VIEWER,)), admin())
    assert store.resolve(hit.citation, reader(), START).citation == hit.citation


def test_new_current_principal_is_checked_again_when_resolving_a_citation() -> None:
    store = InMemoryDocumentStore()
    ingest(store)
    original = reader()
    hit = store.search("alpha", original, START)[0]
    revoked = original.model_copy(update={"scopes": (), "policy_version": "p2"})
    with pytest.raises(ForbiddenError):
        store.resolve(hit.citation, revoked, START)


@pytest.mark.parametrize(
    "update,error",
    [
        ({"document_fingerprint": "0" * 64}, VerificationFailedError),
        ({"checksum": "0" * 64}, VerificationFailedError),
        ({"chunk_id": "forged"}, VerificationFailedError),
        ({"document_id": "unknown"}, ForbiddenError),
        ({"version": "unknown"}, ForbiddenError),
        ({"tenant_id": "b"}, ForbiddenError),
        ({"checksum": "bad-format"}, InvalidInputError),
    ],
)
def test_forged_or_unknown_citations_never_return_a_chunk(
    update: dict[str, object], error: type[Exception]
) -> None:
    store = InMemoryDocumentStore()
    ingest(store)
    hit = store.search("alpha", reader(), START)[0]
    with pytest.raises(error):
        store.resolve(hit.citation.model_copy(update=update), reader(), START)


def test_unknown_and_denied_document_versions_have_identical_safe_errors() -> None:
    store = InMemoryDocumentStore()
    receipt, _ = ingest(store, reader_roles=())
    citation = Citation(
        tenant_id="a",
        document_id="policy",
        version="v1",
        document_fingerprint=receipt.fingerprint,
        chunk_id=receipt.chunk_ids[0],
        checksum="0" * 64,
    )
    errors = []
    for ref in (citation, citation.model_copy(update={"document_id": "missing"})):
        with pytest.raises(ForbiddenError) as caught:
            store.resolve(ref, reader(), START)
        errors.append(caught.value.to_dict())
    assert errors[0] == errors[1]
    assert "policy" not in json.dumps(errors) and "SYNTHETIC_PRIVATE_TITLE" not in json.dumps(
        errors
    )


def test_unauthorized_resolve_does_not_decode_private_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = InMemoryDocumentStore()
    receipt, _ = ingest(store, reader_roles=())

    def forbidden(stored: _StoredVersion) -> PreparedDocument:
        raise AssertionError("Denied citation must not decode a document")

    monkeypatch.setattr(store, "_decode", forbidden)
    citation = Citation(
        tenant_id="a",
        document_id="policy",
        version="v1",
        document_fingerprint=receipt.fingerprint,
        chunk_id=receipt.chunk_ids[0],
        checksum="0" * 64,
    )
    with pytest.raises(ForbiddenError):
        store.resolve(citation, reader(), START)


@pytest.mark.parametrize("private", [False, True])
def test_overlapping_active_versions_fail_closed_without_old_version_fallback(
    private: bool,
) -> None:
    store = InMemoryDocumentStore()
    ingest(store)
    old = store.search("alpha", reader(), START)[0]
    ingest(
        store, version="v2", effective_from=CUTOFF, reader_roles=() if private else (Role.VIEWER,)
    )
    assert store.search("alpha", reader(), CUTOFF) == ()
    with pytest.raises(ForbiddenError):
        store.resolve(old.citation, reader(), CUTOFF)


@pytest.mark.parametrize("changes", [{"roles": (Role.VIEWER,)}, {"scopes": ()}, {"tenant_id": "b"}])
def test_acl_changes_require_same_tenant_admin_and_explicit_manage_scope(
    changes: dict[str, object],
) -> None:
    store = InMemoryDocumentStore()
    ingest(store)
    with pytest.raises(ForbiddenError):
        store.update_read_access("policy", "v1", ReadGrants(), admin().model_copy(update=changes))
    assert store.search("alpha", reader(), START)


def test_revocation_linearizes_after_an_inflight_authorized_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = InMemoryDocumentStore()
    ingest(store)
    entered, release, attempt = Event(), Event(), Event()

    def blocked(
        documents: Iterable[PreparedDocument], query: str, k: int
    ) -> tuple[EvidenceChunk, ...]:
        entered.set()
        assert release.wait(2)
        return rank_documents(documents, query, k)

    def revoke() -> None:
        attempt.set()
        store.update_read_access("policy", "v1", ReadGrants(), admin())

    monkeypatch.setattr("aegis.rag.memory.rank_documents", blocked)
    with ThreadPoolExecutor(max_workers=2) as pool:
        read = pool.submit(store.search, "alpha", reader(), START)
        assert entered.wait(2)
        update = pool.submit(revoke)
        try:
            assert attempt.wait(2)
            with pytest.raises(FutureTimeout):
                update.result(timeout=0.05)
        finally:
            release.set()
        hit = read.result(timeout=2)[0]
        update.result(timeout=2)
    with pytest.raises(ForbiddenError):
        store.resolve(hit.citation, reader(), START)


def test_retrieval_smoke_cli_is_offline_and_exercises_revocation() -> None:
    output = subprocess.run(
        [sys.executable, "-m", "apps.retrieval_smoke"], capture_output=True, text=True, timeout=10
    )
    assert output.returncode == 0, output.stderr
    result = json.loads(output.stdout)
    assert result["version"] == "v2" and result["revoked"] is True
    assert result["hits"] == 1 and result["after_revocation_hits"] == 0


@pytest.mark.parametrize("operation", ["search", "resolve"])
def test_missing_read_scope_is_denied_before_decoding_any_chunk(
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    store = InMemoryDocumentStore()
    ingest(store)
    citation = store.search("alpha", reader(), START)[0].citation

    def forbidden(stored: _StoredVersion) -> PreparedDocument:
        raise AssertionError("Scope denial must happen before content decoding")

    monkeypatch.setattr(store, "_decode", forbidden)
    identity = reader().model_copy(update={"scopes": ()})
    with pytest.raises(ForbiddenError):
        if operation == "search":
            store.search("alpha", identity, START)
        else:
            store.resolve(citation, identity, START)


@pytest.mark.parametrize("field", ["document_id", "version"])
def test_acl_update_validates_resource_identity_before_lookup(field: str) -> None:
    store = InMemoryDocumentStore()
    ingest(store)
    key = {"document_id": "policy", "version": "v1", field: ""}
    with pytest.raises(InvalidInputError):
        store.update_read_access(**key, grants=ReadGrants(), principal=admin())
    assert store.search("alpha", reader(), START)
