"""In-memory atomic publication adapter, not a public reader or durable database."""

from threading import Lock

from aegis.core.errors import InvalidInputError
from aegis.core.json import canonical_json
from aegis.core.rag import IngestReceipt, PreparedDocument
from aegis.rag.ingestion import validate_prepared


class InMemoryDocumentStore:
    def __init__(self) -> None:
        self._versions: dict[tuple[str, str, str], str] = {}
        self._lock = Lock()

    @property
    def document_count(self) -> int:
        """Internal/test diagnostic; this is not a tenant-scoped API endpoint."""
        with self._lock:
            return len(self._versions)

    def publish(self, document: PreparedDocument) -> IngestReceipt:
        document = validate_prepared(document)
        encoded = canonical_json(document.model_dump(mode="json"))
        key = (
            document.metadata.tenant_id,
            document.metadata.document_id,
            document.metadata.version,
        )
        with self._lock:
            previous = self._versions.get(key)
            if previous is not None and previous != encoded:
                raise InvalidInputError()
            created = previous is None
            if created:
                self._versions[key] = encoded
        return IngestReceipt(
            tenant_id=key[0],
            document_id=key[1],
            version=key[2],
            fingerprint=document.fingerprint,
            source_checksum=document.source_checksum,
            text_checksum=document.text_checksum,
            chunk_ids=tuple(chunk.chunk_id for chunk in document.chunks),
            created=created,
        )
