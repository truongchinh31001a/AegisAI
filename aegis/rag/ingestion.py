"""Deterministic UTF-8 ingestion and character windows for trusted synthetic input."""

import hashlib
from codecs import BOM_UTF8

from pydantic import ValidationError

from aegis.core.contracts import Principal, Role, validate_contract
from aegis.core.errors import (
    AegisError,
    ForbiddenError,
    InternalError,
    InvalidInputError,
    VerificationFailedError,
)
from aegis.core.json import canonical_json
from aegis.core.rag import (
    DocumentChunk,
    DocumentMetadata,
    DocumentPublisher,
    IngestionConfig,
    IngestReceipt,
    PreparedDocument,
)

PIPELINE_VERSION = "utf8-char-window-v1"


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _fingerprint(
    metadata: DocumentMetadata, config: IngestionConfig, source_checksum: str, text_checksum: str
) -> str:
    return _digest(
        canonical_json(
            {
                "metadata": metadata.model_dump(mode="json"),
                "config": config.model_dump(mode="json"),
                "pipeline_version": PIPELINE_VERSION,
                "source_checksum": source_checksum,
                "text_checksum": text_checksum,
            }
        ).encode("utf-8")
    )


def _chunks(text: str, config: IngestionConfig, fingerprint: str) -> tuple[DocumentChunk, ...]:
    result: list[DocumentChunk] = []
    stride = config.chunk_size_chars - config.overlap_chars
    for start in range(0, len(text), stride):
        end = min(start + config.chunk_size_chars, len(text))
        value = text[start:end]
        if value.strip():
            if len(result) >= config.max_chunks:
                raise InvalidInputError()
            checksum = _digest(value.encode("utf-8"))
            identity = _digest(
                canonical_json(
                    {
                        "document": fingerprint,
                        "start_char": start,
                        "end_char": end,
                        "checksum": checksum,
                    }
                ).encode("utf-8")
            )
            result.append(
                DocumentChunk(
                    chunk_id="chunk-" + identity,
                    index=len(result),
                    start_char=start,
                    end_char=end,
                    text=value,
                    checksum=checksum,
                )
            )
        if end == len(text):
            break
    if not result:
        raise InvalidInputError()
    return tuple(result)


def prepare_document(
    metadata: DocumentMetadata,
    source: bytes,
    config: IngestionConfig | None = None,
) -> PreparedDocument:
    """Pure transformation of caller-owned bytes, never a file/URL fetch or corpus read."""
    metadata = validate_contract(DocumentMetadata, metadata)
    config = validate_contract(IngestionConfig, config if config is not None else IngestionConfig())
    if not isinstance(source, bytes) or not source or len(source) > config.max_source_bytes:
        raise InvalidInputError()
    try:
        text = source.decode("utf-8-sig", errors="strict")
        if not text.strip() or any(
            ord(char) < 32 and char not in "\t\r\n" or ord(char) == 127 for char in text
        ):
            raise ValueError("Unsupported empty or binary-like content")
        source_checksum, text_checksum = _digest(source), _digest(text.encode("utf-8"))
        fingerprint = _fingerprint(metadata, config, source_checksum, text_checksum)
        return PreparedDocument(
            metadata=metadata,
            config=config,
            pipeline_version=PIPELINE_VERSION,
            source_checksum=source_checksum,
            text_checksum=text_checksum,
            fingerprint=fingerprint,
            text=text,
            chunks=_chunks(text, config, fingerprint),
        )
    except (ValueError, TypeError, RecursionError):
        raise InvalidInputError() from None


def validate_prepared(document: PreparedDocument) -> PreparedDocument:
    """Reject forged/inconsistent bundles before a publisher changes its state."""
    checked = validate_contract(PreparedDocument, document)
    try:
        encoded = checked.text.encode("utf-8")
        # UTF-8 decoding preserves bytes except for one optional leading BOM.
        # Reconstruct either possible source and rerun preparation, so bounds,
        # checksums, metadata, offsets and IDs are checked together before commit.
        for source in (encoded, BOM_UTF8 + encoded):
            if _digest(source) == checked.source_checksum:
                expected = prepare_document(checked.metadata, source, checked.config)
                if expected == checked:
                    return expected
        raise ValueError("Inconsistent prepared document")
    except (ValueError, TypeError, RecursionError):
        raise InvalidInputError() from None


class DocumentIngestor:
    def __init__(self, publisher: DocumentPublisher, config: IngestionConfig | None = None) -> None:
        self._publisher = publisher
        self._config = validate_contract(
            IngestionConfig, config if config is not None else IngestionConfig()
        )

    def ingest(
        self, metadata: DocumentMetadata, source: bytes, principal: Principal
    ) -> IngestReceipt:
        metadata = validate_contract(DocumentMetadata, metadata)
        principal = validate_contract(Principal, principal)
        if (
            metadata.tenant_id != principal.tenant_id
            or Role.ADMIN not in principal.roles
            or "rag:ingest" not in principal.scopes
        ):
            raise ForbiddenError()
        document = prepare_document(metadata, source, self._config)
        try:
            try:
                receipt = IngestReceipt.model_validate(self._publisher.publish(document))
            except ValidationError:
                raise VerificationFailedError() from None
            expected = IngestReceipt(
                tenant_id=metadata.tenant_id,
                document_id=metadata.document_id,
                version=metadata.version,
                fingerprint=document.fingerprint,
                source_checksum=document.source_checksum,
                text_checksum=document.text_checksum,
                chunk_ids=tuple(chunk.chunk_id for chunk in document.chunks),
                created=receipt.created,
            )
            if receipt != expected:
                raise VerificationFailedError()
            return receipt
        except AegisError:
            raise
        except Exception:
            raise InternalError() from None
