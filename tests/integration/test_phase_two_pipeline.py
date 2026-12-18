"""Phase 2 cross-module regressions; native Ollama wire translation is mocked offline."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from aegis.core.answers import AnswerDraft, ExtractiveAnswer, QuoteDraft
from aegis.core.context import ContextBundle
from aegis.core.contracts import Principal, Role
from aegis.core.embeddings import EmbeddingModel
from aegis.core.errors import ForbiddenError, OperationTimeoutError, VerificationFailedError
from aegis.core.hybrid import EmbeddingRoute, HybridConfig
from aegis.core.llm import ModelMessage, ModelRequest
from aegis.core.rag import DocumentMetadata, ReadGrants
from aegis.llm.fake import FakeCompletion, FakeLLMProvider
from aegis.rag import (
    ContextBuilder,
    DocumentIngestor,
    ExtractiveAnswerVerifier,
    HybridRetriever,
    InMemoryDocumentStore,
    TermCoverageReranker,
)
from aegis.rag.answers import EXTRACTIVE_ANSWER_INSTRUCTION
from apps.adapters.ollama_embeddings import OllamaEmbeddingProvider

AT = datetime(2026, 6, 1, tzinfo=UTC)


@dataclass
class Pipeline:
    store: InMemoryDocumentStore
    reader: Principal
    admin: Principal
    retriever: HybridRetriever
    inputs: list[tuple[str, ...]]
    entered: asyncio.Event
    client: httpx.AsyncClient


@asynccontextmanager
async def pipeline(mode: str = "success") -> AsyncIterator[Pipeline]:
    store = InMemoryDocumentStore()
    admin = Principal(
        user_id="admin",
        tenant_id="a",
        roles=(Role.ADMIN,),
        scopes=("rag:ingest", "rag:manage_acl"),
        policy_version="p1",
    )
    reader = Principal(
        user_id="reader",
        tenant_id="a",
        roles=(Role.VIEWER,),
        scopes=("rag:read",),
        policy_version="p1",
    )
    for identity, tenant, text, roles, begin, end in [
        ("public", "a", "repayment guide", (Role.VIEWER,), AT - timedelta(days=10), None),
        ("private", "a", "PRIVATE_CANARY", (Role.ANALYST,), AT - timedelta(days=10), None),
        ("foreign", "b", "FOREIGN_CANARY", (Role.VIEWER,), AT - timedelta(days=10), None),
        ("future", "a", "FUTURE_CANARY", (Role.VIEWER,), AT + timedelta(days=1), None),
        ("expired", "a", "EXPIRED_CANARY", (Role.VIEWER,), AT - timedelta(days=10), AT),
    ]:
        metadata = DocumentMetadata(
            tenant_id=tenant,
            document_id=identity,
            version="v1",
            title="Synthetic",
            source_ref=f"fixture:{identity}",
            media_type="text/plain",
            effective_from=begin,
            effective_until=end,
            reader_roles=roles,
        )
        DocumentIngestor(store).ingest(
            metadata, text.encode(), admin.model_copy(update={"tenant_id": tenant})
        )
    model = EmbeddingModel(
        provider="ollama", name="synthetic-embed", revision="fixture-v1", dimensions=2
    )
    inputs: list[tuple[str, ...]] = []
    entered = asyncio.Event()

    async def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/embed"
        payload = json.loads(request.content)
        assert payload["truncate"] is False and payload["dimensions"] == 2
        batch = tuple(payload["input"])
        assert set(batch) <= {"repayment guide", "debt"}, "Denied text reached adapter"
        inputs.append(batch)
        if batch == ("debt",):
            entered.set()
            if mode == "timeout":
                raise httpx.ReadTimeout("PRIVATE_CANARY", request=request)
            if mode == "revoke":
                store.update_read_access("public", "v1", ReadGrants(), admin)
            if mode == "cancel":
                await asyncio.Event().wait()
        vectors = [[1.0, 0.0] for _ in batch]
        if mode == "invalid" and batch == ("debt",):
            vectors = [[0.0, 0.0]]
        return httpx.Response(
            200, json={"model": model.name, "embeddings": vectors, "prompt_eval_count": 7}
        )

    async with httpx.AsyncClient(
        base_url="http://synthetic.test", transport=httpx.MockTransport(respond)
    ) as client:
        retriever = HybridRetriever(
            store,
            OllamaEmbeddingProvider(client, model),
            HybridConfig(model=model, allowed_routes=(EmbeddingRoute(tenant_id="a", model=model),)),
        )
        yield Pipeline(store, reader, admin, retriever, inputs, entered, client)


async def context(p: Pipeline) -> tuple[ContextBuilder, ContextBundle]:
    result = await p.retriever.search("debt", p.reader, AT)
    builder = ContextBuilder(p.store, TermCoverageReranker())
    bundle = await builder.build(
        "debt", tuple(hit.evidence.citation for hit in result.hits), p.reader, AT
    )
    return builder, bundle


def draft(bundle: ContextBundle) -> AnswerDraft:
    item = bundle.items[0]
    return AnswerDraft(
        context_hash=bundle.content_hash,
        status="ANSWER",
        quotes=(
            QuoteDraft(
                source_label=item.label,
                start_char=item.evidence.chunk.start_char,
                end_char=item.evidence.chunk.end_char,
                text=item.evidence.chunk.text,
            ),
        ),
    )


async def complete(p: Pipeline, generated: list[ModelRequest]) -> ExtractiveAnswer:
    builder, bundle = await context(p)
    verifier = ExtractiveAnswerVerifier(builder)
    data = verifier.prepare(bundle, p.reader, AT)
    assert data is not None
    provider = FakeLLMProvider([FakeCompletion(text=draft(bundle).model_dump_json())])
    try:
        response = await provider.generate(
            ModelRequest(
                model="synthetic-generation",
                messages=(
                    ModelMessage(role="developer", content=EXTRACTIVE_ANSWER_INSTRUCTION),
                    data,
                ),
            )
        )
    finally:
        generated.extend(provider.requests)
    answer = verifier.verify(bundle, verifier.parse(response.messages[0].content), p.reader, AT)
    return verifier.publish(answer, bundle, p.reader, AT)


@pytest.mark.asyncio
async def test_native_embedding_to_context_to_excerpt_preserves_policy_and_current_citations() -> (
    None
):
    async with pipeline() as p:
        generated: list[ModelRequest] = []
        answer = await complete(p, generated)
        assert (
            answer.quotes[0].text == "repayment guide"
            and answer.quotes[0].citation.tenant_id == "a"
        )
        assert answer.quotes[0].citation == p.store.search("repayment", p.reader, AT)[0].citation
        assert p.inputs == [("repayment guide",), ("debt",)] and len(generated) == 1
        assert generated[0].messages[0].content == EXTRACTIVE_ANSWER_INSTRUCTION


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode,error_type",
    [
        ("timeout", OperationTimeoutError),
        ("invalid", VerificationFailedError),
        ("revoke", ForbiddenError),
    ],
)
async def test_second_embedding_failure_blocks_later_stages_and_partial_cache(
    mode: str, error_type: type[Exception]
) -> None:
    async with pipeline(mode) as p:
        generated: list[ModelRequest] = []
        with pytest.raises(error_type) as failure:
            await complete(p, generated)
        assert p.inputs == [("repayment guide",), ("debt",)]
        assert failure.value.usage.llm_calls == 2 and failure.value.usage.cost_usd is None
        if mode != "timeout":
            assert failure.value.usage.input_tokens == 14
        assert not p.retriever._cache and not generated and not p.client.is_closed
        assert "PRIVATE_CANARY" not in str(failure.value.to_dict())


@pytest.mark.asyncio
async def test_cancel_after_document_embedding_does_not_commit_vectors_or_continue() -> None:
    async with pipeline("cancel") as p:
        generated: list[ModelRequest] = []
        task = asyncio.create_task(complete(p, generated))
        await asyncio.wait_for(p.entered.wait(), 1.0)
        assert p.inputs == [("repayment guide",), ("debt",)]
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not p.retriever._cache and not generated and not p.client.is_closed


@pytest.mark.asyncio
async def test_regrant_does_not_revalidate_old_bundle_or_published_record() -> None:
    async with pipeline() as p:
        builder, old = await context(p)
        verifier = ExtractiveAnswerVerifier(builder)
        answer = verifier.verify(old, draft(old), p.reader, AT)
        p.store.update_read_access("public", "v1", ReadGrants(), p.admin)
        with pytest.raises(ForbiddenError):
            verifier.publish(answer, old, p.reader, AT)
        p.store.update_read_access("public", "v1", ReadGrants(reader_roles=(Role.VIEWER,)), p.admin)
        with pytest.raises(ForbiddenError):
            verifier.publish(answer, old, p.reader, AT)
        fresh_builder, fresh = await context(p)
        fresh_verifier = ExtractiveAnswerVerifier(fresh_builder)
        assert fresh.content_hash == old.content_hash and fresh.revision != old.revision
        assert p.inputs == [("repayment guide",), ("debt",), ("debt",)]  # Authorized vector reuse.
        with pytest.raises(VerificationFailedError):
            fresh_verifier.publish(answer, fresh, p.reader, AT)
        refreshed = fresh_verifier.verify(fresh, draft(fresh), p.reader, AT)
        assert refreshed.answer_hash != answer.answer_hash
