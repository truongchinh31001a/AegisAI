import pytest
from pydantic import ValidationError

from aegis.core.contracts import Usage
from aegis.core.llm import ActionEnvelope, ModelMessage, ModelRequest, ModelResponse, StopAction


def test_request_round_trip_and_schema() -> None:
    request = ModelRequest(
        model="synthetic-model-v1",
        messages=(ModelMessage(role="user", content="  preserve me  "),),
        max_output_tokens=16,
    )
    assert ModelRequest.model_validate_json(request.model_dump_json()) == request
    assert ModelRequest.model_json_schema()["additionalProperties"] is False
    assert ActionEnvelope.model_json_schema()["additionalProperties"] is False


@pytest.mark.parametrize(
    "payload",
    [
        {"role": "tool", "content": "not supported yet"},
        {"role": "user", "content": ""},
        {"role": "user", "content": " \n\t"},
        {"role": "user", "content": 123},
        {"role": "user", "content": "valid", "trusted": True},
    ],
)
def test_message_contract_rejects_unsupported_or_ambiguous_inputs(
    payload: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        ModelMessage.model_validate(payload)


def test_response_requires_one_output_kind_and_assistant_role() -> None:
    defaults = {"provider": "fake", "model": "synthetic-model", "usage": Usage()}
    invalid_outputs = [
        {},
        {"messages": (ModelMessage(role="user", content="wrong role"),)},
        {
            "messages": (ModelMessage(role="assistant", content="text"),),
            "structured_action": StopAction(type="STOP", reason="done"),
        },
    ]
    for output in invalid_outputs:
        with pytest.raises(ValidationError):
            ModelResponse.model_validate({**defaults, **output})


def test_response_and_action_content_are_excluded_from_repr() -> None:
    canary = "synthetic-sensitive-result"
    response = ModelResponse(
        provider="fake",
        model="synthetic-model",
        usage=Usage(),
        structured_action=StopAction(type="STOP", reason=canary),
    )
    assert canary not in repr(response)
    assert canary not in repr(response.structured_action)
