"""Versioned ingestion, retrieval and citation contracts without infrastructure dependencies."""

import hashlib
from datetime import UTC, datetime
from typing import Annotated, Literal, Protocol, Self

from pydantic import AwareDatetime, Field, StrictBool, model_validator

from aegis.core.contracts import (
    SHA256,
    Contract,
    Identifier,
    NonNegativeInt,
    Principal,
    Reference,
    Role,
)
from aegis.core.llm import Content


class DocumentMetadata(Contract):
    tenant_id: Identifier
    document_id: Identifier
    version: Identifier
    title: Content = Field(repr=False)
    source_ref: Reference = Field(repr=False)
    media_type: Literal["text/plain", "text/markdown"]
    effective_from: AwareDatetime
    effective_until: AwareDatetime | None = None
    reader_roles: tuple[Role, ...] = ()
    reader_user_ids: tuple[Identifier, ...] = Field(default=(), repr=False)

    @model_validator(mode="after")
    def canonical_metadata(self) -> Self:
        if self.effective_until is not None and self.effective_until <= self.effective_from:
            raise ValueError("Effective interval must have positive duration")
        # Same instant/ACL set produces the same fingerprint regardless of source
        # timezone or grant ordering. Empty read grants deliberately grant nothing.
        try:
            start = self.effective_from.astimezone(UTC)
            end = self.effective_until.astimezone(UTC) if self.effective_until is not None else None
        except OverflowError:
            raise ValueError("Effective interval cannot be represented in UTC") from None
        object.__setattr__(self, "effective_from", start)
        object.__setattr__(self, "effective_until", end)
        object.__setattr__(self, "reader_roles", tuple(sorted(set(self.reader_roles))))
        object.__setattr__(self, "reader_user_ids", tuple(sorted(set(self.reader_user_ids))))
        return self


class IngestionConfig(Contract):
    chunk_size_chars: Annotated[int, Field(strict=True, ge=16, le=8192)] = 512
    overlap_chars: Annotated[int, Field(strict=True, ge=0, le=4096)] = 64
    max_source_bytes: Annotated[int, Field(strict=True, ge=1, le=1_000_000)] = 256_000
    max_chunks: Annotated[int, Field(strict=True, ge=1, le=4096)] = 1024

    @model_validator(mode="after")
    def advancing_windows(self) -> Self:
        if self.overlap_chars >= self.chunk_size_chars:
            raise ValueError("Overlap must be smaller than the window")
        return self


class DocumentChunk(Contract):
    chunk_id: Identifier
    index: NonNegativeInt
    start_char: NonNegativeInt
    end_char: NonNegativeInt
    text: Content = Field(repr=False)
    checksum: SHA256

    @model_validator(mode="after")
    def consistent_offsets(self) -> Self:
        if self.end_char <= self.start_char or self.end_char - self.start_char != len(self.text):
            raise ValueError("Chunk text must match its character interval")
        return self


class PreparedDocument(Contract):
    metadata: DocumentMetadata
    config: IngestionConfig
    pipeline_version: Identifier
    source_checksum: SHA256
    text_checksum: SHA256
    fingerprint: SHA256
    text: Content = Field(repr=False)
    chunks: Annotated[tuple[DocumentChunk, ...], Field(min_length=1, repr=False)]


class IngestReceipt(Contract):
    tenant_id: Identifier
    document_id: Identifier
    version: Identifier
    fingerprint: SHA256
    source_checksum: SHA256
    text_checksum: SHA256
    chunk_ids: Annotated[tuple[Identifier, ...], Field(min_length=1)]
    created: StrictBool


class DocumentPublisher(Protocol):
    """Trusted adapter commits a complete version atomically or leaves no change."""

    def publish(self, document: PreparedDocument) -> IngestReceipt: ...


class ReadGrants(Contract):
    """Current document-version access; separate from immutable ingestion metadata."""

    reader_roles: tuple[Role, ...] = ()
    reader_user_ids: tuple[Identifier, ...] = Field(default=(), repr=False)

    @model_validator(mode="after")
    def canonical_grants(self) -> Self:
        object.__setattr__(self, "reader_roles", tuple(sorted(set(self.reader_roles))))
        object.__setattr__(self, "reader_user_ids", tuple(sorted(set(self.reader_user_ids))))
        return self


class _ReadAt(Contract):
    as_of: Annotated[AwareDatetime, Field(strict=True)]

    @model_validator(mode="after")
    def utc_read_point(self) -> Self:
        try:
            normalized = self.as_of.astimezone(UTC)
        except OverflowError:
            raise ValueError("Read point cannot be represented in UTC") from None
        object.__setattr__(self, "as_of", normalized)
        return self


class RetrievalQuery(_ReadAt):
    query: Annotated[
        str, Field(strict=True, min_length=1, max_length=4096, pattern=r"\S", repr=False)
    ]
    k: Annotated[int, Field(strict=True, ge=1, le=50)] = 5


class Citation(Contract):
    tenant_id: Identifier
    document_id: Identifier
    version: Identifier
    document_fingerprint: SHA256
    chunk_id: Identifier
    checksum: SHA256


class CitationRequest(_ReadAt):
    citation: Citation


class EvidenceChunk(Contract):
    citation: Citation
    chunk: DocumentChunk = Field(repr=False)
    title: Content = Field(repr=False)
    source_ref: Reference = Field(repr=False)
    effective_from: AwareDatetime
    effective_until: AwareDatetime | None = None
    # Number of distinct query terms present, not a probability or hybrid score.
    score: NonNegativeInt | None = None

    @model_validator(mode="after")
    def consistent_evidence(self) -> Self:
        if (
            self.citation.chunk_id != self.chunk.chunk_id
            or self.citation.checksum != self.chunk.checksum
            or hashlib.sha256(self.chunk.text.encode("utf-8")).hexdigest() != self.chunk.checksum
        ):
            raise ValueError("Citation and chunk integrity disagree")
        if self.effective_until is not None and self.effective_until <= self.effective_from:
            raise ValueError("Invalid evidence interval")
        return self


class Retriever(Protocol):
    """Filter tenant, live access and time before exposing/scoring chunk content."""

    def search(
        self, query: str, principal: Principal, as_of: datetime, k: int = 5
    ) -> tuple[EvidenceChunk, ...]: ...
    def resolve(
        self, citation: Citation, principal: Principal, as_of: datetime
    ) -> EvidenceChunk: ...
