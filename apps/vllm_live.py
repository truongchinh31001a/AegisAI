"""Real-HTTP WSL pilot; unchanged Ollama embeddings, explicit fallback, bounded probes."""

import argparse
import asyncio
import json
import os
import subprocess
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from functools import partial
from hashlib import sha256
from pathlib import Path
from time import monotonic
from uuid import uuid4

import httpx

from aegis.core.config import Settings
from aegis.core.embeddings import EmbeddingModel, EmbeddingRequest
from aegis.core.errors import (
    AegisError,
    InvalidInputError,
    OperationTimeoutError,
    VerificationFailedError,
)
from aegis.core.llm import ModelMessage, ModelRequest
from apps.adapters.ollama import OllamaProvider
from apps.adapters.ollama_embeddings import OllamaEmbeddingProvider
from apps.adapters.vllm import VLLMProvider
from apps.ollama_live import ACTION_PROMPT, EMBEDDING_INPUTS, TEXT_PROMPT
from apps.ollama_r1_technical import FaultProxy, payload_faults

MODEL = "aegis-qwen3-4b"
EMBEDDING = "qwen3-embedding:0.6b"
DIGEST = "ac6da0dfba84a81fdbfbaf330198c33cd77c4cdfc53e8bc50eb581914a15621d"
OLLAMA_CHAT = "qwen3:4b-instruct-2507-q4_K_M"


def metric(text: str, name: str) -> float:
    rows = [
        line
        for line in text.splitlines()
        if line.startswith(name + "{") or line.startswith(name + " ")
    ]
    if not rows:
        raise VerificationFailedError()
    return sum(float(line.rsplit(" ", 1)[1]) for line in rows)


class Pilot:
    def __init__(self, root: Path, distro: str) -> None:
        self.root, self.distro = root, distro
        self.secret = (root / "api-key").read_text().strip()
        self.headers = {"Authorization": "Bearer " + self.secret}
        self.state = json.loads((root / "service-state.json").read_text())
        self.cases: list[dict[str, object]] = []
        self.samples: list[dict[str, int | str]] = []
        self.client: httpx.AsyncClient
        self.ollama: httpx.AsyncClient
        self.embed_model = EmbeddingModel(
            provider="ollama", name=EMBEDDING, revision=DIGEST, dimensions=1024
        )

    async def control(self, action: str) -> dict[str, object]:
        controller = Path(__file__).with_name("vllm_wsl_service.py").resolve()
        path = await asyncio.to_thread(
            subprocess.run,
            ["wsl", "-d", self.distro, "--", "wslpath", "-u", controller.as_posix()],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        result = await asyncio.to_thread(
            subprocess.run,
            ["wsl", "-d", self.distro, "--", "python3", path.stdout.strip(), action],
            capture_output=True,
            text=True,
            check=True,
            timeout=90,
        )
        self.state = json.loads((self.root / "service-state.json").read_text())
        data = json.loads(result.stdout)
        if not isinstance(data, dict):
            raise VerificationFailedError()
        return data

    def log(self) -> str:
        name = Path(self.state["log"]).name
        if not name.startswith("serve-") or not name.endswith(".log"):
            raise VerificationFailedError()
        return (self.root / name).read_text(errors="replace").replace(self.secret, "[REDACTED]")

    async def ready(self) -> None:
        async with asyncio.timeout(180):
            while True:
                try:
                    if (await self.client.get("/health", timeout=2)).status_code == 200:
                        return
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.5)

    async def sample(self) -> None:
        row = await asyncio.to_thread(
            subprocess.run,
            [
                "nvidia-smi",
                "--id=0",
                "--query-gpu=memory.total,memory.used,memory.free",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if row.returncode == 0:
            total, used, free = (int(v.strip()) for v in row.stdout.strip().split(","))
            self.samples.append(
                {
                    "utc": datetime.now(UTC).isoformat(),
                    "total_mib": total,
                    "used_mib": used,
                    "free_mib": free,
                }
            )

    async def monitor(self, finished: asyncio.Event) -> None:
        while not finished.is_set() and len(self.samples) < 1800:
            await self.sample()
            try:
                await asyncio.wait_for(finished.wait(), timeout=0.5)
            except TimeoutError:
                pass

    async def record(
        self, name: str, operation: Callable[[], Awaitable[dict[str, object]]]
    ) -> None:
        row: dict[str, object] = {"case_id": name, "status": "PASS"}
        started = monotonic()
        try:
            row.update(await operation())
        except AegisError as error:
            row.update(status="FAIL", error=error.code.value)
        except (
            httpx.HTTPError,
            TimeoutError,
            ValueError,
            KeyError,
            subprocess.SubprocessError,
        ) as error:
            row.update(status="FAIL", error_type=type(error).__name__)
        row["elapsed_seconds"] = round(monotonic() - started, 6)
        self.cases.append(row)

    async def generation(self, action: bool = False) -> dict[str, object]:
        response = await VLLMProvider(self.client).generate(
            ModelRequest(
                model=MODEL,
                messages=(
                    ModelMessage(role="user", content=ACTION_PROMPT if action else TEXT_PROMPT),
                ),
                output_mode="action" if action else "text",
                max_output_tokens=64,
                timeout_seconds=90.0,
            )
        )
        if action:
            proposal = response.structured_action
            if (
                proposal is None
                or proposal.type != "STOP"
                or proposal.reason != "synthetic-live-check"
            ):
                raise VerificationFailedError()
        elif response.messages[0].content.strip() != "AEGIS_LIVE_OK":
            raise VerificationFailedError()
        return {"provider": response.provider, "usage": response.usage.model_dump(mode="json")}

    async def embeddings(self) -> dict[str, object]:
        tags = (await self.ollama.get("/api/tags", timeout=5)).json()["models"]
        if not any(row["name"] == EMBEDDING and row["digest"] == DIGEST for row in tags):
            raise VerificationFailedError()
        provider = OllamaEmbeddingProvider(self.ollama, self.embed_model)
        responses = []
        for inputs in [
            EMBEDDING_INPUTS,
            tuple(reversed(EMBEDDING_INPUTS)),
            (EMBEDDING_INPUTS[0],),
            (EMBEDDING_INPUTS[1],),
        ]:
            responses.append(
                await provider.embed(
                    EmbeddingRequest(model=self.embed_model, inputs=inputs, timeout_seconds=120.0)
                )
            )
        base, reverse, first, second = responses
        pairs = [
            (base.vectors[0], reverse.vectors[1]),
            (base.vectors[1], reverse.vectors[0]),
            (base.vectors[0], first.vectors[0]),
            (base.vectors[1], second.vectors[0]),
        ]
        deltas = [
            max(abs(a - b) for a, b in zip(x.values, y.values, strict=True)) for x, y in pairs
        ]
        if max(deltas) > 0.0001 or base.vectors[0] == base.vectors[1]:
            raise VerificationFailedError()
        await self.generation()
        await self.sample()
        return {
            "dimensions": 1024,
            "embedding_digest": DIGEST,
            "order_max_deltas": deltas,
            "generation_with_embedding_resident": True,
            "usage": [r.usage.model_dump(mode="json") for r in responses],
        }

    async def negative(self, embedding: bool, timeout: bool) -> dict[str, object]:
        expected = OperationTimeoutError if timeout else InvalidInputError
        name = "aegis-pilot-missing-" + uuid4().hex
        try:
            if embedding:
                model = (
                    self.embed_model
                    if timeout
                    else self.embed_model.model_copy(update={"name": name})
                )
                await OllamaEmbeddingProvider(self.ollama, model).embed(
                    EmbeddingRequest(
                        model=model,
                        inputs=("Synthetic negative check",),
                        timeout_seconds=0.000001 if timeout else 5.0,
                    )
                )
            else:
                await VLLMProvider(self.client).generate(
                    ModelRequest(
                        model=MODEL if timeout else name,
                        messages=(ModelMessage(role="user", content="Synthetic negative check"),),
                        timeout_seconds=0.000001 if timeout else 5.0,
                        max_output_tokens=16,
                    )
                )
        except expected as error:
            return {"expected_error": error.code.value, "server_kernel_stopped": "UNKNOWN"}
        raise VerificationFailedError()

    async def streams(self, graceful: bool) -> dict[str, object]:
        ids = ["pilot-" + uuid4().hex for _ in range(2)]
        reached = [asyncio.Event(), asyncio.Event()]
        chunks = [0, 0]
        reasons: list[str | None] = [None, None]
        start_log = len(self.log())

        async def stream(index: int) -> None:
            prompt = (
                "Count from 1 to 160, one number per line. End after 160. No explanations."
                if graceful
                else "Count from 1 to 1000000, one per line, without stopping."
            )
            async with self.client.stream(
                "POST",
                "/v1/chat/completions",
                headers={"X-Request-Id": ids[index]},
                json={
                    "model": MODEL,
                    "messages": [{"role": "user", "content": prompt}],
                    "stream": True,
                    "max_tokens": 1024,
                    "temperature": 0,
                },
                timeout=90,
            ) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line.startswith("data: ") or line == "data: [DONE]":
                        continue
                    row = json.loads(line[6:])
                    if not row.get("choices"):
                        continue
                    choice = row["choices"][0]
                    if choice.get("finish_reason"):
                        reasons[index] = choice["finish_reason"]
                    if choice.get("delta", {}).get("content"):
                        chunks[index] += 1
                    if chunks[index] >= 4:
                        reached[index].set()

        operations = [asyncio.create_task(stream(i)) for i in range(2)]
        try:
            async with asyncio.timeout(100):
                await asyncio.gather(*(event.wait() for event in reached))
                running = metric(
                    (await self.client.get("/metrics", timeout=5)).text, "vllm:num_requests_running"
                )
                active = running == 2 and all(not op.done() for op in operations)
                if graceful:
                    signalled = await self.control("signal")
                    await asyncio.gather(*operations)
                    until = monotonic() + 15
                    while monotonic() < until:
                        state = await self.control("status")
                        if state["alive"] is False:
                            break
                        await asyncio.sleep(0.2)
                    else:
                        raise VerificationFailedError() from None
                    if not active or reasons != ["stop", "stop"] or signalled.get("forced_stop"):
                        raise VerificationFailedError()
                    await self.control("start")
                    await self.ready()
                    await self.generation()
                    return {
                        "two_active_at_signal": True,
                        "running_metric_before_signal": running,
                        "finish_reasons": reasons,
                        "native_sigterm": True,
                        "forced_stop": False,
                        "aegis_admission_gate_used": False,
                        "restarted_and_inferred": True,
                    }
                before = chunks[1]
                operations[0].cancel()
                await asyncio.gather(operations[0], return_exceptions=True)
                until = monotonic() + 10
                while monotonic() < until:
                    lines = self.log()[start_log:].splitlines()
                    if (
                        any("Aborted request" in line and ids[0] in line for line in lines)
                        and chunks[1] >= before + 4
                    ):
                        break
                    await asyncio.sleep(0.05)
                survivor = chunks[1] >= before + 4 and not operations[1].done()
                operations[1].cancel()
                await asyncio.gather(operations[1], return_exceptions=True)
                until = monotonic() + 10
                while monotonic() < until:
                    events = [
                        line
                        for line in self.log()[start_log:].splitlines()
                        if "Aborted request" in line and any(rid in line for rid in ids)
                    ]
                    metrics = (await self.client.get("/metrics", timeout=5)).text
                    idle = (
                        metric(
                            metrics,
                            "vllm:num_requests_running",
                        )
                        == 0
                    )
                    cache_empty = metric(metrics, "vllm:kv_cache_usage_perc") == 0
                    if (
                        all(any(rid in line for line in events) for rid in ids)
                        and idle
                        and cache_empty
                    ):
                        break
                    await asyncio.sleep(0.1)
                else:
                    raise VerificationFailedError()
                if not active or not survivor:
                    raise VerificationFailedError()
                return {
                    "two_active": active,
                    "survivor_continued": survivor,
                    "request_ids": ids,
                    "abort_events": events,
                    "scheduler_idle_after": idle,
                    "kv_cache_empty_after": cache_empty,
                    "kernel_preemption_attested": False,
                }
        finally:
            for operation in operations:
                if not operation.done():
                    operation.cancel()
            await asyncio.gather(*operations, return_exceptions=True)

    async def malformed(self) -> dict[str, object]:
        proxy = FaultProxy("http://127.0.0.1:18080", chat_completions=True, headers=self.headers)
        proxy.start()
        try:
            proxy.mode = "chat_json"
            async with httpx.AsyncClient(base_url=proxy.base_url, trust_env=False) as client:
                try:
                    await VLLMProvider(client).generate(
                        ModelRequest(
                            model=MODEL,
                            messages=(ModelMessage(role="user", content=TEXT_PROMPT),),
                            max_output_tokens=64,
                        )
                    )
                except VerificationFailedError:
                    if len(proxy.ledger) != 1:
                        raise VerificationFailedError() from None
                    return {
                        "evidence_mode": "LIVE_HTTP_FAULT_INJECTION",
                        "proxy_record": proxy.ledger[0],
                    }
            raise VerificationFailedError()
        finally:
            await asyncio.to_thread(proxy.close)

    async def fallback(self) -> dict[str, object]:
        await self.control("stop")
        response = await OllamaProvider(self.ollama).generate(
            ModelRequest(
                model=OLLAMA_CHAT,
                messages=(ModelMessage(role="user", content=TEXT_PROMPT),),
                max_output_tokens=64,
                timeout_seconds=120.0,
            )
        )
        if response.messages[0].content.strip() != "AEGIS_LIVE_OK":
            raise VerificationFailedError()
        env = dict(os.environ)
        env["OLLAMA_HOST"] = "127.0.0.1:11434"
        await asyncio.to_thread(
            subprocess.run,
            ["ollama", "stop", OLLAMA_CHAT],
            env=env,
            capture_output=True,
            text=True,
            check=True,
            timeout=20,
        )
        async with asyncio.timeout(20):
            while any(
                row["name"] == OLLAMA_CHAT
                for row in (await self.ollama.get("/api/ps")).json()["models"]
            ):
                await asyncio.sleep(0.2)
        await self.control("start")
        await self.ready()
        await self.generation()
        return {
            "fallback_provider": response.provider,
            "explicit_switch": True,
            "vllm_stopped_before_ollama_chat_load": True,
            "ollama_daemon_restarted": False,
            "fallback_usage": response.usage.model_dump(mode="json"),
            "pilot_restored": True,
        }

    async def run(self) -> dict[str, object]:
        finished = asyncio.Event()
        monitor = asyncio.create_task(self.monitor(finished))
        try:
            async with (
                httpx.AsyncClient(
                    base_url="http://127.0.0.1:18080",
                    headers=self.headers,
                    trust_env=False,
                    follow_redirects=False,
                ) as self.client,
                httpx.AsyncClient(
                    base_url="http://127.0.0.1:11434", trust_env=False
                ) as self.ollama,
            ):
                await self.ready()
                await self.record("generation_text", lambda: self.generation())
                await self.record("generation_action", lambda: self.generation(True))
                await self.record("embedding_batch_order_and_coexistence", self.embeddings)
                for embedding in (False, True):
                    for timeout in (False, True):
                        await self.record(
                            ("embedding" if embedding else "generation")
                            + ("_client_timeout" if timeout else "_missing_model"),
                            partial(self.negative, embedding, timeout),
                        )
                await self.record("malformed_http_generation", self.malformed)
                self.cases.extend(
                    await payload_faults(
                        "http://127.0.0.1:11434", Settings(), self.embed_model, include_chat=False
                    )
                )
                await self.record("concurrent_cancellation", lambda: self.streams(False))
                await self.record("native_active_graceful_drain", lambda: self.streams(True))
                await self.record("explicit_ollama_fallback_and_restore", self.fallback)
        finally:
            finished.set()
            await monitor
        counts = {s: sum(row["status"] == s for row in self.cases) for s in ("PASS", "FAIL")}
        minimum = min(int(s["free_mib"]) for s in self.samples)
        return {
            "schema_version": "vllm-pilot-r1-v1",
            "evidence_mode": "live-http",
            "created_at_utc": datetime.now(UTC).isoformat(),
            "cases": self.cases,
            "counts": counts,
            "executed_status": "PASS" if not counts["FAIL"] else "FAIL",
            "r1_status": "PARTIAL",
            "default_provider": "ollama",
            "pilot_provider": "vllm",
            "embedding_model": self.embed_model.model_dump(mode="json"),
            "model_manifest": json.loads((self.root / "model-manifest.json").read_text()),
            "gpu_samples": self.samples,
            "minimum_observed_free_mib": minimum,
            "headroom_warning": minimum < 512,
            "gpu_samples_include_other_desktop_apps": True,
            "source_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
            "kernel_preemption": "UNSUPPORTED",
            "quality_dataset": "NOT_RUN",
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--distro", default="Ubuntu-24.04")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a fresh evidence path")
    pilot = Pilot(args.state_dir, args.distro)
    try:

        async def bounded() -> dict[str, object]:
            async with asyncio.timeout(900):
                return await pilot.run()

        report = asyncio.run(bounded())
    except (
        AegisError,
        httpx.HTTPError,
        TimeoutError,
        ValueError,
        subprocess.SubprocessError,
    ) as error:
        report = {
            "executed_status": "FAIL",
            "error_type": type(error).__name__,
            "cases": pilot.cases,
            "gpu_samples": pilot.samples,
        }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                k: report.get(k)
                for k in [
                    "executed_status",
                    "counts",
                    "minimum_observed_free_mib",
                    "headroom_warning",
                    "error_type",
                ]
            }
        )
    )
    if report["executed_status"] != "PASS":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
