"""Deterministic scripted provider for offline tests and future harness smoke tasks."""

from collections.abc import Sequence

from pydantic import Field, ValidationError

from aegis.core.contracts import Contract, Identifier, Usage, validate_contract
from aegis.core.errors import AegisError, ProviderUnavailableError, VerificationFailedError
from aegis.core.llm import LLMProvider, ModelRequest, ModelResponse
from aegis.llm.validation import normalize_completion


class FakeCompletion(Contract):
    """Synthetic provider output, never a measurement from a real model."""

    text: str = Field(repr=False)
    usage: Usage | None = None
    model: Identifier | None = None
    response_id: Identifier | None = None


class FakeLLMProvider(LLMProvider):
    def __init__(self, script: Sequence[FakeCompletion | AegisError]) -> None:
        self._script = iter(
            tuple(
                item.model_copy(deep=True) if isinstance(item, FakeCompletion) else item
                for item in script
            )
        )
        self._requests: list[ModelRequest] = []

    @property
    def requests(self) -> tuple[ModelRequest, ...]:
        """Explicit test ledger; copies avoid sharing mutable request JSON."""
        return tuple(request.model_copy(deep=True) for request in self._requests)

    async def generate(self, request: ModelRequest) -> ModelResponse:
        validated = validate_contract(ModelRequest, request).model_copy(deep=True)
        self._requests.append(validated)
        try:
            item = next(self._script)
        except StopIteration:
            raise ProviderUnavailableError() from None
        if isinstance(item, AegisError):
            raise item
        try:
            completion = FakeCompletion.model_validate(item)
        except ValidationError:
            raise VerificationFailedError() from None
        return normalize_completion(
            validated,
            provider="fake",
            model=completion.model or validated.model,
            text=completion.text,
            usage=completion.usage,
            response_id=completion.response_id,
        )
