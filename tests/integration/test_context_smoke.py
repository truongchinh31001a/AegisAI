import json
import subprocess
import sys


def test_offline_context_cli() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "apps.context_smoke"],
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
    )
    payload = json.loads(result.stdout)
    assert payload["mode"] == "synthetic-offline"
    assert payload["state"] == "PARTIAL" and payload["reasons"] == ["SOURCE_LIMIT"]
    assert payload["sources"] == 1 and payload["reranker"] == "local-term-coverage-v1"
    assert 0 < payload["context_chars"] <= 16000
    assert payload["generation_calls"] == 1 and payload["message_roles"] == ["developer", "user"]
    assert payload["revoked_context_blocked"] and not result.stderr
    assert payload["retrieval_usage"]["cost_usd"] is None
