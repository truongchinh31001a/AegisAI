import json
import subprocess
import sys


def test_large_data_ref_cli_runs_offline() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "apps.data_ref_smoke"],
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
    )
    report = json.loads(result.stdout)
    assert report["mode"] == "synthetic-offline" and not result.stderr
    assert report["reference"]["size_bytes"] > 65_536 and report["inline_data"] == {}
    assert report["resolved_rows"] == 400 and report["checksum_verified"] is True
    assert report["revoked_read_denied"] is True and report["denied_body_reads"] == 0
    assert report["tool_calls"] == report["stored_entries"] == 1
