"""Explicit offline retrieval evaluation; packaged synthetic fixtures, no live provider."""

import argparse
import asyncio
import hashlib
import json
import platform
import subprocess
from collections.abc import Sequence
from decimal import Decimal
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import cast

from pydantic import ValidationError

from aegis.core.contracts import Principal, Role, Usage, validate_contract
from aegis.core.errors import AegisError, InvalidInputError, VerificationFailedError
from aegis.core.evaluation import (
    EvalDocument,
    EvalProvenance,
    EvalSnapshot,
    EvalSplit,
    EvalSystemName,
    EvalSystemSpec,
    RetrievalDataset,
    RetrievalEvalConfig,
    RetrievalEvalInput,
    RetrievalEvalReport,
    RetrievalObservation,
)
from aegis.core.json import canonical_json, parse_json
from aegis.core.rag import IngestionConfig
from aegis.evaluation import RetrievalEvaluationRunner, validate_dataset
from aegis.evaluation.datasets import content_hash
from aegis.rag import (
    ContextBuilder,
    DocumentIngestor,
    HybridRetriever,
    InMemoryDocumentStore,
    TermCoverageReranker,
    prepare_document,
)
from aegis.rag.embeddings import FakeEmbeddingProvider
from aegis.rag.retrieval import evidence

DATASET_NAME = "retrieval_smoke_v1.json"
CONFIG_NAME = "retrieval_smoke_v1.json"
SYSTEM_VERSION = "synthetic-retrieval-p205-v1"


def _json_input(kind: str, name: str, path: Path | None) -> object:
    try:
        if path is not None:
            with path.open("rb") as stream:
                data = stream.read(4_000_001)
        else:
            resource = files("aegis.evaluation").joinpath("data", kind, name)
            try:
                data = resource.read_bytes()
            except FileNotFoundError:
                data = (Path(__file__).resolve().parents[1] / "evals" / kind / name).read_bytes()
        if len(data) > 4_000_000:
            raise InvalidInputError()
        return parse_json(data.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        raise InvalidInputError() from None


def load_inputs(
    dataset_path: Path | None = None, config_path: Path | None = None
) -> tuple[RetrievalDataset, RetrievalEvalConfig]:
    try:
        # Parse strictly for duplicate/nonfinite rejection, then retain JSON-mode
        # datetime semantics for contracts whose Python inputs require datetime.
        dataset = validate_dataset(
            RetrievalDataset.model_validate_json(
                canonical_json(_json_input("datasets", DATASET_NAME, dataset_path))
            )
        )
        config = RetrievalEvalConfig.model_validate_json(
            canonical_json(_json_input("configs", CONFIG_NAME, config_path))
        )
    except ValidationError:
        raise InvalidInputError() from None
    if content_hash(dataset) != config.dataset_hash:
        raise VerificationFailedError()
    return dataset, config


def _admin(tenant: str) -> Principal:
    return Principal(
        user_id="synthetic-eval-admin",
        tenant_id=tenant,
        roles=(Role.ADMIN,),
        scopes=("rag:ingest", "rag:manage_acl"),
        policy_version="synthetic-policy-v1",
    )


class FixtureRetrievalSystem:
    """Receives a corpus/config only, never relevance or expected-outcome labels."""

    def __init__(
        self,
        documents: tuple[EvalDocument, ...],
        snapshots: tuple[EvalSnapshot, ...],
        ingestion: IngestionConfig,
        pipeline_version: str,
        config: RetrievalEvalConfig,
        name: EvalSystemName,
    ) -> None:
        self._documents = {doc.fixture_id: doc for doc in documents}
        self._snapshots = {snap.snapshot_id: snap for snap in snapshots}
        self._ingestion = validate_contract(IngestionConfig, ingestion)
        self._config = validate_contract(RetrievalEvalConfig, config)
        self._name = name
        if name not in {"lexical", "hybrid", "hybrid-context"}:
            raise InvalidInputError()
        for doc in documents:
            actual = prepare_document(doc.metadata, doc.text.encode(), self._ingestion)
            if (
                actual.pipeline_version != pipeline_version
                or actual.source_checksum != doc.source_checksum
                or actual.fingerprint != doc.fingerprint
                or tuple(evidence(actual, chunk).citation for chunk in actual.chunks)
                != doc.citations
            ):
                raise VerificationFailedError()

    async def search(self, request: RetrievalEvalInput) -> RetrievalObservation:
        request = validate_contract(RetrievalEvalInput, request)
        snapshot = self._snapshots.get(request.snapshot_id)
        if snapshot is None:
            raise InvalidInputError()
        store = InMemoryDocumentStore()
        for identity in snapshot.documents:
            doc = self._documents[identity]
            DocumentIngestor(store, self._ingestion).ingest(
                doc.metadata, doc.text.encode(), _admin(doc.metadata.tenant_id)
            )
        for item in snapshot.grants:
            meta = self._documents[item.fixture_id].metadata
            store.update_read_access(
                meta.document_id, meta.version, item.grants, _admin(meta.tenant_id)
            )
        usage = Usage(
            llm_calls=0,
            tool_calls=0,
            input_tokens=0,
            output_tokens=0,
            total_tokens=0,
            cost_usd=Decimal(0),
        )
        try:
            if self._name == "lexical":
                hits = store.search(request.query, request.principal, request.as_of, k=5)
                refs = tuple(hit.citation for hit in hits)
                return RetrievalObservation(candidates=refs, ranked=refs, usage=usage)
            provider = FakeEmbeddingProvider(
                self._config.hybrid.model,
                {item.text: item.vector.values for item in self._config.vectors},
            )
            result = await HybridRetriever(store, provider, self._config.hybrid).search(
                request.query,
                request.principal,
                request.as_of,
                k=self._config.hybrid.candidate_limit if self._name == "hybrid-context" else 5,
            )
            usage = result.usage
            refs = tuple(hit.evidence.citation for hit in result.hits)
            if self._name == "hybrid":
                return RetrievalObservation(candidates=refs, ranked=refs, usage=usage)
            builder = ContextBuilder(store, TermCoverageReranker(), self._config.context)
            bundle = await builder.build(request.query, refs, request.principal, request.as_of)
            data = builder.materialize(bundle, request.principal, request.as_of)
            ranked = (
                tuple(item.evidence.citation for item in bundle.items) if data is not None else ()
            )
            return RetrievalObservation(candidates=refs, ranked=ranked, usage=usage)
        except AegisError as error:
            return RetrievalObservation(
                error_code=error.code, usage=error.usage if error.usage is not None else usage
            )


def provenance() -> EvalProvenance:
    sources: list[tuple[str, str]] = []

    def walk(node: Traversable, prefix: str) -> None:
        for child in sorted(node.iterdir(), key=lambda item: item.name):
            path = f"{prefix}/{child.name}"
            if child.is_dir() and child.name != "__pycache__":
                walk(child, path)
            elif child.is_file() and child.name.endswith(".py"):
                sources.append((path, hashlib.sha256(child.read_bytes()).hexdigest()))

    for package in ("aegis", "apps"):
        walk(files(package), package)
    revision = None
    dirty = None
    source_root = Path(__file__).resolve().parents[1]
    try:
        git_root = subprocess.run(
            ["git", "-C", str(source_root), "rev-parse", "--show-toplevel"],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip()
        if Path(git_root).resolve() == source_root:
            revision = subprocess.run(
                ["git", "-C", str(source_root), "rev-parse", "HEAD"],
                check=True,
                capture_output=True,
                text=True,
                timeout=5,
            ).stdout.strip()
            dirty = bool(
                subprocess.run(
                    [
                        "git",
                        "-C",
                        str(source_root),
                        "status",
                        "--porcelain",
                        "--untracked-files=normal",
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=5,
                ).stdout.strip()
            )
    except (OSError, subprocess.SubprocessError):
        pass
    return EvalProvenance(
        python_version=platform.python_version(),
        code_revision=revision,
        code_dirty=dirty,
        source_hash=hashlib.sha256(canonical_json(sources).encode()).hexdigest(),
    )


async def run_evaluation(
    dataset: RetrievalDataset,
    config: RetrievalEvalConfig,
    names: Sequence[EvalSystemName] = ("hybrid-context",),
    split: EvalSplit = "dev",
) -> RetrievalEvalReport:
    dataset = validate_dataset(dataset)
    config = validate_contract(RetrievalEvalConfig, config)
    if content_hash(dataset) != config.dataset_hash:
        raise VerificationFailedError()
    systems = [
        (
            EvalSystemSpec(
                name=name,
                version=SYSTEM_VERSION,
                config_hash=content_hash(config),
                embedding_model=config.hybrid.model if name != "lexical" else None,
                reranker_version="local-term-coverage-v1" if name == "hybrid-context" else None,
            ),
            FixtureRetrievalSystem(
                dataset.documents,
                dataset.snapshots,
                dataset.ingestion,
                dataset.pipeline_version,
                config,
                name,
            ),
        )
        for name in names
    ]
    return await RetrievalEvaluationRunner().run(
        dataset, systems, provenance(), split=split, limits=config.limits
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Synthetic offline retrieval evaluation; not a live quality benchmark."
    )
    parser.add_argument("--dataset", type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument(
        "--systems",
        nargs="+",
        choices=("lexical", "hybrid", "hybrid-context"),
        default=["hybrid-context"],
    )
    parser.add_argument("--split", choices=("dev", "held_out"), default="dev")
    arguments = parser.parse_args()
    try:
        dataset, config = load_inputs(arguments.dataset, arguments.config)
        report = asyncio.run(
            run_evaluation(
                dataset,
                config,
                cast(Sequence[EvalSystemName], arguments.systems),
                cast(EvalSplit, arguments.split),
            )
        )
        print(report.model_dump_json())
        return 0 if report.passed else 1
    except AegisError as error:
        print(json.dumps({"error": error.to_dict()}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
