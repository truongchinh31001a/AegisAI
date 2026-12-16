import json
import subprocess
import sys


def test_offline_hybrid_cli() -> None:
    process = subprocess.run(
        [sys.executable, "-m", "apps.hybrid_smoke"],
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
    )
    result = json.loads(process.stdout)
    assert result["mode"] == "synthetic-offline"
    assert result["hits"] == 1 and result["lexical_score"] == 0 and result["dense_rank"] == 1
    assert result["usage"]["llm_calls"] == 2 and result["cached_usage"]["llm_calls"] == 1
    assert result["cache_hits"] == 1 and result["after_revocation_hits"] == 0
    assert result["usage"]["cost_usd"] is None and not process.stderr
