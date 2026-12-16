"""Pure lexical ranking of an already authorized, effective document snapshot."""

import heapq
import re
import unicodedata
from collections.abc import Iterable

from aegis.core.errors import InvalidInputError
from aegis.core.rag import Citation, DocumentChunk, EvidenceChunk, PreparedDocument


def terms(text: str) -> frozenset[str]:
    return frozenset(re.findall(r"[^\W_]+", unicodedata.normalize("NFC", text).casefold()))


def evidence(
    document: PreparedDocument, chunk: DocumentChunk, score: int | None = None
) -> EvidenceChunk:
    metadata = document.metadata
    return EvidenceChunk(
        citation=Citation(
            tenant_id=metadata.tenant_id,
            document_id=metadata.document_id,
            version=metadata.version,
            document_fingerprint=document.fingerprint,
            chunk_id=chunk.chunk_id,
            checksum=chunk.checksum,
        ),
        chunk=chunk,
        title=metadata.title,
        source_ref=metadata.source_ref,
        effective_from=metadata.effective_from,
        effective_until=metadata.effective_until,
        score=score,
    )


def rank_documents(
    documents: Iterable[PreparedDocument], query: str, k: int
) -> tuple[EvidenceChunk, ...]:
    wanted = terms(query)
    if not wanted:
        raise InvalidInputError()

    def matches() -> Iterable[tuple[int, str, str, int, str, PreparedDocument, DocumentChunk]]:
        for document in documents:
            for chunk in document.chunks:
                score = len(wanted & terms(chunk.text))
                if score:
                    yield (
                        -score,
                        document.metadata.document_id,
                        document.metadata.version,
                        chunk.index,
                        chunk.chunk_id,
                        document,
                        chunk,
                    )

    # Metadata tie-breakers precede model objects; chunk IDs are unique within
    # the authorized snapshot. No title/ACL/body from denied versions enters here.
    best = heapq.nsmallest(k, matches(), key=lambda item: item[:5])
    return tuple(evidence(item[5], item[6], -item[0]) for item in best)
