"""Local reranking and citation-based context assembly contracts."""

from datetime import datetime
from hashlib import sha256
from typing import Annotated, Literal, Protocol, Self

from pydantic import Field, model_validator

from aegis.core.contracts import SHA256, Contract, Identifier, NonNegativeInt, Principal
from aegis.core.llm import ModelMessage
from aegis.core.rag import Citation, EvidenceChunk, _ReadAt

type QueryText = Annotated[str, Field(strict=True, min_length=1, max_length=4096, pattern=r"\S")]
type RelevanceScore = Annotated[float, Field(strict=True, ge=0, le=1)]
type ContextReason = Literal["NO_SOURCES", "SCORE_THRESHOLD", "SOURCE_LIMIT", "CHAR_LIMIT"]


class EvidenceSupportPolicy(Contract):
    """Explicit local vocabulary gate, not a semantic-entailment or ACL authority."""

    version: Identifier
    ignored_terms: Annotated[tuple[str, ...], Field(max_length=256)] = ()
    synonym_groups: Annotated[tuple[tuple[str, ...], ...], Field(max_length=64)] = ()

    @model_validator(mode="after")
    def bounded_vocabulary(self) -> Self:
        phrases = [phrase for group in self.synonym_groups for phrase in group]
        if (
            any(not group or len(group) > 32 for group in self.synonym_groups)
            or any(not phrase.strip() or len(phrase) > 128 for phrase in phrases)
            or len(set(phrases)) != len(phrases)
            or any(not term.strip() or len(term) > 128 for term in self.ignored_terms)
        ):
            raise ValueError("Support vocabulary must be bounded and unambiguous")
        return self


class EvidenceRead(_ReadAt):
    citations: Annotated[tuple[Citation, ...], Field(max_length=50)]


class AuthorizedEvidence(_ReadAt):
    tenant_id: Identifier
    principal_fingerprint: SHA256
    revision: NonNegativeInt
    items: Annotated[tuple[EvidenceChunk, ...], Field(max_length=50, repr=False)]


class EvidenceSource(Protocol):
    """Atomic canonical reads and point-of-use checks; no user-submitted snapshots."""

    def read_evidence(
        self, citations: tuple[Citation, ...], principal: Principal, as_of: datetime
    ) -> AuthorizedEvidence: ...
    def check_evidence(
        self, snapshot: AuthorizedEvidence, principal: Principal, as_of: datetime
    ) -> None: ...


class RerankRequest(Contract):
    query: QueryText = Field(repr=False)
    candidates: Annotated[tuple[EvidenceChunk, ...], Field(min_length=1, max_length=50, repr=False)]
    timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=180)] = 30.0


class RerankScore(Contract):
    candidate_index: Annotated[int, Field(strict=True, ge=0, le=49)]
    score: RelevanceScore


class RerankResponse(Contract):
    reranker: Identifier
    scores: Annotated[tuple[RerankScore, ...], Field(min_length=1, max_length=50)]


class LocalReranker(Protocol):
    """Trusted local computation only: no model/network calls or hidden retries.

    Response scores must cover every candidate index exactly once. A remote/model
    implementation would require a separate authorization/routing/accounting port.
    """

    async def rerank(self, request: RerankRequest) -> RerankResponse: ...


class ContextConfig(Contract):
    max_candidates: Annotated[int, Field(strict=True, ge=1, le=50)] = 50
    max_sources: Annotated[int, Field(strict=True, ge=1, le=50)] = 8
    max_context_chars: Annotated[int, Field(strict=True, ge=1, le=100_000)] = 16_000
    min_score: RelevanceScore = 0.0
    timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=180)] = 30.0

    @model_validator(mode="after")
    def bounded_selection(self) -> Self:
        if self.max_sources > self.max_candidates:
            raise ValueError("Source limit cannot exceed candidate limit")
        return self


class ContextRequest(_ReadAt):
    query: QueryText = Field(repr=False)
    citations: Annotated[tuple[Citation, ...], Field(max_length=50)]


class ContextItem(Contract):
    label: Identifier
    evidence: EvidenceChunk = Field(repr=False)
    input_rank: Annotated[int, Field(strict=True, ge=1, le=50)]
    rerank_score: RelevanceScore


class ContextBundle(_ReadAt):
    """A context selection, not a verified answer or a reusable access token."""

    tenant_id: Identifier
    principal_fingerprint: SHA256
    revision: NonNegativeInt
    query: QueryText = Field(repr=False)
    config: ContextConfig
    reranker: Identifier | None
    state: Literal["READY", "PARTIAL", "ABSTAIN"]
    reasons: tuple[ContextReason, ...]
    items: Annotated[tuple[ContextItem, ...], Field(max_length=50, repr=False)]
    message: ModelMessage | None = Field(repr=False)
    context_chars: NonNegativeInt
    content_hash: SHA256

    @model_validator(mode="after")
    def consistent_context(self) -> Self:
        if self.state == "ABSTAIN":
            if self.items or self.message is not None or not self.reasons:
                raise ValueError("Abstention cannot expose context")
        elif not self.items or self.message is None:
            raise ValueError("Selected sources require a message")
        if (self.state == "READY" and self.reasons) or (
            self.state == "PARTIAL" and not self.reasons
        ):
            raise ValueError("Context state must explain omitted sources")
        if self.message is not None and self.message.role != "user":
            raise ValueError("Source material must remain in the user data channel")
        size = len(self.message.content) if self.message else 0
        if size != self.context_chars or size > self.config.max_context_chars:
            raise ValueError("Serialized context exceeds its declared character budget")
        if (
            sha256((self.message.content if self.message else "").encode()).hexdigest()
            != self.content_hash
        ):
            raise ValueError("Context hash differs from serialized content")
        if len(self.items) > self.config.max_sources:
            raise ValueError("Too many selected sources")
        if self.items and self.reranker is None:
            raise ValueError("Selected sources need reranker provenance")
        if [item.label for item in self.items] != [f"S{i}" for i in range(1, len(self.items) + 1)]:
            raise ValueError("Source labels must be consecutive and unique")
        if len({item.evidence.citation for item in self.items}) != len(self.items):
            raise ValueError("Duplicate citations cannot inflate context")
        return self
