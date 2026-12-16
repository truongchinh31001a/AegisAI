"""Offline document ingestion foundation; retrieval is not implemented yet."""

from aegis.rag.ingestion import DocumentIngestor, prepare_document
from aegis.rag.memory import InMemoryDocumentStore

__all__ = ["DocumentIngestor", "InMemoryDocumentStore", "prepare_document"]
