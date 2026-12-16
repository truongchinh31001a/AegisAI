"""One contract suite exercised by the fake and the real SDK behind MockTransport."""

import json
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass

import httpx
import pytest
from openai import AsyncOpenAI

from aegis.core.contracts import Usage
from aegis.core.errors import (
    AegisError,
    ForbiddenError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.llm import LLMProvider
from aegis.llm.fake import FakeCompletion, FakeLLMProvider
from apps.adapters.openai import OpenAIProvider


def response_body(completion: FakeCompletion, model: str) -> dict[str, object]:
    usage: dict[str, object] | None = None
    if completion.usage is not None:
        usage = {
            "input_tokens": completion.usage.input_tokens,
            "output_tokens": completion.usage.output_tokens,
            "total_tokens": completion.usage.total_tokens,
            "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
            "output_tokens_details": {"reasoning_tokens": 0},
        }
    return {
        "id": completion.response_id or "resp_synthetic",
        "object": "response",
        "created_at": 0,
        "model": completion.model if completion.model is not None else model,
        "status": "completed",
        "error": None,
        "incomplete_details": None,
        "output": [
            {
                "id": "msg_synthetic",
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": completion.text, "annotations": []}],
            }
        ],
        "usage": usage,
    }


@dataclass
class ProviderHarness:
    provider: LLMProvider
    count: Callable[[], int]
    http_requests: list[httpx.Request]


type ProviderFactory = Callable[
    [Sequence[FakeCompletion | AegisError]], AbstractAsyncContextManager[ProviderHarness]
]


@pytest.fixture(params=["fake", "openai-sdk-mock"])
def provider_factory(request: pytest.FixtureRequest) -> ProviderFactory:
    @asynccontextmanager
    async def factory(
        script: Sequence[FakeCompletion | AegisError],
    ) -> AsyncIterator[ProviderHarness]:
        if request.param == "fake":
            fake = FakeLLMProvider(script)
            yield ProviderHarness(fake, lambda: len(fake.requests), [])
            return
        entries = iter(script)
        requests: list[httpx.Request] = []

        def handle(outgoing: httpx.Request) -> httpx.Response:
            requests.append(outgoing)
            item = next(entries)
            if isinstance(item, FakeCompletion):
                model = json.loads(outgoing.content)["model"]
                return httpx.Response(200, json=response_body(item, model))
            if isinstance(item, OperationTimeoutError):
                raise httpx.ReadTimeout("synthetic timeout", request=outgoing)
            if isinstance(item, ForbiddenError):
                return httpx.Response(403, json={"error": {"message": "synthetic-forbidden"}})
            if isinstance(item, InvalidInputError):
                return httpx.Response(400, json={"error": {"message": "synthetic-invalid"}})
            if isinstance(item, VerificationFailedError):
                return httpx.Response(200, json={"status": "incomplete"})
            if isinstance(item, ProviderUnavailableError):
                status = 503 if item.retryable else 429
                code = "service_unavailable" if item.retryable else "insufficient_quota"
                return httpx.Response(
                    status, json={"error": {"message": "synthetic", "code": code}}
                )
            raise AssertionError(f"Unsupported scripted contract error: {type(item).__name__}")

        async with AsyncOpenAI(
            api_key="synthetic-test-key",
            base_url="https://api.openai.com/v1",
            # The adapter must override this: tests assert there is exactly one attempt.
            max_retries=3,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)),
        ) as client:
            yield ProviderHarness(OpenAIProvider(client), lambda: len(requests), requests)

    return factory


@pytest.fixture
def measured_usage() -> Usage:
    return Usage(llm_calls=1, input_tokens=4, output_tokens=2, total_tokens=6)
