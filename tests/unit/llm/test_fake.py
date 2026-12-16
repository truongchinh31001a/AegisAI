import pytest

from aegis.core.errors import ProviderUnavailableError
from aegis.core.llm import FinalizeAction, ModelMessage, ModelRequest
from aegis.llm.fake import FakeCompletion, FakeLLMProvider


def request() -> ModelRequest:
    return ModelRequest(
        model="synthetic-model", messages=(ModelMessage(role="user", content="test"),)
    )


@pytest.mark.asyncio
async def test_script_is_snapshotted_and_exhaustion_is_explicit() -> None:
    script = [FakeCompletion(text="first"), FakeCompletion(text="second")]
    provider = FakeLLMProvider(script)
    script[0] = FakeCompletion(text="changed by caller")
    assert (await provider.generate(request())).messages[0].content == "first"
    assert (await provider.generate(request())).messages[0].content == "second"
    with pytest.raises(ProviderUnavailableError) as caught:
        await provider.generate(request())
    assert not caught.value.retryable
    assert len(provider.requests) == 3


@pytest.mark.asyncio
async def test_fake_instances_have_independent_scripts_and_history() -> None:
    first = FakeLLMProvider([FakeCompletion(text="one")])
    second = FakeLLMProvider([FakeCompletion(text="two")])
    await first.generate(request())
    assert second.requests == ()
    assert (await second.generate(request())).messages[0].content == "two"


@pytest.mark.asyncio
async def test_repeated_action_responses_do_not_share_mutable_payloads() -> None:
    output = FakeCompletion(text='{"action":{"type":"FINALIZE","result":{"count":3}}}')
    provider = FakeLLMProvider([output, output])
    action_request = request().model_copy(update={"output_mode": "action"})
    first = await provider.generate(action_request)
    assert isinstance(first.structured_action, FinalizeAction)
    first.structured_action.result["count"] = 999
    second = await provider.generate(action_request)
    assert isinstance(second.structured_action, FinalizeAction)
    assert second.structured_action.result["count"] == 3
