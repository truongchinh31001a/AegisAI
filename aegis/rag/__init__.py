"""Versioned ingestion, authorized retrieval and citation-based context assembly."""

from aegis.rag.answers import ExtractiveAnswerVerifier
from aegis.rag.context import ContextBuilder
from aegis.rag.hybrid import HybridRetriever
from aegis.rag.ingestion import DocumentIngestor, prepare_document
from aegis.rag.memory import InMemoryDocumentStore
from aegis.rag.reranking import TermCoverageReranker

__all__ = [
    "ContextBuilder",
    "DocumentIngestor",
    "ExtractiveAnswerVerifier",
    "HybridRetriever",
    "InMemoryDocumentStore",
    "TermCoverageReranker",
    "prepare_document",
]
