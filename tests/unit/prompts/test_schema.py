import pytest
from pydantic import JsonValue

from aegis.core.errors import InvalidInputError, VerificationFailedError
from aegis.core.llm import ActionEnvelope
from aegis.prompts import PromptRegistry
from aegis.prompts.examples import risk_summary_prompt


@pytest.mark.parametrize("field", ["input_schema", "output_schema"])
@pytest.mark.parametrize(
    "schema",
    [
        {},
        {"type": "array"},
        {"type": "object"},
        {"type": "object", "additionalProperties": True},
        {
            "type": "object",
            "additionalProperties": False,
            "properties": {"question": {"type": "made-up"}},
        },
        {"type": "object", "additionalProperties": False, "required": "question"},
        {
            "type": "object",
            "additionalProperties": False,
            "$schema": "http://json-schema.org/draft-07/schema#",
        },
        {
            "type": "object",
            "additionalProperties": False,
            "properties": {"question": {"$ref": "https://example.invalid/schema"}},
        },
        {
            "type": "object",
            "additionalProperties": False,
            "properties": {"question": {"$ref": "file:///private/schema.json"}},
        },
        {
            "type": "object",
            "additionalProperties": False,
            "properties": {"question": {"$ref": "#/$defs/missing"}},
        },
        {"type": "object", "additionalProperties": False, "$id": "https://example.invalid/"},
        {"type": "object", "additionalProperties": False, "format": "unknown"},
        {"type": "object", "additionalProperties": False, "$dynamicRef": "#node"},
    ],
)
def test_invalid_or_unsupported_schemas_fail_before_publication(
    field: str, schema: dict[str, JsonValue]
) -> None:
    registry = PromptRegistry()
    with pytest.raises(InvalidInputError):
        registry.register(risk_summary_prompt().model_copy(update={field: schema}))
    with pytest.raises(InvalidInputError):
        registry.pin("risk_summary", "v1")


def test_remote_reference_is_rejected_without_network_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("Schema validation must not perform network access")

    monkeypatch.setattr("urllib.request.urlopen", forbidden)
    definition = risk_summary_prompt()
    definition.output_schema["$defs"] = {"nested": {"$ref": "https://example.invalid/private"}}
    with pytest.raises(InvalidInputError):
        PromptRegistry().register(definition)


def test_schema_annotations_and_property_names_are_not_treated_as_keywords() -> None:
    definition = risk_summary_prompt()
    definition.output_schema["properties"] = {
        "format": {"type": "string"},
        "$id": {"type": "string"},
    }
    definition.output_schema["required"] = ["format", "$id"]
    definition.output_schema["examples"] = [{"$ref": "https://example.invalid/literal-data"}]
    definition = definition.model_copy(update={"examples": ()})
    registry = PromptRegistry()
    pin = registry.register(definition)
    assert registry.validate_output(pin, '{"format":"x","$id":"y"}') == {"format": "x", "$id": "y"}


@pytest.mark.parametrize(
    "output",
    [
        "not JSON",
        "{}",
        "[]",
        "null",
        '"text"',
        '{"summary":"x","evidence_ids":[1]}',
        '{"summary":"x","evidence_ids":["s1","s1"]}',
        '{"summary":"","evidence_ids":[]}',
        '{"summary":"x","evidence_ids":[],"admin":true}',
        '{"summary":"x","summary":"y","evidence_ids":[]}',
        '{"summary":"x","evidence_ids":[],"extra":NaN}',
        '{"summary":"x","evidence_ids":[],"extra":Infinity}',
        '{"summary":"x","evidence_ids":[],"extra":1e999}',
        '{"summary":"x","evidence_ids":[]} trailing',
    ],
)
def test_invalid_output_is_safe_nonretryable_verification_failure(output: str) -> None:
    registry = PromptRegistry()
    pin = registry.register(risk_summary_prompt())
    with pytest.raises(VerificationFailedError) as caught:
        registry.validate_output(pin, output)
    assert not caught.value.retryable
    assert caught.value.__cause__ is None
    assert output not in str(caught.value.to_dict())


def test_valid_output_returns_a_json_object_without_coercion() -> None:
    registry = PromptRegistry()
    pin = registry.register(risk_summary_prompt())
    assert registry.validate_output(
        pin, '{"summary":"Synthetic result","evidence_ids":["s1"]}'
    ) == {"summary": "Synthetic result", "evidence_ids": ["s1"]}


def test_pydantic_generated_schema_local_refs_validate_actions() -> None:
    definition = risk_summary_prompt().model_copy(
        update={"output_schema": ActionEnvelope.model_json_schema(), "examples": ()}
    )
    registry = PromptRegistry()
    pin = registry.register(definition)
    value = registry.validate_output(pin, '{"action":{"type":"STOP","reason":"done"}}')
    assert value == {"action": {"type": "STOP", "reason": "done"}}
    with pytest.raises(VerificationFailedError):
        registry.validate_output(pin, '{"action":{"type":"STOP","reason":4}}')


def test_nested_schema_constraints_and_local_pointer_escaping() -> None:
    definition = risk_summary_prompt()
    output = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"result": {"$ref": "#/$defs/a~1b~0c"}},
        "required": ["result"],
        "$defs": {
            "a/b~c": {
                "type": "object",
                "properties": {"amount": {"type": "number", "minimum": 0}},
                "required": ["amount"],
                "additionalProperties": False,
            }
        },
    }
    registry = PromptRegistry()
    pin = registry.register(definition.model_copy(update={"output_schema": output, "examples": ()}))
    assert registry.validate_output(pin, '{"result":{"amount":2}}') == {"result": {"amount": 2}}
    with pytest.raises(VerificationFailedError):
        registry.validate_output(pin, '{"result":{"amount":-1}}')


def test_nonfinite_schema_values_are_rejected_before_publication() -> None:
    definition = risk_summary_prompt()
    definition.input_schema["maximum"] = float("nan")
    with pytest.raises(InvalidInputError):
        PromptRegistry().register(definition)


def test_recursive_local_schema_is_bounded_by_finite_input() -> None:
    definition = risk_summary_prompt()
    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"child": {"$ref": "#"}},
    }
    registry = PromptRegistry()
    pin = registry.register(definition.model_copy(update={"output_schema": schema, "examples": ()}))
    assert registry.validate_output(pin, '{"child":{"child":{}}}') == {"child": {"child": {}}}
    with pytest.raises(VerificationFailedError):
        registry.validate_output(pin, '{"child":3}')
