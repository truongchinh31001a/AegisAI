"""Common completion validation for fake and real adapters; no provider SDK imports."""

from pydantic import ValidationError

from aegis.core.contracts import Usage
from aegis.core.errors import VerificationFailedError
from aegis.core.json import parse_json
from aegis.core.llm import ActionEnvelope, ModelMessage, ModelRequest, ModelResponse


def reported_usage(value: object) -> Usage | None:
    """Keep only validated measurements, including when normalizing a failure."""
    try:
        return Usage.model_validate(value)
    except ValidationError:
        return None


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
    measured = reported_usage(usage)
    try:
        if usage is not None and measured is None:
            raise ValueError("Invalid provider usage")
        action = None
        messages: tuple[ModelMessage, ...] = ()
        if request.output_mode == "action":
            payload = parse_json(text)
            action = ActionEnvelope.model_validate(payload).action
        else:
            messages = (ModelMessage(role="assistant", content=text),)
        return ModelResponse(
            provider=provider,
            model=model,
            response_id=response_id,
            messages=messages,
            structured_action=action,
            usage=measured if measured is not None else Usage(llm_calls=1),
        )
    except (ValueError, TypeError, ValidationError):
        raise VerificationFailedError(usage=measured) from None
