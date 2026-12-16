"""Append-only in-memory registry of trusted prompt definitions, with safe rendering."""

import hashlib
from dataclasses import dataclass
from string import Template
from threading import Lock

from jsonschema.exceptions import SchemaError
from jsonschema.exceptions import ValidationError as SchemaValidationError
from pydantic import Field, JsonValue, ValidationError

from aegis.core.contracts import Contract, validate_contract
from aegis.core.errors import InvalidInputError, VerificationFailedError
from aegis.core.json import canonical_json, parse_json
from aegis.core.llm import ModelMessage
from aegis.core.prompts import PromptBundle, PromptDefinition, PromptKey, PromptReference
from aegis.prompts.schema import checked_validator


class _Values(Contract):
    values: dict[str, JsonValue] = Field(repr=False)


@dataclass(frozen=True)
class _Entry:
    definition_json: str
    content_hash: str


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class PromptRegistry:
    """No latest-version alias, database, file loader or provider calls.

    Definitions are application-owned code/configuration. Registration is not an
    authorization boundary. Store canonical JSON to avoid mutable schema aliases.
    """

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str], _Entry] = {}
        self._publish_lock = Lock()

    def register(self, definition: PromptDefinition) -> PromptReference:
        validated = validate_contract(PromptDefinition, definition)
        key = (validated.prompt_id, validated.version)
        if key in self._entries:
            raise InvalidInputError()
        try:
            encoded = canonical_json(validated.model_dump(mode="json"))
            snapshot = PromptDefinition.model_validate_json(encoded)
            checked_validator(snapshot.input_schema)
            output_validator = checked_validator(snapshot.output_schema)
            for example in snapshot.examples:
                value = _Values.model_validate({"values": parse_json(example.assistant)}).values
                canonical_json(value)
                output_validator.validate(value)
            # Flat declared names only; no attribute traversal, indexing or eval.
            template = Template(snapshot.user_template)
            properties = snapshot.input_schema.get("properties", {})
            if not template.is_valid() or not isinstance(properties, dict):
                raise ValueError("Invalid template or input properties")
            if not set(template.get_identifiers()).issubset(properties):
                raise ValueError("Undeclared template variable")
            entry = _Entry(encoded, _hash(encoded))
        except (
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            RecursionError,
            SchemaError,
            SchemaValidationError,
        ):
            raise InvalidInputError() from None
        with self._publish_lock:
            if key in self._entries:
                raise InvalidInputError()
            self._entries[key] = entry
        return PromptReference(prompt_id=key[0], version=key[1], content_hash=entry.content_hash)

    def pin(self, prompt_id: str, version: str) -> PromptReference:
        key = validate_contract(PromptKey, {"prompt_id": prompt_id, "version": version})
        entry = self._entries.get((key.prompt_id, key.version))
        if entry is None:
            raise InvalidInputError()
        return PromptReference(**key.model_dump(), content_hash=entry.content_hash)

    def get(self, reference: PromptReference) -> PromptDefinition:
        pin = validate_contract(PromptReference, reference)
        actual = self.pin(pin.prompt_id, pin.version)
        if pin.content_hash != actual.content_hash:
            raise InvalidInputError()
        return PromptDefinition.model_validate_json(
            self._entries[(pin.prompt_id, pin.version)].definition_json
        )

    def render(
        self,
        prompt_id: str,
        version: str,
        variables: dict[str, JsonValue],
        *,
        expected_hash: str | None = None,
    ) -> PromptBundle:
        reference = self.pin(prompt_id, version)
        if expected_hash is not None and expected_hash != reference.content_hash:
            raise InvalidInputError()
        definition = self.get(reference)
        try:
            # Pydantic first rejects non-JSON objects; canonical JSON also rejects
            # non-finite floats, including values nested inside arrays/objects.
            values = _Values.model_validate({"values": variables}).values
            canonical_json(values)
            checked_validator(definition.input_schema).validate(values)
            replacements = {
                key: value if isinstance(value, str) else canonical_json(value)
                for key, value in values.items()
            }
            user = Template(definition.user_template).substitute(replacements)
            messages = [
                ModelMessage(role="system", content="\n\n".join(definition.instructions)),
                ModelMessage(
                    role="developer",
                    content="Return only a JSON object matching this schema: "
                    + canonical_json(definition.output_schema),
                ),
            ]
            for example in definition.examples:
                messages.extend(
                    [
                        ModelMessage(role="user", content=example.user),
                        ModelMessage(role="assistant", content=example.assistant),
                    ]
                )
            messages.append(ModelMessage(role="user", content=user))
            rendered = {
                "reference": reference.model_dump(mode="json"),
                "messages": [message.model_dump(mode="json") for message in messages],
                "output_schema": definition.output_schema,
            }
            return PromptBundle(
                reference=reference,
                messages=tuple(messages),
                output_schema=definition.output_schema,
                render_hash=_hash(canonical_json(rendered)),
            )
        except (ValueError, TypeError, KeyError, RecursionError, SchemaValidationError):
            raise InvalidInputError() from None

    def validate_output(self, reference: PromptReference, text: str) -> dict[str, JsonValue]:
        """Validate against the registered pin, never a caller-modified bundle schema."""
        definition = self.get(reference)
        try:
            value = parse_json(text)
            canonical_json(value)
            result = _Values.model_validate({"values": value}).values
            checked_validator(definition.output_schema).validate(result)
            return result
        except (ValueError, TypeError, RecursionError, ValidationError, SchemaValidationError):
            raise VerificationFailedError() from None
