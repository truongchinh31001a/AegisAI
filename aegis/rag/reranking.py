"""Deterministic local lexical coverage baseline, not a learned relevance model."""

from aegis.core.context import RerankRequest, RerankResponse, RerankScore
from aegis.core.contracts import validate_contract
from aegis.rag.retrieval import terms


class TermCoverageReranker:
    async def rerank(self, request: RerankRequest) -> RerankResponse:
        request = validate_contract(RerankRequest, request)
        wanted = terms(request.query)
        return RerankResponse(
            reranker="local-term-coverage-v1",
            scores=tuple(
                RerankScore(
                    candidate_index=index,
                    score=(
                        len(wanted & terms(candidate.chunk.text)) / len(wanted) if wanted else 0.0
                    ),
                )
                for index, candidate in enumerate(request.candidates)
            ),
        )
