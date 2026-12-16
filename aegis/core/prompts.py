"""Serializable prompt definitions, pinned identities and rendered bundles."""

from typing import Annotated, Protocol

from pydantic import Field, JsonValue

from aegis.core.contracts import SHA256, Contract, Identifier
from aegis.core.llm import Content, ModelMessage


class FewShotExample(Contract):
    """Trusted static demonstration, never runtime retrieved/tool content."""

    user: Content = Field(repr=False)
    assistant: Content = Field(repr=False)


class PromptKey(Contract):
    prompt_id: Identifier
    version: Identifier


class PromptReference(PromptKey):
    content_hash: SHA256


class PromptDefinition(PromptKey):
    instructions: Annotated[tuple[Content, ...], Field(min_length=1, repr=False)]
    user_template: Content = Field(repr=False)
    examples: tuple[FewShotExample, ...] = Field(default=(), repr=False)
    input_schema: dict[str, JsonValue] = Field(repr=False)
    output_schema: dict[str, JsonValue] = Field(repr=False)


class PromptBundle(Contract):
    reference: PromptReference
    messages: Annotated[tuple[ModelMessage, ...], Field(min_length=1, repr=False)]
    output_schema: dict[str, JsonValue] = Field(repr=False)
    render_hash: SHA256


class PromptRenderer(Protocol):
    def render(
        self,
        prompt_id: str,
        version: str,
        variables: dict[str, JsonValue],
        *,
        expected_hash: str | None = None,
    ) -> PromptBundle: ...

    def validate_output(self, reference: PromptReference, text: str) -> dict[str, JsonValue]: ...
