"""Local Ollama /api/chat adapter using HTTPX, without a cloud SDK or API key."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from copy import deepcopy
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr, ValidationError

from aegis.core.config import Settings
from aegis.core.contracts import Identifier, NonNegativeInt, Usage, validate_contract
from aegis.core.errors import (
    ForbiddenError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.llm import ActionEnvelope, LLMProvider, ModelRequest, ModelResponse
from aegis.llm.validation import normalize_completion


class _Message(BaseModel):
    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True)
    role: Literal["assistant"]
    content: StrictStr
    tool_calls: list[dict[str, object]] | None = None


class _ChatResponse(BaseModel):
    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True)
    model: Identifier
    message: _Message
    done: StrictBool
    done_reason: Literal["stop"]
    prompt_eval_count: NonNegativeInt | None = None
    eval_count: NonNegativeInt | None = None
    error: object = None


def _observed_usage(payload: object) -> Usage:
    """Keep valid measurements even when the completion envelope is rejected."""
    counts: list[int | None] = []
    for name in ("prompt_eval_count", "eval_count"):
        value = payload.get(name) if isinstance(payload, dict) else None
        counts.append(
            value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None
        )
    input_tokens, output_tokens = counts
    return Usage(
        llm_calls=1,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=(
            input_tokens + output_tokens
            if input_tokens is not None and output_tokens is not None
            else None
        ),
    )


def _action_wire_schema() -> dict[str, object]:
    """Ollama grammar rejects unanchored patterns; local validation keeps nonblank checks.

    Only the nonblank Content pattern is omitted from this fresh wire schema. The
    canonical schema remains in the instruction and normalize_completion validates
    the complete original contract before returning any proposed action.
    """
    schema = deepcopy(ActionEnvelope.model_json_schema())

    def adapt(node: object) -> None:
        if isinstance(node, dict):
            if node.get("pattern") == r"\S":
                node.pop("pattern")
            for child in node.values():
                adapt(child)
        elif isinstance(node, list):
            for child in node:
                adapt(child)

    adapt(schema)
    return schema


class OllamaProvider(LLMProvider):
    """Caller owns the injected HTTP client; there is no implicit pull or fallback."""

    def __init__(self, client: httpx.AsyncClient, *, context_tokens: int | None = None) -> None:
        if context_tokens is not None and (
            not isinstance(context_tokens, int) or not 1024 <= context_tokens <= 262144
        ):
            raise InvalidInputError()
        self._client = client
        self._context_tokens = context_tokens

    async def generate(self, request: ModelRequest) -> ModelResponse:
        validated = validate_contract(ModelRequest, request).model_copy(deep=True)
        # Ollama uses system/user/assistant; developer instructions retain the
        # instruction role rather than being mixed into user content.
        messages = [
            {
                "role": "system" if message.role == "developer" else message.role,
                "content": message.content,
            }
            for message in validated.messages
        ]
        options = {"num_predict": validated.max_output_tokens, "temperature": 0}
        if self._context_tokens is not None:
            options["num_ctx"] = self._context_tokens
        body: dict[str, object] = {
            "model": validated.model,
            "messages": messages,
            "stream": False,
            "options": options,
        }
        if validated.output_mode == "action":
            schema = ActionEnvelope.model_json_schema()
            body["format"] = _action_wire_schema()
            messages.insert(
                0,
                {
                    "role": "system",
                    "content": "Return only a JSON object matching this action schema: "
                    + json.dumps(schema),
                },
            )
        usage = Usage(llm_calls=1)
        try:
            async with asyncio.timeout(validated.timeout_seconds):
                response = await self._client.post(
                    "/api/chat",
                    json=body,
                    timeout=validated.timeout_seconds,
                    follow_redirects=False,
                )
            try:
                payload = response.json()
            except ValueError:
                # A non-JSON error body must not hide a transient HTTP status.
                response.raise_for_status()
                raise
            usage = _observed_usage(payload)
            response.raise_for_status()
            wire = _ChatResponse.model_validate(payload)
            if not wire.done or wire.error is not None or wire.message.tool_calls:
                raise VerificationFailedError(usage=usage)
            return normalize_completion(
                validated,
                provider="ollama",
                model=wire.model,
                text=wire.message.content,
                usage=usage,
            )
        except (httpx.TimeoutException, TimeoutError):
            raise OperationTimeoutError(retryable=True, usage=usage) from None
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            if status in {401, 403}:
                raise ForbiddenError(usage=usage) from None
            if status in {400, 404, 413, 422}:
                raise InvalidInputError(usage=usage) from None
            if status == 408:
                raise OperationTimeoutError(retryable=True, usage=usage) from None
            raise ProviderUnavailableError(
                retryable=status == 429 or status >= 500, usage=usage
            ) from None
        except httpx.RequestError:
            raise ProviderUnavailableError(retryable=True, usage=usage) from None
        except (ValidationError, ValueError, TypeError):
            raise VerificationFailedError(usage=usage) from None


@asynccontextmanager
async def ollama_provider(settings: Settings) -> AsyncIterator[OllamaProvider]:
    async with httpx.AsyncClient(
        base_url=str(settings.ollama_base_url),
        trust_env=False,
        follow_redirects=False,
    ) as client:
        yield OllamaProvider(client, context_tokens=settings.ollama_context_tokens)
