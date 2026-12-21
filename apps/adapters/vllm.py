"""Single-attempt vLLM chat-completions adapter; no cloud SDK or implicit fallback."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, StrictStr, ValidationError

from aegis.core.config import Settings
from aegis.core.contracts import Identifier, Usage, validate_contract
from aegis.core.errors import (
    ForbiddenError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.llm import ActionEnvelope, ModelRequest, ModelResponse
from aegis.llm.validation import normalize_completion


class _Message(BaseModel):
    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True)
    role: Literal["assistant"]
    content: StrictStr
    tool_calls: object = None
    refusal: object = None


class _Choice(BaseModel):
    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True)
    index: Literal[0]
    finish_reason: Literal["stop"]
    message: _Message


class _Response(BaseModel):
    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True)
    model: Identifier
    choices: tuple[_Choice, ...]
    error: object = None


def observed_usage(payload: object) -> Usage:
    row = payload.get("usage") if isinstance(payload, dict) else None
    counts: dict[str, int | None] = {}
    for key in ("prompt_tokens", "completion_tokens"):
        value = row.get(key) if isinstance(row, dict) else None
        counts[key] = value if type(value) is int and value >= 0 else None
    incoming, outgoing = counts["prompt_tokens"], counts["completion_tokens"]
    return Usage(
        llm_calls=1,
        input_tokens=incoming,
        output_tokens=outgoing,
        total_tokens=incoming + outgoing if incoming is not None and outgoing is not None else None,
    )


class VLLMProvider:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client

    async def generate(self, request: ModelRequest) -> ModelResponse:
        validated = validate_contract(ModelRequest, request).model_copy(deep=True)
        messages = [
            {"role": "system" if m.role == "developer" else m.role, "content": m.content}
            for m in validated.messages
        ]
        body: dict[str, object] = {
            "model": validated.model,
            "messages": messages,
            "stream": False,
            "max_tokens": validated.max_output_tokens,
            "temperature": 0,
            "n": 1,
        }
        if validated.output_mode == "action":
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "aegis_action",
                    "schema": ActionEnvelope.model_json_schema(),
                    "strict": True,
                },
            }
        usage = Usage(llm_calls=1)
        try:
            async with asyncio.timeout(validated.timeout_seconds):
                response = await self.client.post(
                    "/v1/chat/completions",
                    json=body,
                    timeout=validated.timeout_seconds,
                    follow_redirects=False,
                )
            try:
                payload = response.json()
            except ValueError:
                response.raise_for_status()
                raise
            usage = observed_usage(payload)
            response.raise_for_status()
            wire = _Response.model_validate(payload)
            if (
                wire.model != validated.model
                or wire.error is not None
                or len(wire.choices) != 1
                or wire.choices[0].message.tool_calls
                or wire.choices[0].message.refusal
            ):
                raise VerificationFailedError(usage=usage)
            return normalize_completion(
                validated,
                provider="vllm",
                model=wire.model,
                text=wire.choices[0].message.content,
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
        except (ValueError, TypeError, ValidationError):
            raise VerificationFailedError(usage=usage) from None


@asynccontextmanager
async def vllm_provider(settings: Settings) -> AsyncIterator[VLLMProvider]:
    headers = (
        {"Authorization": "Bearer " + settings.vllm_api_key.get_secret_value()}
        if settings.vllm_api_key is not None
        else {}
    )
    async with httpx.AsyncClient(
        base_url=str(settings.vllm_base_url),
        headers=headers,
        trust_env=False,
        follow_redirects=False,
        transport=httpx.AsyncHTTPTransport(retries=0),
    ) as client:
        yield VLLMProvider(client)
