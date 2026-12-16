"""RAG-02/03/04/05/06: synthetic offline hybrid ranking and access regressions."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from aegis.core.contracts import Principal, Role, Usage
from aegis.core.embeddings import (
    EmbeddingModel,
    EmbeddingRequest,
    EmbeddingResponse,
    EmbeddingVector,
)
from aegis.core.errors import (
    BudgetExceededError,
    ForbiddenError,
    InternalError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.hybrid import EmbeddingRoute, HybridConfig
from aegis.core.rag import DocumentMetadata, IngestionConfig, ReadGrants
from aegis.rag import DocumentIngestor, HybridRetriever, InMemoryDocumentStore
from aegis.rag.embeddings import FakeEmbeddingProvider

START = datetime(2026, 1, 1, tzinfo=UTC)
CUTOFF = datetime(2026, 6, 1, tzinfo=UTC)
MODEL = EmbeddingModel(provider="fake", name="synthetic", revision="r1", dimensions=2)


def principal(tenant: str = "a", *, admin: bool = False) -> Principal:
    return Principal(
        user_id="admin" if admin else "reader",
        tenant_id=tenant,
        roles=(Role.ADMIN,) if admin else (Role.VIEWER,),
        policy_version="p1",
        scopes=("rag:ingest", "rag:manage_acl") if admin else ("rag:read",),
    )


def publish(
    store: InMemoryDocumentStore,
    identity: str = "policy",
    text: str = "repayment guide",
    **changes: object,
) -> DocumentMetadata:
    meta = DocumentMetadata.model_validate(
        {
            "tenant_id": "a",
            "document_id": identity,
            "version": "v1",
            "title": "Synthetic",
            "source_ref": "fixture:synthetic",
            "media_type": "text/plain",
            "effective_from": START,
            "reader_roles": (Role.VIEWER,),
            **changes,
        }
    )
    DocumentIngestor(store, IngestionConfig(chunk_size_chars=64, overlap_chars=0)).ingest(
        meta, text.encode(), principal(meta.tenant_id, admin=True)
    )
    return meta


def config(**changes: object) -> HybridConfig:
    return HybridConfig.model_validate(
        {"model": MODEL, "allowed_routes": (EmbeddingRoute(tenant_id="a", model=MODEL),), **changes}
    )


def fake(**vectors: tuple[float, ...]) -> FakeEmbeddingProvider:
    return FakeEmbeddingProvider(
        MODEL, {"repayment guide": (1.0, 0.0), "debt": (1.0, 0.0), **vectors}
    )


@pytest.mark.asyncio
async def test_semantic_branch_adds_synthetic_synonym_and_citation_resolves() -> None:
    store = InMemoryDocumentStore()
    publish(store)
    assert not store.search("debt", principal(), START)
    result = await HybridRetriever(store, fake(), config()).search("debt", principal(), START)
    hit = result.hits[0]
    assert (hit.lexical_score, hit.lexical_rank, hit.dense_rank) == (0, None, 1)
    assert hit.dense_similarity == 1.0
    assert hit.fusion_score == pytest.approx(1 / 61)
    assert store.resolve(hit.evidence.citation, principal(), START).chunk == hit.evidence.chunk
    assert result.usage.llm_calls == 2
    assert result.usage.input_tokens is None and result.usage.cost_usd is None


@pytest.mark.asyncio
async def test_denied_foreign_inactive_and_ambiguous_never_reach_embedding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = InMemoryDocumentStore()
    publish(store)
    publish(store, "foreign", "PRIVATE_CANARY", tenant_id="b")
    publish(store, "denied", "PRIVATE_CANARY", reader_roles=())
    publish(store, "future", "PRIVATE_CANARY", effective_from=CUTOFF + timedelta(seconds=1))
    publish(store, "expired", "PRIVATE_CANARY", effective_until=CUTOFF)
    publish(store, "ambiguous", "PRIVATE_CANARY")
    publish(store, "ambiguous", "PRIVATE_CANARY", version="v2", reader_roles=())
    original = store._decode
    decoded: list[str] = []

    def decode(stored):
        decoded.append(stored.metadata.document_id)
        return original(stored)

    monkeypatch.setattr(store, "_decode", decode)
    provider = fake()
    result = await HybridRetriever(store, provider, config()).search("debt", principal(), CUTOFF)
    assert [hit.evidence.citation.document_id for hit in result.hits] == ["policy"]
    assert decoded == ["policy"]
    assert [call.inputs for call in provider.requests] == [("repayment guide",), ("debt",)]


@pytest.mark.asyncio
@pytest.mark.parametrize("offset,version", [(-1, "v1"), (0, "v2"), (1, "v2")])
async def test_exact_effective_boundary_selects_one_version(offset: int, version: str) -> None:
    store = InMemoryDocumentStore()
    publish(store, effective_until=CUTOFF)
    publish(store, text="new guide", version="v2", effective_from=CUTOFF)
    provider = fake(**{"new guide": (1.0, 0.0)})
    result = await HybridRetriever(store, provider, config()).search(
        "debt", principal(), CUTOFF + timedelta(microseconds=offset)
    )
    assert result.hits[0].evidence.citation.version == version
    assert len(provider.requests[0].inputs) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"allowed_routes": ()},
        {"allowed_routes": (EmbeddingRoute(tenant_id="b", model=MODEL),)},
        {
            "allowed_routes": (
                EmbeddingRoute(tenant_id="a", model=MODEL.model_copy(update={"revision": "r2"})),
            )
        },
    ],
)
async def test_route_is_explicit_and_binds_full_space(changes: dict[str, object]) -> None:
    store = InMemoryDocumentStore()
    publish(store)
    provider = fake()
    with pytest.raises(ForbiddenError) as error:
        await HybridRetriever(store, provider, config(**changes)).search("debt", principal(), START)
    assert not provider.requests and error.value.usage.llm_calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "who", [principal(admin=True), principal().model_copy(update={"scopes": ()})]
)
async def test_admin_has_no_read_bypass(who: Principal) -> None:
    store = InMemoryDocumentStore()
    publish(store)
    provider = fake()
    with pytest.raises(ForbiddenError):
        await HybridRetriever(store, provider, config()).search("debt", who, START)
    assert not provider.requests


@pytest.mark.asyncio
async def test_empty_corpus_has_measured_zero_calls() -> None:
    provider = fake()
    result = await HybridRetriever(InMemoryDocumentStore(), provider, config()).search(
        "debt", principal(), START
    )
    assert result.hits == () and result.usage.llm_calls == 0 and result.usage.input_tokens == 0
    assert not provider.requests


@pytest.mark.asyncio
async def test_cached_vectors_still_require_current_acl_and_time() -> None:
    store = InMemoryDocumentStore()
    publish(store, effective_until=CUTOFF)
    provider = fake()
    retriever = HybridRetriever(store, provider, config())
    first = await retriever.search("debt", principal(), START)
    second = await retriever.search("debt", principal(), START)
    assert first.cache_hits == 0 and second.cache_hits == 1
    assert second.usage.llm_calls == 1 and len(provider.requests) == 3
    expired = await retriever.search("debt", principal(), CUTOFF)
    assert expired.hits == () and len(provider.requests) == 3
    store.update_read_access("policy", "v1", ReadGrants(), principal(admin=True))
    revoked = await retriever.search("debt", principal(), START)
    assert revoked.hits == () and revoked.cache_hits == 0 and len(provider.requests) == 3
    with pytest.raises(ForbiddenError):
        store.resolve(first.hits[0].evidence.citation, principal(), START)


@pytest.mark.asyncio
async def test_acl_overlay_can_grant_access_without_rewriting_immutable_metadata() -> None:
    store = InMemoryDocumentStore()
    publish(store, reader_roles=())
    store.update_read_access(
        "policy", "v1", ReadGrants(reader_user_ids=("reader",)), principal(admin=True)
    )
    assert (await HybridRetriever(store, fake(), config()).search("debt", principal(), START)).hits


@pytest.mark.asyncio
@pytest.mark.parametrize("when", [1, 2])
@pytest.mark.parametrize("mutation", ["revoke", "publish"])
async def test_mutation_during_embedding_fails_closed_without_new_cache(
    when: int, mutation: str
) -> None:
    store = InMemoryDocumentStore()
    publish(store)
    provider = fake()

    class Mutating:
        async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse:
            response = await provider.embed(request)
            if len(provider.requests) == when:
                if mutation == "revoke":
                    store.update_read_access("policy", "v1", ReadGrants(), principal(admin=True))
                else:
                    publish(store, "added", "another")
            return response

    retriever = HybridRetriever(store, Mutating(), config())
    with pytest.raises(ForbiddenError) as error:
        await retriever.search("debt", principal(), START)
    assert error.value.usage.llm_calls == when and not retriever._cache
    assert len(provider.requests) == when  # No retry, fallback, or query dispatch after revocation.


@pytest.mark.asyncio
async def test_other_tenant_publication_and_duplicate_do_not_invalidate_snapshot() -> None:
    store = InMemoryDocumentStore()
    meta = publish(store)
    provider = fake()

    class Publishing:
        async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse:
            DocumentIngestor(store, IngestionConfig(chunk_size_chars=64, overlap_chars=0)).ingest(
                meta, b"repayment guide", principal(admin=True)
            )
            publish(store, "foreign", tenant_id="b")
            return await provider.embed(request)

    assert (
        await HybridRetriever(store, Publishing(), config()).search("debt", principal(), START)
    ).hits


@pytest.mark.asyncio
async def test_no_cross_tenant_vector_reuse_even_for_identical_text() -> None:
    store = InMemoryDocumentStore()
    publish(store)
    publish(store, tenant_id="b")
    provider = fake()
    retriever = HybridRetriever(
        store,
        provider,
        config(
            allowed_routes=(
                EmbeddingRoute(tenant_id="a", model=MODEL),
                EmbeddingRoute(tenant_id="b", model=MODEL),
            )
        ),
    )
    for tenant in ("a", "b"):
        result = await retriever.search("debt", principal(tenant), START)
        assert result.cache_hits == 0 and result.usage.llm_calls == 2
        assert result.hits[0].evidence.citation.tenant_id == tenant


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [0, 1])
async def test_lru_bound_and_disable_cache(limit: int) -> None:
    store = InMemoryDocumentStore()
    publish(store)
    publish(store, "second", "another guide")
    provider = fake(**{"another guide": (1.0, 0.0)})
    retriever = HybridRetriever(store, provider, config(max_cache_entries=limit))
    await retriever.search("debt", principal(), START)
    result = await retriever.search("debt", principal(), START)
    assert len(retriever._cache) <= limit and result.cache_hits == limit


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"max_candidate_chunks": 1},
        {"max_embedding_calls": 1},
        {"max_batch_chars": 3},
        {"batch_size": 1, "max_embedding_calls": 2},
    ],
)
async def test_bounds_reject_before_any_provider_call(changes: dict[str, object]) -> None:
    store = InMemoryDocumentStore()
    publish(store)
    publish(store, "second")
    provider = fake()
    with pytest.raises(BudgetExceededError) as error:
        await HybridRetriever(store, provider, config(**changes)).search("debt", principal(), START)
    assert not provider.requests and error.value.usage.llm_calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [{"batch_size": 1}, {"max_batch_chars": 16}])
async def test_batches_obey_count_and_character_limits(changes: dict[str, object]) -> None:
    store = InMemoryDocumentStore()
    publish(store)
    publish(store, "second", "another guide")
    provider = fake(**{"another guide": (1.0, 0.0)})
    result = await HybridRetriever(store, provider, config(**changes)).search(
        "debt", principal(), START
    )
    assert [len(call.inputs) for call in provider.requests] == [1, 1, 1]
    assert result.usage.llm_calls == 3


@pytest.mark.asyncio
async def test_invalid_k_prevents_dispatch() -> None:
    store = InMemoryDocumentStore()
    publish(store)
    provider = fake()
    with pytest.raises(InvalidInputError):
        await HybridRetriever(store, provider, config(candidate_limit=1)).search(
            "debt", principal(), START, 2
        )
    assert not provider.requests


@pytest.mark.asyncio
async def test_usage_sums_observed_tokens_and_preserves_unknown_cost() -> None:
    store = InMemoryDocumentStore()
    publish(store)
    provider = FakeEmbeddingProvider(
        MODEL,
        {"repayment guide": (1.0, 0.0), "debt": (1.0, 0.0)},
        usage=Usage(llm_calls=1, input_tokens=7, output_tokens=0, total_tokens=7),
    )
    result = await HybridRetriever(store, provider, config()).search("debt", principal(), START)
    assert result.usage.input_tokens == result.usage.total_tokens == 14
    assert result.usage.output_tokens == 0 and result.usage.cost_usd is None


@pytest.mark.asyncio
async def test_failed_call_usage_includes_prior_calls_and_no_retry() -> None:
    store = InMemoryDocumentStore()
    publish(store)
    backing = fake()

    class Failing:
        async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse:
            if request.inputs == ("debt",):
                raise ProviderUnavailableError(
                    retryable=True,
                    usage=Usage(
                        llm_calls=1,
                        input_tokens=3,
                        output_tokens=0,
                        total_tokens=3,
                        cost_usd=Decimal(".1"),
                    ),
                )
            return await backing.embed(request)

    retriever = HybridRetriever(store, Failing(), config())
    with pytest.raises(ProviderUnavailableError) as error:
        await retriever.search("debt", principal(), START)
    assert error.value.usage.llm_calls == 2
    assert error.value.usage.input_tokens is None and error.value.usage.cost_usd is None
    assert not retriever._cache


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["count", "space", "dimensions", "zero", "nan", "usage"])
async def test_malformed_provider_output_is_verification_failure(damage: str) -> None:
    store = InMemoryDocumentStore()
    publish(store)
    backing = fake()

    class Broken:
        async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse:
            response = await backing.embed(request)
            changes: dict[str, object] = {}
            if damage == "count":
                changes["vectors"] = response.vectors * 2
            if damage == "space":
                changes["model"] = MODEL.model_copy(update={"revision": "r2"})
            if damage == "dimensions":
                changes["vectors"] = (EmbeddingVector(values=(1.0,)),)
            if damage == "zero":
                changes["vectors"] = (EmbeddingVector.model_construct(values=(0.0, 0.0)),)
            if damage == "nan":
                changes["vectors"] = (EmbeddingVector.model_construct(values=(float("nan"), 0.0)),)
            if damage == "usage":
                changes["usage"] = Usage(llm_calls=0)
            return response.model_copy(update=changes)

    retriever = HybridRetriever(store, Broken(), config())
    with pytest.raises(VerificationFailedError) as error:
        await retriever.search("debt", principal(), START)
    assert error.value.usage.llm_calls == 1 and not retriever._cache


@pytest.mark.asyncio
async def test_whole_search_timeout_and_cancellation_do_not_publish_partial_cache() -> None:
    store = InMemoryDocumentStore()
    publish(store)
    started = asyncio.Event()

    class Blocking:
        async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse:
            started.set()
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

    retriever = HybridRetriever(store, Blocking(), config(timeout_seconds=0.02))
    with pytest.raises(OperationTimeoutError) as error:
        await retriever.search("debt", principal(), START)
    assert error.value.usage.llm_calls == 1 and not retriever._cache
    started.clear()
    task = asyncio.create_task(retriever.search("debt", principal(), START))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not retriever._cache


@pytest.mark.asyncio
async def test_unexpected_provider_error_has_safe_payload_and_measured_attempt() -> None:
    store = InMemoryDocumentStore()
    publish(store)

    class Broken:
        async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse:
            raise RuntimeError("PRIVATE_CANARY")

    with pytest.raises(InternalError) as error:
        await HybridRetriever(store, Broken(), config()).search("debt", principal(), START)
    assert "PRIVATE_CANARY" not in str(error.value.to_dict())
    assert error.value.usage.llm_calls == 1


def test_snapshot_binds_principal_date_revision_and_fingerprint_set() -> None:
    store = InMemoryDocumentStore()
    publish(store)
    snapshot = store.snapshot(principal(), START, 10)
    store.check_snapshot(snapshot, principal(), START)
    for who, at, snap in [
        (principal("b"), START, snapshot),
        (principal().model_copy(update={"policy_version": "p2"}), START, snapshot),
        (principal(), CUTOFF, snapshot),
        (principal(), START, snapshot.model_copy(update={"documents": ()})),
    ]:
        with pytest.raises(ForbiddenError):
            store.check_snapshot(snap, who, at)


@pytest.mark.asyncio
async def test_rrf_combines_ranks_and_preserves_separate_scores_deterministically() -> None:
    orders = []
    for identities in [("a", "b", "c"), ("c", "b", "a")]:
        store = InMemoryDocumentStore()
        texts = {"a": "debt debt", "b": "repayment guide", "c": "debt calendar"}
        for identity in identities:
            publish(store, identity, texts[identity])
        provider = fake(**{"debt debt": (-1.0, 0.0), "debt calendar": (0.8, 0.6)})
        result = await HybridRetriever(store, provider, config()).search(
            "debt", principal(), START, 3
        )
        orders.append([hit.evidence.citation.document_id for hit in result.hits])
        first = result.hits[0]
        assert (first.lexical_rank, first.dense_rank, first.lexical_score) == (2, 2, 1)
        assert first.fusion_score == pytest.approx(2 / 62)
        assert first.dense_similarity == pytest.approx(0.8)
        assert result.hits[1].dense_rank is None and result.hits[2].lexical_rank is None
    assert orders == [["c", "a", "b"], ["c", "a", "b"]]


@pytest.mark.asyncio
async def test_dense_threshold_does_not_remove_lexical_evidence() -> None:
    store = InMemoryDocumentStore()
    publish(store, text="debt guide")
    provider = fake(**{"debt guide": (-1.0, 0.0)})
    result = await HybridRetriever(store, provider, config(min_similarity=1.0)).search(
        "debt", principal(), START
    )
    assert result.hits[0].dense_rank is None and result.hits[0].lexical_rank == 1


@pytest.mark.asyncio
async def test_neither_branch_matching_returns_empty_without_claiming_answer() -> None:
    store = InMemoryDocumentStore()
    publish(store)
    provider = FakeEmbeddingProvider(MODEL, {"repayment guide": (-1.0, 0.0), "debt": (1.0, 0.0)})
    result = await HybridRetriever(store, provider, config()).search("debt", principal(), START)
    assert result.hits == () and result.usage.llm_calls == 2


@pytest.mark.asyncio
async def test_embedding_revision_change_cannot_reuse_old_cache_entries() -> None:
    store = InMemoryDocumentStore()
    publish(store)
    original = HybridRetriever(store, fake(), config())
    await original.search("debt", principal(), START)
    revised = MODEL.model_copy(update={"revision": "r2"})
    next_provider = FakeEmbeddingProvider(
        revised, {"repayment guide": (1.0, 0.0), "debt": (1.0, 0.0)}
    )
    retriever = HybridRetriever(
        store,
        next_provider,
        config(model=revised, allowed_routes=(EmbeddingRoute(tenant_id="a", model=revised),)),
    )
    retriever._cache.update(original._cache)  # Simulate loading entries from an older space.
    result = await retriever.search("debt", principal(), START)
    assert result.cache_hits == 0 and result.usage.llm_calls == 2


@pytest.mark.asyncio
async def test_one_deadline_spans_all_batches_and_query(monkeypatch: pytest.MonkeyPatch) -> None:
    store = InMemoryDocumentStore()
    publish(store)
    now = [0.0]
    monkeypatch.setattr("aegis.rag.hybrid.monotonic", lambda: now[0])
    backing = fake()
    timeouts = []

    class Slow:
        async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse:
            timeouts.append(request.timeout_seconds)
            now[0] += 0.6
            return await backing.embed(request)

    retriever = HybridRetriever(store, Slow(), config(timeout_seconds=1.0))
    with pytest.raises(OperationTimeoutError) as error:
        await retriever.search("debt", principal(), START)
    assert timeouts == pytest.approx([1.0, 0.4])
    assert error.value.usage.llm_calls == 2 and not retriever._cache


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [False, True])
async def test_inconsistent_embedding_usage_cannot_break_safe_error_accounting(
    failure: bool,
) -> None:
    store = InMemoryDocumentStore()
    publish(store)
    backing = fake()

    class Broken:
        async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse:
            usage = Usage(llm_calls=1, input_tokens=2, total_tokens=3)
            if failure:
                raise ProviderUnavailableError(usage=usage)
            return (await backing.embed(request)).model_copy(update={"usage": usage})

    with pytest.raises(ProviderUnavailableError if failure else VerificationFailedError) as error:
        await HybridRetriever(store, Broken(), config()).search("debt", principal(), START)
    assert error.value.usage.llm_calls == 1 and error.value.usage.input_tokens is None


@pytest.mark.asyncio
async def test_pending_provider_does_not_block_acl_update() -> None:
    store = InMemoryDocumentStore()
    publish(store)
    entered, release = asyncio.Event(), asyncio.Event()
    backing = fake()

    class Waiting:
        async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse:
            entered.set()
            await release.wait()
            return await backing.embed(request)

    retriever = HybridRetriever(store, Waiting(), config())
    task = asyncio.create_task(retriever.search("debt", principal(), START))
    await asyncio.wait_for(entered.wait(), 1.0)
    try:
        store.update_read_access("policy", "v1", ReadGrants(), principal(admin=True))
    finally:
        release.set()
    with pytest.raises(ForbiddenError):
        await asyncio.wait_for(task, 1.0)
    assert not retriever._cache


@pytest.mark.asyncio
async def test_branch_limit_and_weights_affect_rrf_as_configured() -> None:
    store = InMemoryDocumentStore()
    publish(store, "lexical", "debt guide")
    publish(store, "dense", "repayment guide")
    provider = fake(**{"debt guide": (-1.0, 0.0)})
    result = await HybridRetriever(
        store, provider, config(candidate_limit=1, dense_weight=2.0)
    ).search("debt", principal(), START, 1)
    assert len(result.hits) == 1 and result.hits[0].evidence.citation.document_id == "dense"
    assert result.hits[0].fusion_score == pytest.approx(2 / 61)
