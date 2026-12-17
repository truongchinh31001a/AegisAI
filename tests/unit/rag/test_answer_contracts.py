import hashlib

import pytest
from pydantic import ValidationError

from aegis.core.answers import AnswerDraft, AnswerLimits, CitedExcerpt, ExtractiveAnswer, QuoteDraft
from aegis.core.json import canonical_json
from aegis.core.rag import Citation


def excerpt() -> CitedExcerpt:
    text = "PRIVATE_CANARY"
    return CitedExcerpt(
        source_label="S1",
        start_char=10,
        end_char=24,
        text=text,
        citation=Citation(
            tenant_id="a",
            document_id="doc",
            version="v1",
            document_fingerprint="a" * 64,
            chunk_id="chunk",
            checksum="b" * 64,
        ),
        quote_checksum=hashlib.sha256(text.encode()).hexdigest(),
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"source_label": "S0"},
        {"source_label": "S51"},
        {"source_label": "system"},
        {"start_char": True},
        {"start_char": -1},
        {"end_char": 1_000_001},
        {"end_char": 10},
        {"end_char": 20},
        {"text": " " * 14},
        {"text": "x" * 8193},
    ],
)
def test_quote_bounds_are_strict(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        QuoteDraft.model_validate(
            {
                "source_label": "S1",
                "start_char": 10,
                "end_char": 24,
                "text": "PRIVATE_CANARY",
                **changes,
            }
        )


@pytest.mark.parametrize(
    "changes",
    [
        {"max_input_chars": 0},
        {"max_response_chars": 131073},
        {"max_quotes": 0},
        {"max_quotes": 33},
        {"max_quotes": True},
        {"max_quoted_chars": 65537},
    ],
)
def test_answer_limits_are_bounded(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        AnswerLimits.model_validate(changes)


def test_draft_excludes_prose_and_forced_answer_without_quotes() -> None:
    quote = QuoteDraft(source_label="S1", start_char=0, end_char=5, text="alpha")
    for changes in [
        {"quotes": ()},
        {"status": "ABSTAIN"},
        {"summary": "Unsupported claim"},
        {"context_hash": "bad"},
        {"quotes": (quote,) * 33},
    ]:
        with pytest.raises(ValidationError):
            AnswerDraft.model_validate(
                {"context_hash": "0" * 64, "status": "ANSWER", "quotes": (quote,), **changes}
            )
    assert AnswerDraft(context_hash="0" * 64, status="ABSTAIN").quotes == ()


def test_cited_excerpt_hash_roundtrip_and_private_reprs() -> None:
    quote = excerpt()
    assert CitedExcerpt.model_validate_json(quote.model_dump_json()) == quote
    assert "PRIVATE_CANARY" not in repr(quote)
    with pytest.raises(ValidationError):
        CitedExcerpt.model_validate(quote.model_copy(update={"quote_checksum": "0" * 64}))
    draft = AnswerDraft(
        context_hash="0" * 64,
        status="ANSWER",
        quotes=(QuoteDraft(**quote.model_dump(exclude={"citation", "quote_checksum"})),),
    )
    assert "PRIVATE_CANARY" not in repr(draft)


def test_result_hash_and_state_invariants() -> None:
    payload = {
        "verifier_version": "exact-source-excerpts-v1",
        "tenant_id": "a",
        "principal_fingerprint": "0" * 64,
        "revision": 1,
        "context_hash": "1" * 64,
        "as_of": "2026-06-01T00:00:00Z",
        "state": "EXTRACTED",
        "reason": "SOURCE_EXCERPTS",
        "selection_reasons": [],
        "quotes": [excerpt().model_dump(mode="json")],
    }
    payload["answer_hash"] = hashlib.sha256(canonical_json(payload).encode()).hexdigest()
    answer = ExtractiveAnswer.model_validate_json(canonical_json(payload))
    assert ExtractiveAnswer.model_validate_json(answer.model_dump_json()) == answer
    assert "PRIVATE_CANARY" not in repr(answer)
    for changes in [
        {"answer_hash": "0" * 64},
        {"state": "ABSTAIN"},
        {"state": "PARTIAL"},
        {"quotes": ()},
        {"reason": "DRAFT_ABSTAINED"},
        {"selection_reasons": ("SOURCE_LIMIT",)},
    ]:
        with pytest.raises(ValidationError):
            ExtractiveAnswer.model_validate(answer.model_copy(update=changes))
