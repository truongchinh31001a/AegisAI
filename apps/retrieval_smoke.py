"""Synthetic tenant/time-aware lexical retrieval, citation resolution and ACL revocation."""

import json
from datetime import UTC, datetime

from aegis.core.contracts import Principal, Role
from aegis.core.errors import ForbiddenError
from aegis.core.rag import DocumentMetadata, ReadGrants
from aegis.rag import DocumentIngestor, InMemoryDocumentStore


def run_smoke() -> dict[str, object]:
    store = InMemoryDocumentStore()
    ingestor = DocumentIngestor(store)
    admin = Principal(
        user_id="synthetic-admin",
        tenant_id="tenant-a",
        roles=(Role.ADMIN,),
        scopes=("rag:ingest", "rag:manage_acl"),
        policy_version="synthetic-v1",
    )
    reader = Principal(
        user_id="synthetic-reader",
        tenant_id="tenant-a",
        roles=(Role.VIEWER,),
        scopes=("rag:read",),
        policy_version="synthetic-v1",
    )
    first = DocumentMetadata(
        tenant_id="tenant-a",
        document_id="synthetic-policy",
        version="v1",
        title="Synthetic policy",
        source_ref="fixture:policy",
        media_type="text/plain",
        effective_from=datetime(2026, 1, 1, tzinfo=UTC),
        effective_until=datetime(2026, 6, 1, tzinfo=UTC),
        reader_roles=(Role.VIEWER,),
    )
    second = first.model_copy(
        update={
            "version": "v2",
            "effective_from": datetime(2026, 6, 1, tzinfo=UTC),
            "effective_until": None,
        }
    )
    ingestor.ingest(first, b"Synthetic review window: seven days.", admin)
    ingestor.ingest(second, b"Synthetic review window: fourteen days.", admin)
    at = datetime(2026, 6, 1, tzinfo=UTC)
    hits = store.search("review window", reader, at)
    resolved = store.resolve(hits[0].citation, reader, at)
    store.update_read_access("synthetic-policy", "v2", ReadGrants(), admin)
    revoked = False
    try:
        store.resolve(hits[0].citation, reader, at)
    except ForbiddenError:
        revoked = True
    return {
        "hits": len(hits),
        "version": resolved.citation.version,
        "citation": resolved.citation.model_dump(mode="json"),
        "revoked": revoked,
        "after_revocation_hits": len(store.search("review window", reader, at)),
    }


def main() -> None:
    print(json.dumps(run_smoke(), ensure_ascii=True))


if __name__ == "__main__":
    main()
