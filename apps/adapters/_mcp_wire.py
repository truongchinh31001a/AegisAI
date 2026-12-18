"""Bounded JSON-RPC/SSE decoding for the pinned MCP HTTP profile."""

from collections.abc import AsyncIterator

from aegis.core.errors import (
    BudgetExceededError,
    InvalidInputError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.json import parse_json


def rpc_result(payload: object, request_id: str) -> dict[str, object]:
    if (
        not isinstance(payload, dict)
        or payload.get("jsonrpc") != "2.0"
        or payload.get("id") != request_id
        or set(payload) - {"jsonrpc", "id", "result", "error"}
        or ("result" in payload) == ("error" in payload)
    ):
        raise VerificationFailedError()
    if "error" in payload:
        error = payload["error"]
        if (
            not isinstance(error, dict)
            or type(error.get("code")) is not int
            or not isinstance(error.get("message"), str)
        ):
            raise VerificationFailedError()
        if error["code"] in {-32600, -32601, -32602}:
            raise InvalidInputError()
        if error["code"] in {-32020, -32021}:
            raise VerificationFailedError()
        raise ProviderUnavailableError()
    result = payload["result"]
    if not isinstance(result, dict) or result.get("resultType") != "complete":
        # No MRTR, sampling, elicitation or implicit continuation/replay.
        raise VerificationFailedError()
    return result


def decode_json(data: bytes) -> object:
    try:
        return parse_json(data.decode("utf-8"))
    except (ValueError, UnicodeError, RecursionError):
        raise VerificationFailedError() from None


async def json_response(chunks: AsyncIterator[bytes], limit: int) -> object:
    data = bytearray()
    async for chunk in chunks:
        if len(data) + len(chunk) > limit:
            raise BudgetExceededError()
        data.extend(chunk)
    return decode_json(bytes(data))


async def sse_response(
    chunks: AsyncIterator[bytes], *, limit: int, max_notifications: int
) -> object:
    """Return the first final response promptly; never reconnect or follow events.

    Frame raw bytes before decoding, so UTF-8 characters and CRLF may span chunks.
    Total bytes include comments/notifications; SSE IDs/retry hints are not replayed.
    """
    buffer = bytearray()
    data: list[str] = []
    event_type = "message"
    total = notifications = 0
    first_line = True
    skip_lf = False
    async for chunk in chunks:
        total += len(chunk)
        if total > limit:
            raise BudgetExceededError()
        buffer.extend(chunk)
        while buffer:
            if skip_lf:
                if buffer[0] == 10:
                    del buffer[0]
                skip_lf = False
                if not buffer:
                    break
            positions = [p for p in (buffer.find(b"\r"), buffer.find(b"\n")) if p >= 0]
            if not positions:
                break
            end = min(positions)
            terminator = 2 if buffer[end : end + 2] == b"\r\n" else 1
            skip_lf = buffer[end] == 13 and end + 1 == len(buffer)
            try:
                line = buffer[:end].decode("utf-8")
            except UnicodeError:
                raise VerificationFailedError() from None
            del buffer[: end + terminator]
            if first_line:
                line = line.removeprefix("\ufeff")
                first_line = False
            if not line:
                if data:
                    if event_type != "message":
                        raise VerificationFailedError()
                    payload = decode_json("\n".join(data).encode("utf-8"))
                    if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
                        raise VerificationFailedError()
                    if "method" not in payload:
                        return payload
                    if (
                        "id" in payload
                        or payload.get("method")
                        not in {"notifications/progress", "notifications/message"}
                        or not isinstance(payload.get("params"), dict)
                        or set(payload) - {"jsonrpc", "method", "params"}
                    ):
                        raise VerificationFailedError()
                    notifications += 1
                    if notifications > max_notifications:
                        raise BudgetExceededError()
                data = []
                event_type = "message"
            elif not line.startswith(":"):
                field, separator, value = line.partition(":")
                value = value.removeprefix(" ") if separator else ""
                if field == "data" and value:
                    data.append(value)
                elif field == "event":
                    event_type = value or "message"
                # id/retry and unknown fields are inert SSE framing metadata.
    raise ProviderUnavailableError()  # EOF without a final response; no resume.
