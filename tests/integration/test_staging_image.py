"""Opt-in built-image acceptance; container CI supplies STAGING_TEST_IMAGE.

This verifies packaging, non-root execution and liveness without any model server.
Live readiness/generation acceptance happens separately on the staging machine.
"""

import json
import os
import subprocess
from time import monotonic, sleep

import httpx
import pytest


def docker(*args: str) -> str:
    return subprocess.run(
        ["docker", *args], check=True, capture_output=True, text=True, timeout=180
    ).stdout.strip()


def test_built_image_runs_non_root_read_only_and_serves_health() -> None:
    image = os.environ.get("STAGING_TEST_IMAGE")
    if not image:
        pytest.skip("Set STAGING_TEST_IMAGE to opt into built-container acceptance")
    container = docker(
        "run",
        "--detach",
        "--read-only",
        "--tmpfs",
        "/tmp:size=64m,mode=1777",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--publish",
        "127.0.0.1::8000",
        image,
    )
    try:
        deadline = monotonic() + 60
        while not (published := docker("port", container, "8000/tcp")):
            if monotonic() >= deadline:
                pytest.fail("Docker did not assign the container's loopback port")
            sleep(0.2)
        assert published.startswith("127.0.0.1:")
        with httpx.Client(
            base_url=f"http://{published}", trust_env=False, follow_redirects=False
        ) as client:
            deadline = monotonic() + 60
            while True:
                try:
                    response = client.get("/health", timeout=3)
                    if response.status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                if monotonic() >= deadline:
                    pytest.fail("Built API container did not become live")
                sleep(1)
            assert response.json() == {"status": "ok", "service": "aegis-ai", "version": "0.1.0"}
            assert client.get("/ready", timeout=10).status_code == 503
        identity = json.loads(
            docker(
                "exec",
                container,
                "python",
                "-c",
                "import os, json; import apps.staging; print(json.dumps({'uid': os.getuid()}))",
            )
        )
        assert identity["uid"] == 10001
    finally:
        docker("rm", "--force", container)
