"""Validate real Compose interpolation without needing a Docker daemon."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from apps.staging import ModelPin, Release, Staging

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("gpu", [False, True])
def test_compose_renders_pinned_private_staging_stack(tmp_path: Path, gpu: bool) -> None:
    if shutil.which("docker") is None:
        pytest.skip("Docker CLI is not installed; Compose validation runs in container CI")
    version = subprocess.run(["docker", "compose", "version"], capture_output=True, timeout=30)
    if version.returncode != 0:
        pytest.skip("Docker Compose v2 is not installed")
    release = Release(
        release_id="compose-check",
        git_commit="a" * 40,
        api_image="ghcr.io/example/api@sha256:" + "b" * 64,
        ollama_image="ollama/ollama@sha256:" + "c" * 64,
        generation=ModelPin(name="qwen3:4b", digest="d" * 64),
        embedding=ModelPin(name="qwen3-embedding:0.6b", digest="e" * 64),
        gpu=gpu,
    )
    staging = Staging(tmp_path)
    staging.snapshot(release, ROOT)
    config = json.loads(staging.compose(release, "config", "--format", "json"))
    api, ollama = config["services"]["api"], config["services"]["ollama"]
    assert api["image"] == release.api_image
    assert ollama["image"] == release.ollama_image
    assert api["ports"] == [
        {
            "mode": "ingress",
            "host_ip": "127.0.0.1",
            "target": 8000,
            "published": "18000",
            "protocol": "tcp",
        }
    ]
    assert "ports" not in ollama
    assert api["read_only"] is True
    assert api["cap_drop"] == ["ALL"]
    assert api["environment"]["APP_VERSION"] == release.release_id
    assert api["environment"]["OLLAMA_BASE_URL"] == "http://ollama:11434"
    assert api["environment"]["LLM_MODEL"] == release.generation.name
    assert api["environment"]["OLLAMA_EMBEDDING_DIMENSIONS"] == "1024"
    assert api["depends_on"]["ollama"]["condition"] == "service_healthy"
    assert config["volumes"]["models"]["name"] == "aegis-staging-models-compose-check"
    if gpu:
        assert ollama["deploy"]["resources"]["reservations"]["devices"] == [
            {"capabilities": ["gpu"], "driver": "nvidia", "count": 1}
        ]
    else:
        assert "deploy" not in ollama
