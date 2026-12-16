import pytest
from pydantic import JsonValue

from aegis.core.errors import InvalidInputError, VerificationFailedError
from aegis.core.llm import ModelRequest
from aegis.llm.fake import FakeCompletion, FakeLLMProvider
from aegis.prompts import PromptRegistry
from aegis.prompts.examples import risk_summary_prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [True, False])
async def test_render_rejects_bad_input_before_any_provider_invocation(invalid: bool) -> None:
    registry = PromptRegistry()
    registry.register(risk_summary_prompt())
    fake = FakeLLMProvider([FakeCompletion(text='{"summary":"result","evidence_ids":[]}')])

    async def run(variables: dict[str, JsonValue]) -> None:
        bundle = registry.render("risk_summary", "v1", variables)
        response = await fake.generate(ModelRequest(model="synthetic", messages=bundle.messages))
        registry.validate_output(bundle.reference, response.messages[0].content)

    if invalid:
        with pytest.raises(InvalidInputError):
            await run({"question": "x"})
        assert fake.requests == ()
    else:
        await run({"question": "x", "context": "untrusted synthetic context"})
        assert len(fake.requests) == 1
        assert fake.requests[0].messages[-1].role == "user"


@pytest.mark.asyncio
async def test_pinned_bundle_validates_output_against_v1_after_v2_publication() -> None:
    registry = PromptRegistry()
    pin = registry.register(risk_summary_prompt())
    bundle = registry.render(
        pin.prompt_id,
        pin.version,
        {"question": "x", "context": "s1"},
        expected_hash=pin.content_hash,
    )
    registry.register(
        risk_summary_prompt().model_copy(
            update={
                "version": "v2",
                "output_schema": {"type": "object", "additionalProperties": False},
                "examples": (),
            }
        )
    )
    fake = FakeLLMProvider(
        [FakeCompletion(text='{"summary":"synthetic result","evidence_ids":["s1"]}')]
    )
    response = await fake.generate(ModelRequest(model="synthetic", messages=bundle.messages))
    value = registry.validate_output(bundle.reference, response.messages[0].content)
    assert value["summary"] == "synthetic result"
    assert response.usage.llm_calls == 1
    with pytest.raises(VerificationFailedError):
        registry.validate_output(registry.pin("risk_summary", "v2"), response.messages[0].content)
