"""OpenAI Responses adapter; SDK details never enter the aegis domain package."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from openai import (
    APIConnectionError,
    APIError,
    APIResponseValidationError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
    AuthenticationError,
    BadRequestError,
    NotFoundError,
    PermissionDeniedError,
    UnprocessableEntityError,
)
from openai.types.responses import (
    EasyInputMessageParam,
    Response,
    ResponseInputParam,
    ResponseTextConfigParam,
)
from pydantic import ValidationError

from aegis.core.config import Settings
from aegis.core.contracts import Usage, validate_contract
from aegis.core.errors import (
    ForbiddenError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.llm import ActionEnvelope, LLMProvider, ModelRequest, ModelResponse
from aegis.llm.validation import normalize_completion


class OpenAIProvider(LLMProvider):
    """Caller owns the injected SDK client; each generate call makes one attempt."""

    def __init__(self, client: AsyncOpenAI) -> None:
        self._client = client

    async def generate(self, request: ModelRequest) -> ModelResponse:
        validated = validate_contract(ModelRequest, request).model_copy(deep=True)
        messages: ResponseInputParam = [
            {"role": message.role, "content": message.content} for message in validated.messages
        ]
        text_format: ResponseTextConfigParam = {"format": {"type": "text"}}
        if validated.output_mode == "action":
            # JSON mode handles the wire object; Pydantic validates the action locally.
            # Dynamic tool arguments/results are not a native strict JSON Schema here.
            instruction: EasyInputMessageParam = {
                "role": "developer",
                "content": "Return only a JSON object matching this action schema: "
                + json.dumps(ActionEnvelope.model_json_schema()),
            }
            messages.append(instruction)
            text_format = {"format": {"type": "json_object"}}
        try:
            async with asyncio.timeout(validated.timeout_seconds):
                response = await self._client.with_options(
                    max_retries=0, timeout=validated.timeout_seconds
                ).responses.create(
                    model=validated.model,
                    input=messages,
                    max_output_tokens=validated.max_output_tokens,
                    text=text_format,
                    tools=[],
                    tool_choice="none",
                    store=False,
                    stream=False,
                )
            return self._normalize(validated, response)
        except (APITimeoutError, TimeoutError):
            raise OperationTimeoutError(retryable=True) from None
        except (AuthenticationError, PermissionDeniedError):
            raise ForbiddenError() from None
        except (BadRequestError, NotFoundError, UnprocessableEntityError):
            raise InvalidInputError() from None
        except APIConnectionError:
            raise ProviderUnavailableError(retryable=True) from None
        except APIStatusError as error:
            if error.status_code == 408:
                raise OperationTimeoutError(retryable=True) from None
            transient = error.status_code in {409, 429} or error.status_code >= 500
            if error.code == "insufficient_quota":
                transient = False
            raise ProviderUnavailableError(retryable=transient) from None
        except (APIResponseValidationError, ValidationError, AttributeError, TypeError, ValueError):
            raise VerificationFailedError() from None
        except APIError:
            raise ProviderUnavailableError() from None

    @staticmethod
    def _normalize(request: ModelRequest, response: Response) -> ModelResponse:
        if (
            response.status != "completed"
            or response.error is not None
            or response.incomplete_details is not None
        ):
            raise VerificationFailedError()
        text_parts: list[str] = []
        for item in response.output:
            if item.type == "reasoning":
                continue  # Never expose hidden reasoning through the public response.
            if item.type != "message" or item.role != "assistant" or item.status != "completed":
                raise VerificationFailedError()
            for part in item.content:
                if part.type == "refusal":
                    raise ForbiddenError()
                if part.type != "output_text":
                    raise VerificationFailedError()
                text_parts.append(part.text)
        usage = Usage(llm_calls=1)
        if response.usage is not None:
            usage = Usage(
                llm_calls=1,
                input_tokens=response.usage.input_tokens,
                output_tokens=response.usage.output_tokens,
                total_tokens=response.usage.total_tokens,
            )
        return normalize_completion(
            request,
            provider="openai",
            model=response.model,
            response_id=response.id,
            text="".join(text_parts),
            usage=usage,
        )


@asynccontextmanager
async def openai_provider(settings: Settings) -> AsyncIterator[OpenAIProvider]:
    """Opt-in composition helper; validate configuration before allocating a client."""
    key = settings.openai_api_key
    if key is None or not key.get_secret_value().strip():
        raise InvalidInputError()
    async with AsyncOpenAI(
        api_key=key.get_secret_value(),
        base_url="https://api.openai.com/v1",
        max_retries=0,
        timeout=30.0,
    ) as client:
        yield OpenAIProvider(client)
