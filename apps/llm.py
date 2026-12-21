"""Provider composition root and explicit local generation CLI."""

import argparse
import asyncio
import json
import sys
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager

from pydantic import ValidationError
from pydantic_settings import SettingsError

from aegis.core.config import Settings
from aegis.core.errors import AegisError, InvalidInputError
from aegis.core.llm import LLMProvider, ModelMessage, ModelRequest, ModelResponse
from aegis.llm.fake import FakeCompletion, FakeLLMProvider
from aegis.llm.retry import RetryingLLMProvider
from apps.adapters.ollama import ollama_provider
from apps.adapters.vllm import vllm_provider
from apps.ollama_drain import DrainingLLMProvider, drain_scope


@asynccontextmanager
async def llm_provider(
    settings: Settings,
    *,
    fake_script: Sequence[FakeCompletion | AegisError] | None = None,
) -> AsyncIterator[LLMProvider]:
    if settings.llm_provider == "ollama":
        async with ollama_provider(settings) as provider:
            async with drain_scope(settings.ollama_drain_timeout_seconds) as gate:
                yield DrainingLLMProvider(
                    RetryingLLMProvider(provider, settings.ollama_retry), gate
                )
    elif settings.llm_provider == "vllm":
        async with vllm_provider(settings) as local:
            async with drain_scope(settings.ollama_drain_timeout_seconds) as gate:
                yield DrainingLLMProvider(local, gate)
    elif settings.llm_provider == "fake":
        if fake_script is None:
            raise InvalidInputError()
        yield FakeLLMProvider(fake_script)
    elif settings.llm_provider == "openai":
        # Keep the cloud SDK optional: selecting Ollama never imports OpenAI.
        try:
            from apps.adapters.openai import openai_provider
        except ImportError:
            raise InvalidInputError() from None
        async with openai_provider(settings) as cloud_provider:
            yield cloud_provider
    else:
        raise InvalidInputError()


async def generate(settings: Settings, request: ModelRequest) -> ModelResponse:
    async with llm_provider(settings) as provider:
        return await provider.generate(request)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate with the configured LLM (default: Ollama)"
    )
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--model", help="Override LLM_MODEL")
    parser.add_argument("--action", action="store_true", help="Request a typed action proposal")
    parser.add_argument("--max-output-tokens", type=int, default=256)
    parser.add_argument("--timeout", type=float, default=120.0)
    args = parser.parse_args()
    try:
        settings = Settings()
        request = ModelRequest(
            model=args.model if args.model is not None else settings.llm_model,
            messages=(ModelMessage(role="user", content=args.prompt),),
            output_mode="action" if args.action else "text",
            max_output_tokens=args.max_output_tokens,
            timeout_seconds=args.timeout,
        )
        response = asyncio.run(generate(settings, request))
    except (ValidationError, SettingsError):
        print(json.dumps({"error": InvalidInputError().to_dict()}), file=sys.stderr)
        raise SystemExit(1) from None
    except AegisError as error:
        payload: dict[str, object] = {"error": error.to_dict()}
        if error.usage is not None:
            payload["usage"] = error.usage.model_dump(mode="json")
            payload["attempts"] = [attempt.model_dump(mode="json") for attempt in error.attempts]
        print(json.dumps(payload), file=sys.stderr)
        raise SystemExit(1) from None
    # Keep JSON output portable on Windows terminals with legacy encodings.
    print(json.dumps(response.model_dump(mode="json"), ensure_ascii=True))


if __name__ == "__main__":
    main()
