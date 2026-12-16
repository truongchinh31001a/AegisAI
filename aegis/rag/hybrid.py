"""Bounded, authorized in-memory hybrid search; no infrastructure dependencies."""

import asyncio
import math
from collections import OrderedDict
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from threading import Lock
from time import monotonic

from pydantic import ValidationError

from aegis.core.contracts import Principal, Usage, validate_contract
from aegis.core.embeddings import (
    EmbeddingProvider,
    EmbeddingRequest,
    EmbeddingResponse,
    EmbeddingVector,
)
from aegis.core.errors import (
    AegisError,
    BudgetExceededError,
    ForbiddenError,
    InternalError,
    InvalidInputError,
    OperationTimeoutError,
    VerificationFailedError,
)
from aegis.core.hybrid import HybridConfig, HybridHit, HybridResult, SnapshotSource
from aegis.core.rag import DocumentChunk, PreparedDocument, RetrievalQuery
from aegis.rag.ingestion import validate_prepared
from aegis.rag.retrieval import evidence, terms

type Candidate = tuple[PreparedDocument, DocumentChunk]
type CacheKey = tuple[str, str, str, int, str, str, str, str]


def cosine(left: EmbeddingVector, right: EmbeddingVector) -> float:
    """Scale before normalization, including finite subnormal/near-max coordinates."""
    if len(left.values) != len(right.values):
        raise VerificationFailedError()

    def unit(vector: EmbeddingVector) -> tuple[float, ...]:
        scale = max(map(abs, vector.values))
        scaled = tuple(value / scale for value in vector.values)
        norm = math.sqrt(math.fsum(value * value for value in scaled))
        return tuple(value / norm for value in scaled)

    return max(
        -1.0, min(1.0, math.fsum(a * b for a, b in zip(unit(left), unit(right), strict=True)))
    )


def fuse(
    candidates: Sequence[Candidate],
    vectors: Sequence[EmbeddingVector],
    query: str,
    query_vector: EmbeddingVector,
    config: HybridConfig,
    k: int,
) -> tuple[HybridHit, ...]:
    if len(candidates) != len(vectors):
        raise VerificationFailedError()
    wanted = terms(query)
    lexical = [len(wanted & terms(chunk.text)) for _, chunk in candidates]
    dense = [cosine(vector, query_vector) for vector in vectors]

    def tie(index: int) -> tuple[str, str, int, str]:
        doc, chunk = candidates[index]
        return doc.metadata.document_id, doc.metadata.version, chunk.index, chunk.chunk_id

    lex_order = sorted(
        (i for i in range(len(candidates)) if lexical[i]), key=lambda i: (-lexical[i], tie(i))
    )[: config.candidate_limit]
    dense_order = sorted(
        (i for i in range(len(candidates)) if dense[i] > config.min_similarity),
        key=lambda i: (-dense[i], tie(i)),
    )[: config.candidate_limit]
    lex_ranks = {i: rank for rank, i in enumerate(lex_order, 1)}
    dense_ranks = {i: rank for rank, i in enumerate(dense_order, 1)}
    scores = {
        i: (config.lexical_weight / (config.rrf_constant + lex_ranks[i]) if i in lex_ranks else 0.0)
        + (
            config.dense_weight / (config.rrf_constant + dense_ranks[i])
            if i in dense_ranks
            else 0.0
        )
        for i in lex_ranks.keys() | dense_ranks.keys()
    }
    return tuple(
        HybridHit(
            evidence=evidence(*candidates[i], score=lexical[i]),
            lexical_score=lexical[i],
            dense_similarity=dense[i],
            lexical_rank=lex_ranks.get(i),
            dense_rank=dense_ranks.get(i),
            fusion_score=scores[i],
        )
        for i in sorted(scores, key=lambda i: (-scores[i], tie(i)))[:k]
    )


def _total(measurements: list[Usage]) -> Usage:
    def count(field: str) -> int | None:
        values = [getattr(item, field) for item in measurements]
        return None if any(value is None for value in values) else sum(values)

    costs = [item.cost_usd for item in measurements]
    cost = (
        None
        if any(value is None for value in costs)
        else sum((value for value in costs if value is not None), start=Decimal(0))
    )
    return Usage(
        llm_calls=len(measurements),
        tool_calls=0,
        output_tokens=0,
        input_tokens=count("input_tokens"),
        total_tokens=count("total_tokens"),
        cost_usd=cost,
    )


def _measurement(value: object) -> Usage:
    """Untrusted response/error metadata cannot erase an attempted call or invent cost."""
    try:
        usage = Usage.model_validate(value)
        if (
            usage.llm_calls == 1
            and usage.output_tokens in {None, 0}
            and usage.tool_calls in {None, 0}
        ):
            # Embeddings generate zero output tokens. Revalidate after making
            # that known fact explicit, so inconsistent totals cannot break the
            # error-accounting path itself.
            return Usage(
                llm_calls=1,
                tool_calls=0,
                output_tokens=0,
                input_tokens=usage.input_tokens,
                total_tokens=usage.total_tokens,
                cost_usd=usage.cost_usd,
            )
    except ValidationError:
        pass
    return Usage(llm_calls=1, tool_calls=0, output_tokens=0)


class HybridRetriever:
    def __init__(
        self, source: SnapshotSource, provider: EmbeddingProvider, config: HybridConfig
    ) -> None:
        self._source = source
        self._provider = provider
        self._config = validate_contract(HybridConfig, config).model_copy(deep=True)
        self._cache: OrderedDict[CacheKey, EmbeddingVector] = OrderedDict()
        self._cache_lock = Lock()

    def _key(self, tenant: str, candidate: Candidate) -> CacheKey:
        doc, chunk = candidate
        model = self._config.model
        return (
            model.provider,
            model.name,
            model.revision,
            model.dimensions,
            tenant,
            doc.fingerprint,
            chunk.chunk_id,
            chunk.checksum,
        )

    def _batches(self, missing: list[int], candidates: list[Candidate]) -> list[list[int]]:
        batches: list[list[int]] = []
        chars = 0
        for index in missing:
            size = len(candidates[index][1].text)
            if size > self._config.max_batch_chars:
                raise BudgetExceededError()
            if (
                not batches
                or len(batches[-1]) >= self._config.batch_size
                or chars + size > self._config.max_batch_chars
            ):
                batches.append([])
                chars = 0
            batches[-1].append(index)
            chars += size
        return batches

    async def search(
        self, query: str, principal: Principal, as_of: datetime, k: int = 5
    ) -> HybridResult:
        measurements: list[Usage] = []
        try:
            return await self._search(query, principal, as_of, k, measurements)
        except AegisError as error:
            error.usage = _total(measurements)
            raise
        except Exception:
            raise InternalError(usage=_total(measurements)) from None

    async def _search(
        self, query: str, principal: Principal, as_of: datetime, k: int, measurements: list[Usage]
    ) -> HybridResult:
        config = self._config
        request = validate_contract(RetrievalQuery, {"query": query, "as_of": as_of, "k": k})
        principal = validate_contract(Principal, principal).model_copy(deep=True)
        if "rag:read" not in principal.scopes or not any(
            route.tenant_id == principal.tenant_id and route.model == config.model
            for route in config.allowed_routes
        ):
            raise ForbiddenError()
        if k > config.candidate_limit:
            raise InvalidInputError()
        if len(request.query) > config.max_batch_chars:
            raise BudgetExceededError()
        deadline = monotonic() + config.timeout_seconds
        snapshot = self._source.snapshot(principal, request.as_of, config.max_candidate_chunks)
        candidates: list[Candidate] = []
        identities: set[str] = set()
        for raw in snapshot.documents:
            document = validate_prepared(raw)
            meta = document.metadata
            # SnapshotSource is the authority for live ACL overlays. Defensive
            # identity/time checks do not reinterpret immutable ingestion grants.
            if (
                meta.tenant_id != principal.tenant_id
                or meta.document_id in identities
                or not meta.effective_from <= request.as_of
                or (meta.effective_until is not None and request.as_of >= meta.effective_until)
            ):
                raise VerificationFailedError()
            identities.add(meta.document_id)
            candidates.extend((document, chunk) for chunk in document.chunks)
        if len(candidates) > config.max_candidate_chunks:
            raise BudgetExceededError()

        def fence() -> None:
            self._source.check_snapshot(snapshot, principal, request.as_of)
            if monotonic() >= deadline:
                raise OperationTimeoutError()

        fence()
        if not candidates:
            return HybridResult(
                model=config.model, hits=(), usage=_total(measurements), cache_hits=0
            )
        vectors: dict[int, EmbeddingVector] = {}
        with self._cache_lock:
            for i, candidate in enumerate(candidates):
                key = self._key(principal.tenant_id, candidate)
                if key in self._cache:
                    vectors[i] = self._cache[key]
                    self._cache.move_to_end(key)
        cache_hits = len(vectors)
        missing = [i for i in range(len(candidates)) if i not in vectors]
        batches = self._batches(missing, candidates)
        if len(batches) + 1 > config.max_embedding_calls:
            raise BudgetExceededError()

        async def embed(inputs: tuple[str, ...]) -> tuple[EmbeddingVector, ...]:
            fence()
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise OperationTimeoutError()
            embedding_request = EmbeddingRequest(
                model=config.model, inputs=inputs, timeout_seconds=remaining
            )
            measurements.append(Usage(llm_calls=1, tool_calls=0, output_tokens=0))
            try:
                async with asyncio.timeout(remaining):
                    raw = await self._provider.embed(embedding_request)
            except TimeoutError:
                raise OperationTimeoutError() from None
            except AegisError as error:
                measurements[-1] = _measurement(error.usage)
                raise
            measurements[-1] = _measurement(getattr(raw, "usage", None))
            try:
                response = EmbeddingResponse.model_validate(raw)
            except ValidationError:
                raise VerificationFailedError() from None
            if response.model != config.model or len(response.vectors) != len(inputs):
                raise VerificationFailedError()
            fence()
            return response.vectors

        for batch in batches:
            output = await embed(tuple(candidates[i][1].text for i in batch))
            vectors.update(zip(batch, output, strict=True))
        query_vector = (await embed((request.query,)))[0]
        hits = fuse(
            candidates,
            [vectors[i] for i in range(len(candidates))],
            request.query,
            query_vector,
            config,
            k,
        )
        fence()
        # No partial cache publication after failed, timed-out or cancelled reads.
        with self._cache_lock:
            for i in missing:
                self._cache[self._key(principal.tenant_id, candidates[i])] = vectors[i]
            while len(self._cache) > config.max_cache_entries:
                self._cache.popitem(last=False)
        return HybridResult(
            model=config.model, hits=hits, usage=_total(measurements), cache_hits=cache_hits
        )
