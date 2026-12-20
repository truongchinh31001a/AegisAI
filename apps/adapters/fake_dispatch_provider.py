"""Single-attempt synthetic binding for the existing FakeLLMProvider only."""

from collections.abc import Sequence

from aegis.core.contracts import validate_contract
from aegis.core.dispatch import SyntheticProviderBinding
from aegis.core.errors import AegisError, VerificationFailedError
from aegis.core.llm import ModelRequest, ModelResponse
from aegis.llm.fake import FakeCompletion, FakeLLMProvider


class FakeDispatchProvider:
    def __init__(
        self, binding: SyntheticProviderBinding, script: Sequence[FakeCompletion | AegisError]
    ) -> None:
        self._binding = validate_contract(SyntheticProviderBinding, binding)
        self._provider = FakeLLMProvider(script)

    @property
    def binding(self) -> SyntheticProviderBinding:
        return self._binding

    @property
    def requests(self) -> tuple[ModelRequest, ...]:
        return self._provider.requests

    async def generate(self, request: ModelRequest) -> ModelResponse:
        request = validate_contract(ModelRequest, request)
        if request.model != self._binding.target.model:
            raise VerificationFailedError()
        return await self._provider.generate(request)
