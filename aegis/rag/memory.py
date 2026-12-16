"""In-memory publication and authorized lexical reads; no durable database or public API."""

from dataclasses import dataclass, replace
from datetime import datetime
from threading import Lock

from pydantic import ValidationError

from aegis.core.contracts import Contract, Identifier, Principal, Role, validate_contract
from aegis.core.errors import ForbiddenError, InvalidInputError, VerificationFailedError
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


class _AccessKey(Contract):
    document_id: Identifier
    version: Identifier


class InMemoryDocumentStore:
    def __init__(self) -> None:
        self._versions: dict[tuple[str, str, str], _StoredVersion] = {}
        self._lock = Lock()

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
                )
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
            if doc.metadata != stored.metadata:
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

    def resolve(self, citation: Citation, principal: Principal, as_of: datetime) -> EvidenceChunk:
        request = validate_contract(CitationRequest, {"citation": citation, "as_of": as_of})
        principal = self._reader(principal)
        cited = request.citation
        if cited.tenant_id != principal.tenant_id:
            raise ForbiddenError()
        with self._lock:
            selected = next(
                (
                    stored
                    for stored in self._eligible(principal, request.as_of)
                    if stored.metadata.document_id == cited.document_id
                    and stored.metadata.version == cited.version
                ),
                None,
            )
            # Unknown, denied, inactive and ambiguous resources have one safe
            # failure; existence or a hidden timeline is not disclosed.
            if selected is None:
                raise ForbiddenError()
            doc = self._decode(selected)
            if doc.fingerprint != cited.document_fingerprint:
                raise VerificationFailedError()
            chunk = next((chunk for chunk in doc.chunks if chunk.chunk_id == cited.chunk_id), None)
            if chunk is None or chunk.checksum != cited.checksum:
                raise VerificationFailedError()
            return evidence(doc, chunk)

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
