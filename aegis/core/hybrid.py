"""Authorized snapshots and bounded hybrid retrieval contracts."""

from datetime import datetime
from typing import Annotated, Protocol

from pydantic import Field

from aegis.core.contracts import SHA256, Contract, Identifier, NonNegativeInt, Principal, Usage
from aegis.core.embeddings import EmbeddingModel
from aegis.core.rag import EvidenceChunk, PreparedDocument, _ReadAt


class SnapshotRequest(_ReadAt):
    max_chunks: Annotated[int, Field(strict=True, ge=1, le=1024)]


class AuthorizedSnapshot(_ReadAt):
    tenant_id: Identifier
    principal_fingerprint: SHA256
    revision: NonNegativeInt
    documents: Annotated[tuple[PreparedDocument, ...], Field(max_length=1024, repr=False)]


class SnapshotSource(Protocol):
    def snapshot(
        self, principal: Principal, as_of: datetime, max_chunks: int
    ) -> AuthorizedSnapshot: ...
    def check_snapshot(
        self, snapshot: AuthorizedSnapshot, principal: Principal, as_of: datetime
    ) -> None: ...


class EmbeddingRoute(Contract):
    tenant_id: Identifier
    model: EmbeddingModel


class HybridConfig(Contract):
    model: EmbeddingModel
    allowed_routes: tuple[EmbeddingRoute, ...] = ()
    max_candidate_chunks: Annotated[int, Field(strict=True, ge=1, le=1024)] = 128
    candidate_limit: Annotated[int, Field(strict=True, ge=1, le=50)] = 50
    batch_size: Annotated[int, Field(strict=True, ge=1, le=32)] = 32
    max_batch_chars: Annotated[int, Field(strict=True, ge=1, le=131072)] = 131072
    max_embedding_calls: Annotated[int, Field(strict=True, ge=1, le=128)] = 16
    max_cache_entries: Annotated[int, Field(strict=True, ge=0, le=32768)] = 4096
    timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=180)] = 30.0
    min_similarity: Annotated[float, Field(strict=True, ge=0, le=1)] = 0.0
    lexical_weight: Annotated[float, Field(strict=True, gt=0, le=10)] = 1.0
    dense_weight: Annotated[float, Field(strict=True, gt=0, le=10)] = 1.0
    rrf_constant: Annotated[int, Field(strict=True, ge=1, le=1000)] = 60


class HybridHit(Contract):
    evidence: EvidenceChunk = Field(repr=False)
    lexical_score: NonNegativeInt
    dense_similarity: Annotated[float, Field(strict=True, ge=-1, le=1)]
    lexical_rank: Annotated[int, Field(strict=True, ge=1)] | None
    dense_rank: Annotated[int, Field(strict=True, ge=1)] | None
    fusion_score: Annotated[float, Field(strict=True, gt=0)]


class HybridResult(Contract):
    model: EmbeddingModel
    hits: tuple[HybridHit, ...] = Field(repr=False)
    usage: Usage
    cache_hits: NonNegativeInt
