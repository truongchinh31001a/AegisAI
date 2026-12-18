"""In-memory publication and authorized lexical reads; no durable database or public API."""

from dataclasses import dataclass, replace
from datetime import datetime
from hashlib import sha256
from threading import Lock

from pydantic import ValidationError

from aegis.core.context import AuthorizedEvidence, EvidenceRead
from aegis.core.contracts import Contract, Identifier, Principal, Role, validate_contract
from aegis.core.errors import (
    BudgetExceededError,
    ForbiddenError,
    InvalidInputError,
    VerificationFailedError,
)
from aegis.core.hybrid import AuthorizedSnapshot, SnapshotRequest
from aegis.core.json import canonical_json
from aegis.core.rag import (
    Citation,
    CitationRequest,
    DocumentMetadata,
    EvidenceChunk,
    IngestReceipt,
    PreparedDocument,
    ReadGrants,
    RetrievalQuery,
)
from aegis.rag.ingestion import validate_prepared
from aegis.rag.retrieval import evidence, rank_documents


@dataclass(frozen=True)
class _StoredVersion:
    encoded: str
    metadata: DocumentMetadata
    access: ReadGrants
    chunk_count: int
    fingerprint: str


class _AccessKey(Contract):
    document_id: Identifier
    version: Identifier


class InMemoryDocumentStore:
    def __init__(self) -> None:
        self._versions: dict[tuple[str, str, str], _StoredVersion] = {}
        self._lock = Lock()
        self._revisions: dict[str, int] = {}

    @property
    def document_count(self) -> int:
        """Internal/test diagnostic; this is not a tenant-scoped API endpoint."""
        with self._lock:
            return len(self._versions)

    def publish(self, document: PreparedDocument) -> IngestReceipt:
        document = validate_prepared(document)
        encoded = canonical_json(document.model_dump(mode="json"))
        key = (
            document.metadata.tenant_id,
            document.metadata.document_id,
            document.metadata.version,
        )
        with self._lock:
            previous = self._versions.get(key)
            if previous is not None and previous.encoded != encoded:
                raise InvalidInputError()
            created = previous is None
            if created:
                self._versions[key] = _StoredVersion(
                    encoded,
                    document.metadata,
                    ReadGrants(
                        reader_roles=document.metadata.reader_roles,
                        reader_user_ids=document.metadata.reader_user_ids,
                    ),
                    len(document.chunks),
                    document.fingerprint,
                )
                self._revisions[key[0]] = self._revisions.get(key[0], 0) + 1
        return IngestReceipt(
            tenant_id=key[0],
            document_id=key[1],
            version=key[2],
            fingerprint=document.fingerprint,
            source_checksum=document.source_checksum,
            text_checksum=document.text_checksum,
            chunk_ids=tuple(chunk.chunk_id for chunk in document.chunks),
            created=created,
        )

    @staticmethod
    def _reader(principal: Principal) -> Principal:
        checked = validate_contract(Principal, principal)
        if "rag:read" not in checked.scopes:
            raise ForbiddenError()
        return checked

    def _eligible(self, principal: Principal, as_of: datetime) -> tuple[_StoredVersion, ...]:
        """Caller holds the lock. Inspect headers, never denied chunk bodies.

        Ambiguous active timelines are excluded before ACL selection, so a hidden
        version cannot cause fallback to an older visible version of the same doc.
        """
        active: dict[str, list[_StoredVersion]] = {}
        for (tenant, document, _), stored in self._versions.items():
            meta = stored.metadata
            if (
                tenant == principal.tenant_id
                and meta.effective_from <= as_of
                and (meta.effective_until is None or as_of < meta.effective_until)
            ):
                active.setdefault(document, []).append(stored)
        return tuple(
            group[0]
            for group in active.values()
            if len(group) == 1
            and (
                principal.user_id in group[0].access.reader_user_ids
                or bool(set(principal.roles) & set(group[0].access.reader_roles))
            )
        )

    @staticmethod
    def _decode(stored: _StoredVersion) -> PreparedDocument:
        try:
            doc = validate_prepared(PreparedDocument.model_validate_json(stored.encoded))
            if (
                doc.metadata != stored.metadata
                or doc.fingerprint != stored.fingerprint
                or len(doc.chunks) != stored.chunk_count
            ):
                raise VerificationFailedError()
            return doc
        except (ValidationError, InvalidInputError):
            raise VerificationFailedError() from None

    def search(
        self, query: str, principal: Principal, as_of: datetime, k: int = 5
    ) -> tuple[EvidenceChunk, ...]:
        request = validate_contract(RetrievalQuery, {"query": query, "as_of": as_of, "k": k})
        principal = self._reader(principal)
        with self._lock:
            selected = self._eligible(principal, request.as_of)
            # The lock spans authorization, decoding and ranking. ACL updates
            # linearize before/after a read, never halfway through its candidates.
            documents = (self._decode(stored) for stored in selected)
            return rank_documents(documents, request.query, request.k)

    @staticmethod
    def _principal_fingerprint(principal: Principal) -> str:
        return sha256(canonical_json(principal.model_dump(mode="json")).encode()).hexdigest()

    def snapshot(
        self, principal: Principal, as_of: datetime, max_chunks: int
    ) -> AuthorizedSnapshot:
        request = validate_contract(SnapshotRequest, {"as_of": as_of, "max_chunks": max_chunks})
        principal = self._reader(principal)
        with self._lock:
            selected = self._eligible(principal, request.as_of)
            if sum(stored.chunk_count for stored in selected) > request.max_chunks:
                raise BudgetExceededError()
            return AuthorizedSnapshot(
                tenant_id=principal.tenant_id,
                principal_fingerprint=self._principal_fingerprint(principal),
                as_of=request.as_of,
                revision=self._revisions.get(principal.tenant_id, 0),
                documents=tuple(self._decode(stored) for stored in selected),
            )

    def check_snapshot(
        self, snapshot: AuthorizedSnapshot, principal: Principal, as_of: datetime
    ) -> None:
        """Fence async reads without retaining a lock while a provider is awaited.

        Snapshots are internal capabilities issued by this source, not user input.
        Any local tenant mutation conservatively invalidates an in-flight read.
        """
        snapshot = validate_contract(AuthorizedSnapshot, snapshot)
        principal = self._reader(principal)
        request = validate_contract(SnapshotRequest, {"as_of": as_of, "max_chunks": 1024})
        with self._lock:
            if (
                snapshot.tenant_id != principal.tenant_id
                or snapshot.principal_fingerprint != self._principal_fingerprint(principal)
                or snapshot.as_of != request.as_of
                or snapshot.revision != self._revisions.get(principal.tenant_id, 0)
                or {doc.fingerprint for doc in snapshot.documents}
                != {stored.fingerprint for stored in self._eligible(principal, request.as_of)}
            ):
                raise ForbiddenError()

    def resolve(self, citation: Citation, principal: Principal, as_of: datetime) -> EvidenceChunk:
        request = validate_contract(CitationRequest, {"citation": citation, "as_of": as_of})
        principal = self._reader(principal)
        with self._lock:
            return self._resolve_many((request.citation,), principal, request.as_of)[0]

    def _resolve_many(
        self, citations: tuple[Citation, ...], principal: Principal, as_of: datetime
    ) -> tuple[EvidenceChunk, ...]:
        """Caller holds lock. Authorize the entire batch before decoding any body."""
        selected = {
            (stored.metadata.document_id, stored.metadata.version): stored
            for stored in self._eligible(principal, as_of)
        }
        if any(
            cited.tenant_id != principal.tenant_id
            or (cited.document_id, cited.version) not in selected
            for cited in citations
        ):
            raise ForbiddenError()
        documents: dict[tuple[str, str], PreparedDocument] = {}
        result: list[EvidenceChunk] = []
        for cited in citations:
            key = (cited.document_id, cited.version)
            if key not in documents:
                documents[key] = self._decode(selected[key])
            doc = documents[key]
            if doc.fingerprint != cited.document_fingerprint:
                raise VerificationFailedError()
            chunk = next((item for item in doc.chunks if item.chunk_id == cited.chunk_id), None)
            if chunk is None or chunk.checksum != cited.checksum:
                raise VerificationFailedError()
            result.append(evidence(doc, chunk))
        return tuple(result)

    def read_evidence(
        self, citations: tuple[Citation, ...], principal: Principal, as_of: datetime
    ) -> AuthorizedEvidence:
        request = validate_contract(EvidenceRead, {"citations": citations, "as_of": as_of})
        principal = self._reader(principal)
        with self._lock:
            items = self._resolve_many(request.citations, principal, request.as_of)
            return AuthorizedEvidence(
                tenant_id=principal.tenant_id,
                principal_fingerprint=self._principal_fingerprint(principal),
                as_of=request.as_of,
                revision=self._revisions.get(principal.tenant_id, 0),
                items=items,
            )

    def check_evidence(
        self, snapshot: AuthorizedEvidence, principal: Principal, as_of: datetime
    ) -> None:
        snapshot = validate_contract(AuthorizedEvidence, snapshot)
        current = self.read_evidence(
            tuple(item.citation for item in snapshot.items), principal, as_of
        )
        # Re-read canonical content and grants atomically. A bundle is not a
        # signed capability, and caller-modified text is never trusted.
        if current != snapshot:
            raise ForbiddenError()

    def update_read_access(
        self,
        document_id: str,
        version: str,
        grants: ReadGrants,
        principal: Principal,
    ) -> None:
        principal = validate_contract(Principal, principal)
        grants = validate_contract(ReadGrants, grants)
        identity = validate_contract(_AccessKey, {"document_id": document_id, "version": version})
        if Role.ADMIN not in principal.roles or "rag:manage_acl" not in principal.scopes:
            raise ForbiddenError()
        # IDs are validated without requiring any content or cross-tenant lookup.
        key = (principal.tenant_id, identity.document_id, identity.version)
        with self._lock:
            stored = self._versions.get(key)
            if stored is None:
                raise ForbiddenError()
            self._versions[key] = replace(stored, access=grants)
            self._revisions[key[0]] = self._revisions.get(key[0], 0) + 1
