"""Active-request shutdown probes; distinguish native stop, Aegis drain, kernel capability."""

import argparse
import asyncio
import json
import subprocess
from hashlib import sha256
from pathlib import Path

import httpx
from pydantic import HttpUrl

from aegis.core.config import Settings
from aegis.core.embeddings import EmbeddingRequest
from aegis.core.errors import AegisError, ProviderUnavailableError
from aegis.core.llm import ModelMessage, ModelRequest
from apps.adapters.ollama import OllamaProvider
from apps.adapters.ollama_embeddings import OllamaEmbeddingProvider
from apps.ollama_acceptance import OwnedDaemon, wait_up
from apps.ollama_drain import DrainingEmbeddingProvider, DrainingLLMProvider, RequestDrain
from apps.ollama_r1_technical import (
    LogWindow,
    endpoint_unavailable,
    owned_processes_exited,
    task_events,
    wait_started,
)
from apps.ollama_runtime import configured_runtime


async def native_active_stop(
    client: httpx.AsyncClient, daemon: OwnedDaemon, model: str
) -> dict[str, object]:
    tree = await asyncio.to_thread(daemon.process_tree)
    chunks = 0
    done = False
    signalled = False
    transport_error: str | None = None
    code: int | None = None
    try:
        async with asyncio.timeout(40):
            async with client.stream(
                "POST",
                "/api/chat",
                json={
                    "model": model,
                    "stream": True,
                    "messages": [
                        {
                            "role": "user",
                            "content": "Count from 1 to 1000000, one per line. Do not stop early.",
                        }
                    ],
                    "options": {"num_predict": 1024, "temperature": 0},
                },
                timeout=30,
            ) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line:
                        continue
                    row = json.loads(line)
                    done |= row.get("done") is True
                    if row.get("message", {}).get("content"):
                        chunks += 1
                    if chunks >= 4 and not done and not signalled:
                        signalled = True
                        code = await asyncio.to_thread(daemon.graceful_stop)
    except (httpx.ReadError, httpx.RemoteProtocolError) as error:
        transport_error = type(error).__name__
    exited = await owned_processes_exited(tree)
    return {
        "case_id": "native_active_signal_drain",
        "status": "PASS" if signalled and done and code == 0 and exited else "UNSUPPORTED",
        "signal_sent_while_response_active": signalled,
        "exit_code": code,
        "normal_done_received": done,
        "content_chunks_received": chunks,
        "transport_error": transport_error,
        "owned_processes_exited": exited,
        "scope": "NATIVE_CONSOLE_SIGNAL_WITHOUT_AEGIS_ADMISSION_GATE",
        "kernel_preemption_attested": False,
    }


async def gated_active_drain(
    client: httpx.AsyncClient, daemon: OwnedDaemon, settings: Settings
) -> dict[str, object]:
    runtime = await configured_runtime(client, settings)
    await runtime.warmup()
    gate = RequestDrain()
    generation = DrainingLLMProvider(OllamaProvider(client), gate)
    embedding = DrainingEmbeddingProvider(
        OllamaEmbeddingProvider(client, runtime.embedding_model), gate
    )
    window = LogWindow(daemon)
    sent: list[str] = []

    async def dispatched(request: httpx.Request) -> None:
        sent.append(request.url.path)

    client.event_hooks["request"].append(dispatched)
    operations = [
        asyncio.create_task(
            generation.generate(
                ModelRequest(
                    model=settings.llm_model,
                    max_output_tokens=1024,
                    timeout_seconds=60.0,
                    messages=(
                        ModelMessage(
                            role="user",
                            content=(
                                f"Synthetic request {i}. Count from 1 to 160, one number per line. "
                                "End after 160. No explanations."
                            ),
                        ),
                    ),
                )
            )
        )
        for i in range(2)
    ]
    drain: asyncio.Task[None] | None = None
    try:
        async with asyncio.timeout(80):
            await wait_started(window, 2)
            events = task_events(window.text())
            active = gate.active == 2 and all(not operation.done() for operation in operations)
            running_slots = [
                list(pair) for pair, states in events.items() if "release" not in states
            ]
            backend_ready_before = await runtime.is_ready()
            drain = asyncio.create_task(gate.drain(60.0))
            while gate.accepting:
                await asyncio.sleep(0)
            ready_during_drain = await gate.is_ready(runtime.is_ready)
            before_rejected = len(sent)
            refused: list[str] = []
            try:
                await generation.generate(
                    ModelRequest(
                        model=settings.llm_model,
                        messages=(ModelMessage(role="user", content="Synthetic late request"),),
                    )
                )
            except ProviderUnavailableError:
                refused.append("generation")
            try:
                await embedding.embed(
                    EmbeddingRequest(
                        model=runtime.embedding_model, inputs=("Synthetic late embedding",)
                    )
                )
            except ProviderUnavailableError:
                refused.append("embedding")
            no_late_http = len(sent) == before_rejected
            responses = await asyncio.gather(*operations)
            await drain
            finished = all(response.messages for response in responses)
            active_after = gate.active
            tree = await asyncio.to_thread(daemon.process_tree)
            code = await asyncio.to_thread(daemon.graceful_stop)
            exited = await owned_processes_exited(tree)
            down = await endpoint_unavailable(client)
            passed = (
                active
                and len(running_slots) == 2
                and backend_ready_before
                and not ready_during_drain
                and set(refused) == {"generation", "embedding"}
                and no_late_http
                and finished
                and active_after == 0
                and code == 0
                and exited
                and down
            )
            return {
                "case_id": "aegis_graceful_drain_active",
                "status": "PASS" if passed else "FAIL",
                "scope": "AEGIS_GATE_DRAINS_BEFORE_NATIVE_SIGNAL",
                "active_at_drain_start": 2 if active else gate.active,
                "running_task_slots_at_start": running_slots,
                "readiness_during_drain": ready_during_drain,
                "rejected_late_requests": refused,
                "late_requests_reached_ollama": not no_late_http,
                "original_requests_completed": len(responses),
                "original_usage": [
                    response.usage.model_dump(mode="json") for response in responses
                ],
                "active_before_signal": active_after,
                "backend_exit_code": code,
                "owned_processes_exited": exited,
                "endpoint_unavailable": down,
                "runner_events": window.evidence(),
            }
    finally:
        client.event_hooks["request"].remove(dispatched)
        if drain is not None and not drain.done():
            drain.cancel()
            await asyncio.gather(drain, return_exceptions=True)
        await gate.abort()
        await asyncio.gather(*operations, return_exceptions=True)


async def probes(daemon: OwnedDaemon, cases: list[dict[str, object]]) -> None:
    settings = Settings(ollama_base_url=HttpUrl(daemon.base_url))
    async with httpx.AsyncClient(
        base_url=daemon.base_url, trust_env=False, follow_redirects=False
    ) as client:
        daemon.start()
        await wait_up(client, daemon)
        runtime = await configured_runtime(client, settings)
        await runtime.warmup()
        cases.append(await native_active_stop(client, daemon, settings.llm_model))
        daemon.start()
        await wait_up(client, daemon)
        cases.append(await gated_active_drain(client, daemon, settings))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ollama-executable", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a fresh evidence path")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    daemon = OwnedDaemon(args.ollama_executable, args.output, console=True, parallel=2)
    cases: list[dict[str, object]] = [
        {
            "case_id": "per_request_gpu_kernel_preemption",
            "status": "UNSUPPORTED",
            "scope": "EXPOSED_OLLAMA_HTTP_BACKEND_CAPABILITY",
            "reason": "NO_EXPOSED_PER_REQUEST_CUDA_KERNEL_ABORT_OR_ATTESTATION",
            "process_kill_is_not_kernel_preemption_proof": True,
            "device_reset_attempted": False,
            "driver_modified": False,
            "reference": "https://docs.nvidia.com/cuda/cuda-runtime-api/cuda_runtime_api/group__CUDART__STREAM.html",
        }
    ]
    terminal_error: str | None = None
    try:

        async def bounded() -> None:
            async with asyncio.timeout(300):
                await probes(daemon, cases)

        asyncio.run(bounded())
    except (
        AegisError,
        httpx.HTTPError,
        RuntimeError,
        TimeoutError,
        ValueError,
        subprocess.SubprocessError,
    ) as error:
        terminal_error = type(error).__name__
    finally:
        daemon.close()
        counts = {
            s: sum(case["status"] == s for case in cases)
            for s in ("PASS", "FAIL", "UNSUPPORTED", "INCONCLUSIVE")
        }
        report = {
            "schema_version": "ollama-active-shutdown-v1",
            "evidence_mode": "live-http",
            "cases": cases,
            "counts": counts,
            "terminal_error": terminal_error,
            "r1_status": "PARTIAL",
            "owned_daemon_stopped": True,
            "source_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
            "drain_source_sha256": sha256(
                Path(__file__).with_name("ollama_drain.py").read_bytes()
            ).hexdigest(),
        }
        report["executed_status"] = (
            "FAIL"
            if terminal_error or counts["FAIL"]
            else "INCOMPLETE"
            if counts["UNSUPPORTED"] or counts["INCONCLUSIVE"]
            else "PASS"
        )
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"counts": counts, "terminal_error": terminal_error}))
    if report["executed_status"] == "FAIL":
        raise SystemExit(1)
    if report["executed_status"] == "INCOMPLETE":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
