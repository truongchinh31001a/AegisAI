"""Synthetic composition only; does not accept live MCP/BNPL integration."""

import json
import subprocess
import sys

import pytest

from apps.mcp_smoke import run_smoke


@pytest.mark.asyncio
async def test_offline_mcp_smoke() -> None:
    report = await run_smoke()
    assert report["mode"] == "synthetic-offline"
    assert report["analyst_tools"] == ["knowledge.manifest", "bnpl.manifest"]
    assert report["viewer_tools"] == ["knowledge.manifest"]
    assert report["status"] == "success"
    assert report["viewer_bnpl_denied"] is True
    assert report["spoofed_tenant_denied"] is True
    assert report["denied_invocations"] == 0
    assert report["tool_calls"] == 1


def test_offline_mcp_cli() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "apps.mcp_smoke"],
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
    )
    report = json.loads(result.stdout)
    assert report["mode"] == "synthetic-offline" and report["status"] == "success"
    assert report["denied_invocations"] == 0 and not result.stderr
