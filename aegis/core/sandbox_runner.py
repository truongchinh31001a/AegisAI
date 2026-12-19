"""Serialize-only runner frame envelope. No runner, interpreter or I/O is provided."""

from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from aegis.core.contracts import SHA256, Contract
from aegis.core.sandbox import ExecutionArtifact
from aegis.core.sandbox_runtime import RuntimeInput, RuntimeSample


class RunnerFrame(Contract):
    protocol: Literal["aegis-runner-frame-v1"] = "aegis-runner-frame-v1"
    execution: Literal["disabled"] = "disabled"
    kind: Literal["INPUT", "SAMPLE", "ARTIFACTS"]
    plan_checksum: SHA256
    sequence: Annotated[int, Field(strict=True, ge=0, le=1025)]
    input: RuntimeInput | None = Field(default=None, repr=False)
    sample: RuntimeSample | None = Field(default=None, repr=False)
    artifacts: Annotated[tuple[ExecutionArtifact, ...], Field(max_length=16)] | None = Field(
        default=None, repr=False
    )

    @model_validator(mode="after")
    def one_payload(self) -> Self:
        present = (self.input is not None, self.sample is not None, self.artifacts is not None)
        expected = {
            "INPUT": (True, False, False),
            "SAMPLE": (False, True, False),
            "ARTIFACTS": (False, False, True),
        }
        if present != expected[self.kind] or (self.sequence == 0) != (self.kind == "INPUT"):
            raise ValueError("Frame kind, sequence and payload must agree")
        if (self.kind == "SAMPLE" and self.sequence > 1024) or (
            self.kind == "ARTIFACTS" and self.sequence < 2
        ):
            raise ValueError("Output sequence must fit the poll/collection lifecycle")
        return self
