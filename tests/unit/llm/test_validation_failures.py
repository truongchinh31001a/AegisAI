"""P1-07: common completion validation rejects unsafe provenance/accounting."""

import pytest

from aegis.core.contracts import Usage
from aegis.core.errors import VerificationFailedError
from aegis.core.llm import ModelMessage, ModelRequest
from aegis.llm.validation import normalize_completion


@pytest.mark.parametrize(
    "metadata",
    [
        {"provider": ""},
        {"model": "bad model"},
        {"response_id": "bad id"},
        {"usage": Usage.model_construct(input_tokens=-1)},
        {"usage": Usage.model_construct(input_tokens=3, output_tokens=3, total_tokens=2)},
    ],
)
def test_invalid_completion_metadata_never_becomes_success(metadata: dict[str, object]) -> None:
    arguments = {
        "provider": "fake",
        "model": "synthetic",
        "usage": Usage(llm_calls=1, total_tokens=5),
        **metadata,
    }
    request = ModelRequest(model="synthetic", messages=(ModelMessage(role="user", content="x"),))
    with pytest.raises(VerificationFailedError) as caught:
        normalize_completion(request, text="SYNTHETIC_PRIVATE_CANARY", **arguments)
    assert caught.value.retryable is False
    assert "SYNTHETIC_PRIVATE_CANARY" not in str(caught.value.to_dict())
    if "usage" in metadata:
        assert caught.value.usage is None
    else:
        assert caught.value.usage == Usage(llm_calls=1, total_tokens=5)
