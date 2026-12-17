"""Exact source-excerpt drafts/results; no free-form claim-verification contract."""

from datetime import datetime
from hashlib import sha256
from typing import Annotated, Literal, Protocol, Self

from pydantic import Field, StringConstraints, model_validator

from aegis.core.context import ContextBundle, ContextReason
from aegis.core.contracts import SHA256, Contract, Identifier, NonNegativeInt, Principal
from aegis.core.json import canonical_json
from aegis.core.llm import ModelMessage
from aegis.core.rag import Citation, _ReadAt

type SourceLabel = Annotated[
    str, StringConstraints(strict=True, pattern=r"^S(?:[1-9]|[1-4][0-9]|50)$")
]
type SourceOffset = Annotated[int, Field(strict=True, ge=0, le=1_000_000)]
type QuoteText = Annotated[
    str, StringConstraints(strict=True, min_length=1, max_length=8192, pattern=r"\S")
]


class ContextMaterializer(Protocol):
    def materialize(
        self, bundle: ContextBundle, principal: Principal, as_of: datetime
    ) -> ModelMessage | None: ...


class AnswerLimits(Contract):
    max_input_chars: Annotated[int, Field(strict=True, ge=1, le=131072)] = 32768
    max_response_chars: Annotated[int, Field(strict=True, ge=1, le=131072)] = 32768
    max_quotes: Annotated[int, Field(strict=True, ge=1, le=32)] = 8
    max_quoted_chars: Annotated[int, Field(strict=True, ge=1, le=65536)] = 8192


class QuoteDraft(Contract):
    source_label: SourceLabel
    start_char: SourceOffset
    end_char: SourceOffset
    text: QuoteText = Field(repr=False)

    @model_validator(mode="after")
    def exact_span_size(self) -> Self:
        if self.end_char <= self.start_char or self.end_char - self.start_char != len(self.text):
            raise ValueError("Quote text must match the declared absolute source span")
        return self


class AnswerDraft(Contract):
    context_hash: SHA256
    status: Literal["ANSWER", "ABSTAIN"]
    quotes: Annotated[tuple[QuoteDraft, ...], Field(max_length=32, repr=False)] = ()

    @model_validator(mode="after")
    def explicit_extraction(self) -> Self:
        if (self.status == "ANSWER") != bool(self.quotes):
            raise ValueError("Answers require quotes; abstentions must contain none")
        return self


class CitedExcerpt(QuoteDraft):
    citation: Citation
    quote_checksum: SHA256

    @model_validator(mode="after")
    def exact_quote_checksum(self) -> Self:
        if sha256(self.text.encode()).hexdigest() != self.quote_checksum:
            raise ValueError("Quote checksum differs from excerpt text")
        return self


class ExtractiveAnswer(_ReadAt):
    """A checked extraction, not TaskState.SUCCEEDED or a verified semantic answer."""

    verifier_version: Literal["exact-source-excerpts-v1"] = "exact-source-excerpts-v1"
    tenant_id: Identifier
    principal_fingerprint: SHA256
    revision: NonNegativeInt
    context_hash: SHA256
    state: Literal["EXTRACTED", "PARTIAL", "ABSTAIN"]
    reason: Literal["SOURCE_EXCERPTS", "CONTEXT_PARTIAL", "NO_SOURCES", "DRAFT_ABSTAINED"]
    selection_reasons: tuple[ContextReason, ...]
    quotes: Annotated[tuple[CitedExcerpt, ...], Field(max_length=32, repr=False)]
    answer_hash: SHA256

    @model_validator(mode="after")
    def consistent_extraction(self) -> Self:
        if self.state == "ABSTAIN":
            if self.quotes or self.reason not in {"NO_SOURCES", "DRAFT_ABSTAINED"}:
                raise ValueError("Abstention cannot publish excerpts")
        elif not self.quotes:
            raise ValueError("An extraction requires source excerpts")
        if self.state == "EXTRACTED" and (
            self.reason != "SOURCE_EXCERPTS" or self.selection_reasons
        ):
            raise ValueError("Complete extraction cannot discard a partial-context caveat")
        if self.state == "PARTIAL" and (
            self.reason != "CONTEXT_PARTIAL" or not self.selection_reasons
        ):
            raise ValueError("Partial extraction requires selection caveats")
        expected = sha256(
            canonical_json(self.model_dump(mode="json", exclude={"answer_hash"})).encode()
        ).hexdigest()
        if expected != self.answer_hash:
            raise ValueError("Answer hash differs from its declared payload")
        return self
