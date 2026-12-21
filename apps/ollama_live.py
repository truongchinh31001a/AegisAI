"""Opt-in, loopback-only R0/R1 checks; fixed synthetic inputs, no pulls or retries."""

import argparse
import asyncio
import json
import math
import platform
import shutil
import subprocess
import sys
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from functools import partial
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from time import monotonic
from typing import Annotated, Literal
from uuid import uuid4

import httpx
from pydantic import Field, HttpUrl, ValidationError, field_validator
from pydantic_settings import SettingsError

from aegis.core.config import Settings
from aegis.core.contracts import SHA256, Contract, Identifier, Usage
from aegis.core.embeddings import EmbeddingModel, EmbeddingRequest, EmbeddingResponse
from aegis.core.errors import (
    AegisError,
    BudgetExceededError,
    InvalidInputError,
    OperationTimeoutError,
    VerificationFailedError,
)
from aegis.core.llm import ModelMessage, ModelRequest, ModelResponse
from apps.adapters.ollama import OllamaProvider
from apps.adapters.ollama_embeddings import OllamaEmbeddingProvider
from apps.ollama_runtime import OllamaReadiness, WarmupReport

TEXT_PROMPT = "Synthetic connectivity check. Reply with exactly AEGIS_LIVE_OK and nothing else."
ACTION_PROMPT = 'Return STOP with reason "synthetic-live-check". Do not call tools or run code.'
EMBEDDING_INPUTS = (
    "Tài liệu tổng hợp: thời hạn xem xét là mười bốn ngày.",
    "Synthetic astronomy document: the Earth orbits the Sun.",
)
CASE_IDS = (
    "generation_text",
    "generation_action",
    "embedding_batch_and_order",
    "missing_generation_model",
    "missing_embedding_model",
    "generation_client_timeout",
    "embedding_client_timeout",
    "generation_client_cancel",
    "embedding_client_cancel",
)


class LiveConfig(Contract):
    base_url: HttpUrl = HttpUrl("http://127.0.0.1:11434")
    generation_model: Identifier = "qwen3:4b-instruct-2507-q4_K_M"
    embedding_model: Identifier = "qwen3-embedding:0.6b"
    embedding_dimensions: Annotated[int, Field(strict=True, ge=1, le=4096)] = 1024
    expected_generation_digest: SHA256 | None = None
    expected_embedding_digest: SHA256 | None = None
    max_output_tokens: Annotated[int, Field(strict=True, ge=16, le=128)] = 64
    generation_timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=120)] = 90.0
    embedding_timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=60)] = 30.0
    suite_timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=300)] = 240.0
    warmup_timeout_seconds: Annotated[float, Field(strict=True, gt=0, le=180)] = 180.0
    warmup_total_seconds: Annotated[float, Field(strict=True, gt=0, le=360)] = 300.0
    max_model_requests: Literal[14] = 14
    max_metadata_requests: Literal[8] = 8

    @field_validator("base_url")
    @classmethod
    def local_origin(cls, value: HttpUrl) -> HttpUrl:
        if (
            value.host not in {"127.0.0.1", "::1"}
            or value.scheme != "http"
            or value.username is not None
            or value.password is not None
            or value.query is not None
            or value.fragment is not None
            or value.path not in {None, "/"}
        ):
            raise ValueError("Use an explicit loopback HTTP origin without credentials")
        return value


def _command(arguments: list[str]) -> str | None:
    try:
        result = subprocess.run(arguments, capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip()[:2048] if result.returncode == 0 else None


def environment_inventory() -> dict[str, object]:
    packages: dict[str, str | None] = {}
    for name in ("httpx", "pydantic", "pytest"):
        try:
            packages[name] = version(name)
        except PackageNotFoundError:
            packages[name] = None
    root = Path(__file__).resolve().parents[1]
    memory = (
        _command(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Get-CimInstance Win32_OperatingSystem | "
                "Select-Object TotalVisibleMemorySize,FreePhysicalMemory | "
                "ConvertTo-Json -Compress",
            ]
        )
        if platform.system() == "Windows"
        else None
    )
    disk = shutil.disk_usage(root)
    sources = (
        "apps/ollama_live.py",
        "apps/ollama_runtime.py",
        "aegis/core/config.py",
        "apps/adapters/ollama.py",
        "apps/adapters/ollama_embeddings.py",
        "aegis/core/embeddings.py",
        "aegis/core/llm.py",
        "uv.lock",
    )
    return {
        "python": platform.python_version(),
        "os": platform.platform(),
        "architecture": platform.machine(),
        "uv": _command(["uv", "--version"]),
        "git_commit": _command(["git", "-C", str(root), "rev-parse", "HEAD"]),
        "tracked_changes": _command(["git", "-C", str(root), "diff", "--name-only", "HEAD"]),
        "source_sha256": {
            name: sha256((root / name).read_bytes()).hexdigest()
            for name in sources
            if (root / name).is_file()
        },
        "packages": packages,
        "memory_windows_kib": json.loads(memory) if memory is not None else None,
        "workspace_disk_bytes": {"total": disk.total, "free": disk.free},
        "gpu": _command(
            [
                "nvidia-smi",
                "--query-gpu=name,driver_version,memory.total,memory.free",
                "--format=csv,noheader",
            ]
        ),
    }


class _Suite:
    """Test injection is explicitly labelled offline; the CLI constructs real HTTP only."""

    def __init__(
        self,
        config: LiveConfig,
        *,
        evidence_mode: Literal["live-http", "offline-test"],
    ) -> None:
        self.config = config
        self.evidence_mode = evidence_mode
        self.cases: list[dict[str, object]] = []
        self.requests: list[dict[str, object]] = []
        self.model_requests = 0
        self.metadata_requests = 0
        self.entered = asyncio.Event()
        self.usage: list[Usage] = []
        self.models: dict[str, dict[str, object]] = {}
        self.client: httpx.AsyncClient
        self.embedding: OllamaEmbeddingProvider
        self.embedding_model: EmbeddingModel
        self.generation: OllamaProvider

    async def on_request(self, request: httpx.Request) -> None:
        model_request = request.url.path in {"/api/chat", "/api/embed"}
        if model_request:
            if self.model_requests >= self.config.max_model_requests:
                raise BudgetExceededError()
            self.model_requests += 1
        else:
            if self.metadata_requests >= self.config.max_metadata_requests:
                raise BudgetExceededError()
            self.metadata_requests += 1
        row: dict[str, object] = {
            "method": request.method,
            "path": request.url.path,
            "body_sent": False,
        }
        self.requests.append(row)

        async def trace(event: str, info: dict[str, object]) -> None:
            # Never serialize trace info: it can contain request bodies or errors.
            if event == "http11.send_request_body.complete":
                row["body_sent"] = True
                if model_request:
                    self.entered.set()

        request.extensions["trace"] = trace

    async def _json(self, path: str, *, model: str | None = None) -> dict[str, object]:
        response = (
            await self.client.get(path, timeout=5)
            if model is None
            else await self.client.post(path, json={"model": model}, timeout=5)
        )
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise VerificationFailedError()
        return data

    async def inventory_models(self) -> dict[str, dict[str, object]]:
        catalog = (await self._json("/api/tags")).get("models")
        if not isinstance(catalog, list):
            raise VerificationFailedError()
        selected: dict[str, dict[str, object]] = {}
        for name in (self.config.generation_model, self.config.embedding_model):
            matches = [row for row in catalog if isinstance(row, dict) and row.get("name") == name]
            if len(matches) != 1:
                raise InvalidInputError()
            row = matches[0]
            digest = row.get("digest")
            if (
                not isinstance(digest, str)
                or len(digest) != 64
                or any(char not in "0123456789abcdef" for char in digest)
                or row.get("remote_host")
                or row.get("remote_model")
            ):
                raise VerificationFailedError()
            selected[name] = {"digest": digest, "size_bytes": row.get("size")}
        return selected

    async def preflight(self) -> dict[str, object]:
        server = await self._json("/api/version")
        self.models = await self.inventory_models()
        for name, capability, expected in (
            (self.config.generation_model, "completion", self.config.expected_generation_digest),
            (self.config.embedding_model, "embedding", self.config.expected_embedding_digest),
        ):
            if expected is not None and self.models[name]["digest"] != expected:
                raise VerificationFailedError()
            detail = await self._json("/api/show", model=name)
            capabilities = detail.get("capabilities")
            if not isinstance(capabilities, list) or capability not in capabilities:
                raise VerificationFailedError()
            self.models[name]["capabilities"] = capabilities
            fields = detail.get("details")
            self.models[name]["details"] = (
                {
                    key: fields.get(key)
                    for key in ("format", "family", "parameter_size", "quantization_level")
                }
                if isinstance(fields, dict)
                else None
            )
            if capability == "embedding":
                info = detail.get("model_info")
                dimensions = (
                    [v for k, v in info.items() if k.endswith(".embedding_length")]
                    if isinstance(info, dict)
                    else []
                )
                if dimensions != [self.config.embedding_dimensions]:
                    raise VerificationFailedError()
        self.generation = OllamaProvider(self.client)
        self.embedding_model = EmbeddingModel(
            provider="ollama",
            name=self.config.embedding_model,
            revision=str(self.models[self.config.embedding_model]["digest"]),
            dimensions=self.config.embedding_dimensions,
        )
        self.embedding = OllamaEmbeddingProvider(self.client, self.embedding_model)
        return {"server_version": server.get("version"), "models": self.models}

    def generation_request(self, *, action: bool = False, **updates: object) -> ModelRequest:
        return ModelRequest.model_validate(
            {
                "model": self.config.generation_model,
                "messages": (
                    ModelMessage(role="user", content=ACTION_PROMPT if action else TEXT_PROMPT),
                ),
                "output_mode": "action" if action else "text",
                "max_output_tokens": self.config.max_output_tokens,
                "timeout_seconds": self.config.generation_timeout_seconds,
                **updates,
            }
        )

    def embedding_request(self, **updates: object) -> EmbeddingRequest:
        return EmbeddingRequest.model_validate(
            {
                "model": self.embedding_model,
                "inputs": EMBEDDING_INPUTS,
                "timeout_seconds": self.config.embedding_timeout_seconds,
                **updates,
            }
        )

    async def generation_case(self, *, action: bool) -> dict[str, object]:
        response = await self.generation.generate(self.generation_request(action=action))
        self.usage.append(response.usage)
        if (
            response.provider != "ollama"
            or response.model != self.config.generation_model
            or (
                response.usage.output_tokens is not None
                and response.usage.output_tokens > self.config.max_output_tokens
            )
        ):
            raise VerificationFailedError(usage=response.usage)
        if action:
            proposal = response.structured_action
            if (
                proposal is None
                or proposal.type != "STOP"
                or proposal.reason != "synthetic-live-check"
            ):
                raise VerificationFailedError(usage=response.usage)
            output: object = proposal.model_dump(mode="json")
        else:
            output = response.messages[0].content.strip()
            if output != "AEGIS_LIVE_OK":
                raise VerificationFailedError(usage=response.usage)
        return {"output": output, "usage": response.usage.model_dump(mode="json")}

    async def embeddings_case(self) -> dict[str, object]:
        first = await self.embedding.embed(self.embedding_request())
        self.usage.append(first.usage)
        second = await self.embedding.embed(
            self.embedding_request(inputs=tuple(reversed(EMBEDDING_INPUTS)))
        )
        self.usage.append(second.usage)
        deltas = [
            max(abs(a - b) for a, b in zip(left.values, right.values, strict=True))
            for left, right in zip(first.vectors, reversed(second.vectors), strict=True)
        ]
        singles = []
        for text in EMBEDDING_INPUTS:
            single = await self.embedding.embed(self.embedding_request(inputs=(text,)))
            self.usage.append(single.usage)
            singles.append(single)
        reference_deltas = [
            max(abs(a - b) for a, b in zip(batch.values, single.vectors[0].values, strict=True))
            for batch, single in zip(first.vectors, singles, strict=True)
        ]
        if (
            max(deltas) > 0.0001
            or max(reference_deltas) > 0.0001
            or first.vectors[0] == first.vectors[1]
        ):
            raise VerificationFailedError()
        return {
            "dimensions": self.config.embedding_dimensions,
            "vectors": len(first.vectors),
            "norms": [math.sqrt(sum(v * v for v in row.values)) for row in first.vectors],
            "reversed_batch_max_deltas": deltas,
            "single_input_reference_max_deltas": reference_deltas,
            "vector_sha256": [
                sha256(json.dumps(row.values).encode()).hexdigest() for row in first.vectors
            ],
            "usage": [result.usage.model_dump(mode="json") for result in (first, second, *singles)],
        }

    async def negative_case(self, *, embedding: bool, timeout: bool) -> dict[str, object]:
        expected = OperationTimeoutError if timeout else InvalidInputError
        missing = "aegis-r1-missing-" + uuid4().hex
        operation: Awaitable[EmbeddingResponse | ModelResponse]
        if embedding:
            request = (
                self.embedding_request(timeout_seconds=0.000001)
                if timeout
                else (
                    self.embedding_request(
                        model=self.embedding_model.model_copy(update={"name": missing})
                    )
                )
            )
            provider = OllamaEmbeddingProvider(self.client, request.model)
            operation = provider.embed(request)
        else:
            operation = self.generation.generate(
                self.generation_request(
                    **({"timeout_seconds": 0.000001} if timeout else {"model": missing})
                )
            )
        try:
            response = await operation
        except expected as exc:
            if exc.usage is not None:
                self.usage.append(exc.usage)
            return {
                "expected_error": exc.code.value,
                "usage": exc.usage.model_dump(mode="json") if exc.usage is not None else None,
                "server_execution_stopped": "UNKNOWN",
            }
        self.usage.append(response.usage)
        raise VerificationFailedError(usage=response.usage)

    async def cancellation_case(self, *, embedding: bool) -> dict[str, object]:
        self.entered.clear()

        async def invoke() -> EmbeddingResponse | ModelResponse:
            if embedding:
                return await self.embedding.embed(self.embedding_request())
            return await self.generation.generate(self.generation_request())

        task = asyncio.create_task(invoke())
        try:
            await asyncio.wait_for(self.entered.wait(), timeout=5)
            if task.done():
                response = task.result()
                self.usage.append(response.usage)
                return {"status": "NOT_RUN", "reason": "COMPLETED_BEFORE_CANCEL"}
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                caller = asyncio.current_task()
                if caller is not None and caller.cancelling():
                    raise
                return {
                    "client_cancelled": True,
                    "server_execution_stopped": "UNKNOWN",
                    "usage": None,
                }
            raise VerificationFailedError()
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def record(
        self, name: str, operation: Callable[[], Awaitable[dict[str, object]]]
    ) -> None:
        started = monotonic()
        before = self.model_requests
        usage_before = len(self.usage)
        row: dict[str, object] = {"case_id": name, "status": "PASS"}
        try:
            row.update(await operation())
        except AegisError as exc:
            row.update(status="FAIL", error=exc.code.value)
            if exc.usage is not None and len(self.usage) == usage_before:
                self.usage.append(exc.usage)
        except (httpx.HTTPError, ValueError, TypeError, KeyError, TimeoutError):
            row.update(status="FAIL", error="PREFLIGHT_OR_RESPONSE_INVALID")
        row["elapsed_seconds"] = round(monotonic() - started, 6)
        row["http_request_entries"] = self.model_requests - before
        self.cases.append(row)

    async def execute(self) -> dict[str, object]:
        started = monotonic()
        preflight: dict[str, object] = {}
        terminal_error: str | None = None
        readiness: OllamaReadiness | None = None
        phase = "warmup"
        inference_started: float | None = None
        try:
            async with asyncio.timeout(20):
                preflight = await self.preflight()
            readiness = OllamaReadiness(
                self.client,
                self.config.generation_model,
                self.embedding_model,
                generation_digest=str(self.models[self.config.generation_model]["digest"]),
                timeout_seconds=self.config.warmup_timeout_seconds,
                total_seconds=self.config.warmup_total_seconds,
            )
            await readiness.warmup()
            self.usage.extend(readiness.report.usage)
            phase = "inference"
            inference_started = monotonic()
            async with asyncio.timeout(self.config.suite_timeout_seconds):
                await self.record("generation_text", lambda: self.generation_case(action=False))
                await self.record("generation_action", lambda: self.generation_case(action=True))
                await self.record("embedding_batch_and_order", self.embeddings_case)
                for embedding in (False, True):
                    name = "embedding" if embedding else "generation"
                    await self.record(
                        f"missing_{name}_model",
                        partial(self.negative_case, embedding=embedding, timeout=False),
                    )
                for embedding in (False, True):
                    name = "embedding" if embedding else "generation"
                    await self.record(
                        f"{name}_client_timeout",
                        partial(self.negative_case, embedding=embedding, timeout=True),
                    )
                for embedding in (False, True):
                    name = "embedding" if embedding else "generation"
                    await self.record(
                        f"{name}_client_cancel",
                        partial(self.cancellation_case, embedding=embedding),
                    )
                after = await self.inventory_models()
                if any(after[name]["digest"] != row["digest"] for name, row in self.models.items()):
                    raise VerificationFailedError()
                preflight["digests_unchanged_after_run"] = True
                running = await self._json("/api/ps")
                models = running.get("models")
                preflight["loaded_models_after_run"] = (
                    [
                        {
                            key: row.get(key)
                            for key in ("name", "digest", "size_vram", "context_length")
                        }
                        for row in models
                        if isinstance(row, dict)
                    ]
                    if isinstance(models, list)
                    else None
                )
        except TimeoutError:
            terminal_error = "SUITE_DEADLINE" if phase == "inference" else "PREFLIGHT_DEADLINE"
        except AegisError as exc:
            terminal_error = exc.code.value
        except (httpx.HTTPError, ValueError, TypeError, KeyError):
            terminal_error = "SERVER_UNAVAILABLE_OR_INVALID_METADATA"
        attempted = {row["case_id"] for row in self.cases}
        for name in CASE_IDS:
            if name not in attempted:
                self.cases.append({"case_id": name, "status": "BLOCKED", "reason": terminal_error})
        core_not_run = any(row["status"] == "NOT_RUN" for row in self.cases)
        self.cases.extend(
            [
                {
                    "case_id": "real_daemon_stop_restart",
                    "status": "NOT_RUN",
                    "reason": "SHARED_DAEMON_NOT_STOPPED",
                },
                {
                    "case_id": "malformed_live_model_response",
                    "status": "NOT_RUN",
                    "reason": "OFFLINE_FAILURE_EVIDENCE_ONLY",
                },
                {
                    "case_id": "server_inference_termination",
                    "status": "NOT_RUN",
                    "reason": "LOADED_MODEL_IS_NOT_ACTIVE_REQUEST_EVIDENCE",
                },
            ]
        )
        counts = {
            status: sum(row["status"] == status for row in self.cases)
            for status in ("PASS", "FAIL", "BLOCKED", "NOT_RUN")
        }
        return {
            "schema_version": "ollama-live-r01-v2",
            "run_id": uuid4().hex,
            "created_at_utc": datetime.now(UTC).isoformat(),
            "evidence_mode": self.evidence_mode,
            "scope": "synthetic-inputs-local-generation-and-embeddings-only",
            "config": self.config.model_dump(mode="json"),
            "fixture_sha256": sha256(
                json.dumps(
                    [TEXT_PROMPT, ACTION_PROMPT, EMBEDDING_INPUTS], ensure_ascii=False
                ).encode()
            ).hexdigest(),
            "preflight": preflight,
            "warmup": (readiness.report if readiness is not None else WarmupReport()).model_dump(
                mode="json"
            ),
            "inference_elapsed_seconds": (
                round(monotonic() - inference_started, 6) if inference_started is not None else None
            ),
            "cases": self.cases,
            "counts": counts,
            "executed_status": (
                "FAIL"
                if terminal_error or counts["FAIL"] or counts["BLOCKED"]
                else "INCOMPLETE"
                if core_not_run
                else "PASS"
            ),
            "r0_status": "PARTIAL",
            "r1_status": "PARTIAL"
            if not terminal_error
            and not counts["FAIL"]
            and not counts["BLOCKED"]
            and not core_not_run
            else "NOT_ACCEPTED",
            "terminal_error": terminal_error,
            "elapsed_seconds": round(monotonic() - started, 6),
            "http_model_request_entries": self.model_requests,
            "http_metadata_request_entries": self.metadata_requests,
            "request_ledger": self.requests,
            "usage": {
                "observed_calls": [item.model_dump(mode="json") for item in self.usage],
                "aggregate_tokens": None,
                "aggregate_cost_usd": None,
                "reason": "CANCELLED_OR_TIMED_OUT_WORK_MAY_HAVE_UNKNOWN_USAGE",
            },
            "open_gates": [
                "120_CASE_DATASET_AND_80_40_SPLIT",
                "QUALITY_LATENCY_AND_OPERATING_COST_THRESHOLDS",
                "STAGING_IDENTITY_AND_SOURCE_INVENTORY",
                "DAEMON_LIFECYCLE_AND_SERVER_SIDE_CANCELLATION",
                "LIVE_MALFORMED_RESPONSE_FAILURE",
                "TASK_WIDE_TOKEN_USD_RESERVATIONS_AND_RECOVERY",
                "MODEL_DIGEST_IS_OBSERVED_BEFORE_AFTER_NOT_PER_REQUEST_ATTESTATION",
            ],
        }


async def run_live(config: LiveConfig) -> dict[str, object]:
    suite = _Suite(config, evidence_mode="live-http")
    async with httpx.AsyncClient(
        base_url=str(config.base_url),
        transport=httpx.AsyncHTTPTransport(retries=0),
        trust_env=False,
        follow_redirects=False,
        event_hooks={"request": [suite.on_request]},
    ) as client:
        suite.client = client
        return await suite.execute()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--generation-model")
    parser.add_argument("--embedding-model")
    parser.add_argument("--embedding-dimensions", type=int)
    parser.add_argument("--base-url")
    parser.add_argument("--expected-generation-digest")
    parser.add_argument("--expected-embedding-digest")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        settings = Settings()
        config = LiveConfig(
            generation_model=(
                args.generation_model if args.generation_model is not None else settings.llm_model
            ),
            embedding_model=(
                args.embedding_model
                if args.embedding_model is not None
                else settings.ollama_embedding_model
            ),
            embedding_dimensions=(
                args.embedding_dimensions
                if args.embedding_dimensions is not None
                else settings.ollama_embedding_dimensions
            ),
            base_url=args.base_url if args.base_url is not None else settings.ollama_base_url,
            warmup_timeout_seconds=settings.ollama_warmup_timeout_seconds,
            warmup_total_seconds=settings.ollama_warmup_total_seconds,
            expected_generation_digest=args.expected_generation_digest,
            expected_embedding_digest=args.expected_embedding_digest,
        )
    except (ValidationError, SettingsError):
        print(json.dumps({"error": "INVALID_LIVE_CONFIGURATION"}), file=sys.stderr)
        raise SystemExit(2) from None
    inventory = environment_inventory()
    report = asyncio.run(run_live(config))
    report["environment"] = inventory
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                key: report[key]
                for key in (
                    "run_id",
                    "counts",
                    "executed_status",
                    "r0_status",
                    "r1_status",
                    "terminal_error",
                )
            }
        )
    )
    if report["executed_status"] != "PASS":
        raise SystemExit(2 if report["executed_status"] == "INCOMPLETE" else 1)


if __name__ == "__main__":
    main()
