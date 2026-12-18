import json
import subprocess
import sys


def test_offline_versioned_bnpl_cli() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "apps.bnpl_smoke"],
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
    )
    report = json.loads(result.stdout)
    assert report["mode"] == "synthetic-offline" and not result.stderr
    assert report["summary"]["matched_rows"] == 3
    assert report["summary"]["groups"][0]["amount_minor"] == 60000
    assert report["summary"]["groups"][0]["flagged_count"] == 2
    assert report["summary"]["groups"][0]["flagged_amount_minor"] == 40000
    assert report["flagged"]["returned_rows"] == 2
    assert report["viewer_denied"] is True and report["denied_invocations"] == 0
    assert report["tool_calls"] == 3
