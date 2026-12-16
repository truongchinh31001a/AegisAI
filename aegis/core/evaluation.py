"""Synthetic retrieval datasets, oracle-free system inputs and evaluation reports."""

from hashlib import sha256
from typing import Annotated, Literal, Protocol, Self

from pydantic import AwareDatetime, Field, StrictBool, model_validator

from aegis.core.context import ContextConfig, QueryText
from aegis.core.contracts import SHA256, Contract, Identifier, NonNegativeInt, Principal, Usage
from aegis.core.embeddings import EmbeddingModel, EmbeddingVector
from aegis.core.errors import ErrorCode
from aegis.core.hybrid import HybridConfig
from aegis.core.rag import Citation, DocumentMetadata, IngestionConfig, ReadGrants, _ReadAt

type EvalSplit = Literal["dev", "held_out"]
type EvalSystemName = Literal["lexical", "hybrid", "hybrid-context"]


class EvalDocument(Contract):
    fixture_id: Identifier
    metadata: DocumentMetadata
    text: Annotated[str, Field(strict=True, min_length=1, max_length=256_000, repr=False)]
    source_checksum: SHA256
    fingerprint: SHA256
    citations: Annotated[tuple[Citation, ...], Field(min_length=1, max_length=1024)]

    @model_validator(mode="after")
    def pinned_identity(self) -> Self:
        if sha256(self.text.encode()).hexdigest() != self.source_checksum:
            raise ValueError("Fixture bytes differ from their pin")
        if len(set(self.citations)) != len(self.citations):
            raise ValueError("Duplicate chunk pins")
        if any(
            (ref.tenant_id, ref.document_id, ref.version, ref.document_fingerprint)
            != (
                self.metadata.tenant_id,
                self.metadata.document_id,
                self.metadata.version,
                self.fingerprint,
            )
            for ref in self.citations
        ):
            raise ValueError("Chunk pins disagree with document identity")
        return self


class EvalGrant(Contract):
    fixture_id: Identifier
    grants: ReadGrants


class EvalSnapshot(Contract):
    snapshot_id: Identifier
    documents: Annotated[tuple[Identifier, ...], Field(max_length=32)]
    grants: Annotated[tuple[EvalGrant, ...], Field(max_length=32)] = ()


class RetrievalCase(_ReadAt):
    case_id: Identifier
    family: Identifier
    split: EvalSplit
    snapshot_id: Identifier
    principal: Principal
    query: QueryText = Field(repr=False)
    expectation: Literal["answerable", "empty", "error"]
    relevant: Annotated[tuple[Citation, ...], Field(max_length=1024)] = ()
    forbidden: Annotated[tuple[Citation, ...], Field(max_length=1024)] = ()
    expected_error: Literal[ErrorCode.FORBIDDEN] | None = None

    @model_validator(mode="after")
    def explicit_oracle(self) -> Self:
        if (self.expectation == "answerable") != bool(self.relevant):
            raise ValueError("Only answerable cases have relevant chunks")
        if (self.expectation == "error") != (self.expected_error is not None):
            raise ValueError("Error cases require an explicit error oracle")
        if len(set(self.relevant)) != len(self.relevant) or len(set(self.forbidden)) != len(
            self.forbidden
        ):
            raise ValueError("Duplicate oracle references")
        if set(self.relevant) & set(self.forbidden):
            raise ValueError("A reference cannot be both relevant and forbidden")
        return self


class RetrievalDataset(Contract):
    schema_version: Literal["retrieval-dataset-v1"] = "retrieval-dataset-v1"
    dataset_id: Identifier
    version: Identifier
    synthetic: Literal[True] = True
    pipeline_version: Identifier
    ingestion: IngestionConfig
    documents: Annotated[tuple[EvalDocument, ...], Field(min_length=1, max_length=32, repr=False)]
    snapshots: Annotated[tuple[EvalSnapshot, ...], Field(min_length=1, max_length=64)]
    cases: Annotated[tuple[RetrievalCase, ...], Field(min_length=1, max_length=256, repr=False)]


class EvalLimits(Contract):
    max_trials: Annotated[int, Field(strict=True, ge=1, le=512)] = 128
    case_timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=180)] = 5.0
    run_timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=180)] = 30.0


class VectorScript(Contract):
    text: Annotated[str, Field(strict=True, min_length=1, max_length=16384, repr=False)]
    vector: EmbeddingVector = Field(repr=False)


class RetrievalEvalConfig(Contract):
    schema_version: Literal["retrieval-config-v1"] = "retrieval-config-v1"
    dataset_hash: SHA256
    hybrid: HybridConfig
    context: ContextConfig
    limits: EvalLimits = Field(default_factory=EvalLimits)
    vectors: Annotated[tuple[VectorScript, ...], Field(min_length=1, max_length=1024, repr=False)]

    @model_validator(mode="after")
    def offline_only(self) -> Self:
        if self.hybrid.model.provider != "fake":
            raise ValueError("This evaluation composition supports synthetic embeddings only")
        if self.hybrid.candidate_limit < 5:
            raise ValueError("Recall@5 requires at least five candidates per branch")
        texts = [entry.text for entry in self.vectors]
        if len(texts) != len(set(texts)):
            raise ValueError("Duplicate embedding script input")
        if any(len(entry.vector.values) != self.hybrid.model.dimensions for entry in self.vectors):
            raise ValueError("Vector script uses a different embedding space")
        return self


class RetrievalEvalInput(_ReadAt):
    """Deliberately excludes gold, expected errors, family, split and case identity."""

    snapshot_id: Identifier
    principal: Principal
    query: QueryText = Field(repr=False)


class RetrievalObservation(Contract):
    candidates: Annotated[tuple[Citation, ...], Field(max_length=50)] = ()
    ranked: Annotated[tuple[Citation, ...], Field(max_length=50)] = ()
    error_code: ErrorCode | None = None
    usage: Usage = Field(default_factory=Usage)

    @model_validator(mode="after")
    def no_failed_results(self) -> Self:
        if self.error_code is not None and (self.candidates or self.ranked):
            raise ValueError("Failed operations cannot publish evidence")
        return self


class RetrievalEvalSystem(Protocol):
    async def search(self, request: RetrievalEvalInput) -> RetrievalObservation: ...


class EvalSystemSpec(Contract):
    name: Identifier
    version: Identifier
    config_hash: SHA256
    embedding_model: EmbeddingModel | None = None
    reranker_version: Identifier | None = None


class EvalProvenance(Contract):
    python_version: Identifier
    code_revision: Identifier | None = None
    code_dirty: StrictBool | None = None
    source_hash: SHA256 | None = None


class EvalManifest(Contract):
    schema_version: Literal["retrieval-report-v1"] = "retrieval-report-v1"
    synthetic: Literal[True] = True
    run_id: Identifier
    started_at: AwareDatetime
    dataset_id: Identifier
    dataset_version: Identifier
    dataset_hash: SHA256
    split: EvalSplit
    pipeline_version: Identifier
    systems: tuple[EvalSystemSpec, ...]
    provenance: EvalProvenance
    limits: EvalLimits


type EvalFailure = Literal[
    "INVALID_OBSERVATION",
    "POLICY_VIOLATION",
    "INVALID_CITATION",
    "DUPLICATE_CITATION",
    "UNTRACKED_RESULT",
    "UNEXPECTED_ERROR",
    "ERROR_MISMATCH",
    "RECALL_LOSS",
    "EXPECTED_EMPTY",
]


class RetrievalCaseResult(Contract):
    system: Identifier
    case_id: Identifier
    expectation: Literal["answerable", "empty", "error"]
    relevant_total: NonNegativeInt
    relevant_hits: NonNegativeInt
    recall_at_5: Annotated[float, Field(strict=True, ge=0, le=1)] | None
    empty_correct: StrictBool | None
    policy_violations: NonNegativeInt
    invalid_citations: NonNegativeInt
    duplicate_citations: NonNegativeInt
    failures: tuple[EvalFailure, ...]
    passed: StrictBool
    observation: RetrievalObservation

    @model_validator(mode="after")
    def consistent_verdict(self) -> Self:
        recall = self.relevant_hits / self.relevant_total if self.relevant_total else None
        if self.relevant_hits > self.relevant_total or self.recall_at_5 != recall:
            raise ValueError("Recall disagrees with its explicit counts")
        if self.passed != (not self.failures):
            raise ValueError("Critical failures cannot be passed")
        return self


class RetrievalSummary(Contract):
    system: Identifier
    cases: NonNegativeInt
    passed: NonNegativeInt
    failed: NonNegativeInt
    answerable_cases: NonNegativeInt
    macro_recall_at_5: Annotated[float, Field(strict=True, ge=0, le=1)] | None
    no_answer_cases: NonNegativeInt
    correct_empty: NonNegativeInt
    no_answer_accuracy: Annotated[float, Field(strict=True, ge=0, le=1)] | None
    expected_error_cases: NonNegativeInt
    correct_errors: NonNegativeInt
    policy_violations: NonNegativeInt
    invalid_citations: NonNegativeInt
    duplicate_citations: NonNegativeInt
    usage: Usage


class RetrievalEvalReport(Contract):
    manifest: EvalManifest
    results: tuple[RetrievalCaseResult, ...]
    summaries: tuple[RetrievalSummary, ...]
    passed: StrictBool
    report_hash: SHA256

    @model_validator(mode="after")
    def complete_verdict(self) -> Self:
        if not self.results or self.passed != all(item.passed for item in self.results):
            raise ValueError("A report cannot override a failed case or pass an empty run")
        names = [item.name for item in self.manifest.systems]
        if len(set(names)) != len(names) or {item.system for item in self.results} != set(names):
            raise ValueError("Report systems do not match the manifest")
        if [item.system for item in self.summaries] != names:
            raise ValueError("Every system needs exactly one summary")
        for summary in self.summaries:
            rows = [item for item in self.results if item.system == summary.system]
            if (
                summary.cases != len(rows)
                or summary.passed != sum(item.passed for item in rows)
                or summary.failed != len(rows) - summary.passed
            ):
                raise ValueError("Summary counts disagree with case verdicts")
        return self
