import json
import subprocess
import sys


def test_offline_answer_cli() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "apps.answer_smoke"],
        capture_output=True,
        text=True,
        check=True,
        timeout=20,
    )
    payload = json.loads(result.stdout)
    assert payload["mode"] == "synthetic-offline"
    assert payload["state"] == "EXTRACTED" and payload["quotes"] == 1
    assert (
        payload["source_version"] == "v2"
        and payload["verifier_version"] == "exact-source-excerpts-v1"
    )
    assert payload["revoked_publication_blocked"] and payload["generation_calls"] == 1
    assert payload["empty_state"] == "ABSTAIN" and payload["message_roles"] == ["developer", "user"]
    assert not result.stderr
