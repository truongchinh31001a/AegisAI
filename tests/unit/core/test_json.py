import pytest

from aegis.core.json import canonical_json, parse_json


@pytest.mark.parametrize(
    "text",
    [
        '{"x":1,"x":2}',
        '{"nested":{"x":1,"x":2}}',
        '{"x":NaN}',
        '{"x":Infinity}',
        '{"x":-Infinity}',
        '{"x":1e999}',
        '{"x":-1e999}',
    ],
)
def test_strict_parser_rejects_ambiguous_or_nonfinite_json(text: str) -> None:
    with pytest.raises(ValueError):
        parse_json(text)


def test_json_round_trip_retains_unicode_whitespace_and_finite_numbers() -> None:
    payload = {"z": [0, False, None, 1.25], "a": " Việt\n"}
    encoded = canonical_json(payload)
    assert encoded == '{"a":" Việt\\n","z":[0,false,null,1.25]}'
    assert parse_json(encoded) == payload
