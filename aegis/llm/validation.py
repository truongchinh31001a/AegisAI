"""Common completion validation for fake and real adapters; no provider SDK imports."""

import json
from typing import NoReturn

from pydantic import ValidationError

from aegis.core.contracts import Usage
from aegis.core.errors import VerificationFailedError
from aegis.core.llm import ActionEnvelope, ModelMessage, ModelRequest, ModelResponse


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON keys are not accepted")
        result[key] = value
    return result


def _reject_constant(value: str) -> NoReturn:
    raise ValueError("Non-finite JSON numbers are not accepted")


def normalize_completion(
    request: ModelRequest,
    *,
    provider: str,
    model: str,
    text: str,
    usage: Usage | None,
    response_id: str | None = None,
) -> ModelResponse:
    """Reject malformed/incomplete output rather than treating it as usable success."""
    try:
        action = None
        messages: tuple[ModelMessage, ...] = ()
        if request.output_mode == "action":
            payload: object = json.loads(
                text, object_pairs_hook=_unique_object, parse_constant=_reject_constant
            )
            action = ActionEnvelope.model_validate(payload).action
        else:
            messages = (ModelMessage(role="assistant", content=text),)
        return ModelResponse(
            provider=provider,
            model=model,
            response_id=response_id,
            messages=messages,
            structured_action=action,
            usage=usage if usage is not None else Usage(llm_calls=1),
        )
    except (ValueError, TypeError, ValidationError):
        raise VerificationFailedError(usage=usage) from None
