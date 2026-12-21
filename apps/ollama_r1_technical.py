"""Explicit isolated R1 technical probes; real sockets, labelled HTTP fault injection."""

import argparse
import asyncio
import json
import re
import subprocess
import sys
import threading
from copy import deepcopy
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from time import monotonic
from typing import Literal

import httpx
from pydantic import HttpUrl

from aegis.core.config import Settings
from aegis.core.embeddings import EmbeddingModel, EmbeddingRequest
from aegis.core.errors import AegisError, VerificationFailedError
from aegis.core.llm import ModelMessage, ModelRequest
from apps.adapters.ollama import OllamaProvider
from apps.adapters.ollama_embeddings import OllamaEmbeddingProvider
from apps.ollama_acceptance import OwnedDaemon, run_acceptance, wait_up
from apps.ollama_runtime import configured_runtime

FAULTS = (
    "chat_json",
    "embed_json",
    "dimension",
    "zero",
    "string",
    "boolean",
    "nan",
    "infinity",
    "count",
    "model",
)


def mutate(payload: dict[str, object], mode: str) -> bytes:
    """Faults are test infrastructure and never represented as native model output."""
    row = deepcopy(payload)
    if mode in {"chat_json", "embed_json"}:
        return b'{"synthetic_broken_json":'
    if mode == "pass":
        return json.dumps(row).encode()
    if mode == "model":
        row["model"] = "synthetic-wrong-model"
    else:
        vectors = row["embeddings"]
        if not isinstance(vectors, list) or not vectors or not isinstance(vectors[0], list):
            raise ValueError("Upstream embedding payload was already malformed")
        if mode == "dimension":
            vectors[0] = vectors[0][:-1]
        elif mode == "zero":
            vectors[0] = [0.0] * len(vectors[0])
        elif mode == "count":
            vectors.pop()
        elif mode in {"string", "boolean", "nan", "infinity"}:
            vectors[0][0] = {
                "string": "1.0",
                "boolean": True,
                "nan": float("nan"),
                "infinity": float("inf"),
            }[mode]
        else:
            raise ValueError("Unknown fault")
    return json.dumps(row).encode()


class FaultProxy:
    def __init__(
        self,
        upstream: str,
        *,
        chat_completions: bool = False,
        headers: dict[str, str] | None = None,
    ) -> None:
        origin = HttpUrl(upstream)
        if (
            origin.host != "127.0.0.1"
            or origin.scheme != "http"
            or origin.path not in {None, "/"}
            or origin.username is not None
            or origin.password is not None
            or origin.query is not None
            or origin.fragment is not None
        ):
            raise ValueError("Proxy upstream must be owned loopback HTTP")
        self.upstream = upstream
        self.headers = dict(headers or {})
        self.paths = {"/v1/chat/completions"} if chat_completions else {"/api/chat", "/api/embed"}
        self.mode = "pass"
        self.ledger: list[dict[str, object]] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_POST(self) -> None:
                if self.path not in owner.paths or len(owner.ledger) >= 16:
                    self.send_error(400)
                    return
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 262144:
                    self.send_error(413)
                    return
                data = self.rfile.read(length)
                try:
                    with httpx.Client(
                        base_url=owner.upstream, trust_env=False, follow_redirects=False, timeout=90
                    ) as client:
                        response = client.post(
                            self.path,
                            content=data,
                            headers={"Content-Type": "application/json", **owner.headers},
                        )
                    response.raise_for_status()
                    wire = mutate(response.json(), owner.mode)
                    owner.ledger.append(
                        {
                            "mode": owner.mode,
                            "path": self.path,
                            "upstream_status": response.status_code,
                            "upstream_sha256": sha256(response.content).hexdigest(),
                            "downstream_sha256": sha256(wire).hexdigest(),
                        }
                    )
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(wire)))
                    self.end_headers()
                    self.wfile.write(wire)
                except (httpx.HTTPError, ValueError, KeyError, TypeError):
                    self.send_error(502)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"

    def start(self) -> None:
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def task_events(text: str) -> dict[tuple[int, int], set[str]]:
    """Task+slot pairing; never accept an unrelated task's release as cancellation."""
    result: dict[tuple[int, int], set[str]] = {}
    cancelled = set(re.findall(r"cancel task, id_task = (\d+)", text))
    for line in text.splitlines():
        match = re.search(r"slot\s+(launch_slot_|release):\s+id\s+(\d+) \| task (\d+) \|", line)
        if match:
            key = int(match[2]), int(match[3])
            result.setdefault(key, set()).add("start" if match[1] == "launch_slot_" else "release")
            if match[3] in cancelled:
                result[key].add("cancel")
    return result


class LogWindow:
    def __init__(self, daemon: OwnedDaemon) -> None:
        self.path = daemon.output.with_name(
            f"{daemon.output.stem}.daemon-{len(daemon.pids) - 1}.log"
        )
        self.offset = self.path.stat().st_size

    def text(self) -> str:
        return self.path.read_bytes()[self.offset :].decode("utf-8", errors="replace")

    def evidence(self) -> list[str]:
        return [
            line
            for line in self.text().splitlines()
            if any(
                mark in line
                for mark in (
                    "processing task",
                    "cancel task",
                    "stop processing",
                    "all slots are idle",
                )
            )
            and not any(mark in line for mark in ("env=", "server config", "extra_envs="))
        ]


async def wait_started(window: LogWindow, count: int = 1) -> None:
    async with asyncio.timeout(10):
        while sum("start" in events for events in task_events(window.text()).values()) < count:
            await asyncio.sleep(0.005)


async def wait_released(window: LogWindow, expected: int, *, idle: bool = False) -> bool:
    deadline = monotonic() + 10
    while monotonic() < deadline:
        text = window.text()
        events = task_events(text)
        quiescent = all("release" in states for states in events.values()) and text.rfind(
            "all slots are idle"
        ) > text.rfind("stop processing")
        if sum(
            {"start", "cancel", "release"} <= states for states in events.values()
        ) >= expected and (not idle or quiescent):
            return True
        await asyncio.sleep(0.02)
    return False


async def owned_processes_exited(pids: list[int]) -> bool:
    if not pids or any(type(pid) is not int or pid <= 0 for pid in pids):
        raise ValueError("Invalid owned PID snapshot")
    if sys.platform != "win32":
        raise ValueError("Owned process exit query requires Windows")
    script = (
        "@(Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -in "
        f"@({','.join(map(str, pids))}) "
        "}).Count | ConvertTo-Json -Compress"
    )
    result = await asyncio.to_thread(
        subprocess.run,
        ["powershell", "-NoProfile", "-Command", script],
        capture_output=True,
        text=True,
        timeout=10,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return result.returncode == 0 and result.stdout.strip() == "0"


async def endpoint_unavailable(client: httpx.AsyncClient) -> bool:
    try:
        await client.get("/api/version", timeout=2)
    except (httpx.ConnectError, httpx.ConnectTimeout):
        return True
    return False


def batch_cancel_proven(
    control: dict[tuple[int, int], set[str]],
    cancelled: dict[tuple[int, int], set[str]],
    count: int,
    *,
    client_cancelled: bool,
    idle: bool,
) -> bool:
    """Identical batch control proves queued work stopped, not kernel preemption."""
    return (
        client_cancelled
        and idle
        and count > 1
        and len(control) == count
        and all({"start", "release"} <= events for events in control.values())
        and 0 < len(cancelled) < count
        and all({"start", "release"} <= events for events in cancelled.values())
    )


async def embedding_cancel(
    client: httpx.AsyncClient, daemon: OwnedDaemon, model: EmbeddingModel
) -> dict[str, object]:
    request = EmbeddingRequest(
        model=model,
        # Distinct inputs, near the 4096-token runtime context; explicit bounded
        # second workload after the initial short-prefill probe was inconclusive.
        inputs=tuple(
            f"Document {i}: " + "".join(f" s{j:03d}" for j in range(650)) for i in range(16)
        ),
        timeout_seconds=30.0,
    )
    control_window = LogWindow(daemon)
    control_result = await OllamaEmbeddingProvider(client, model).embed(request)
    control = task_events(control_window.text())
    control_events = control_window.evidence()
    window = LogWindow(daemon)
    operation = asyncio.create_task(OllamaEmbeddingProvider(client, model).embed(request))
    cancelled = False
    try:
        await wait_started(window)
        if not operation.done():
            operation.cancel()
            try:
                await operation
            except asyncio.CancelledError:
                cancelled = True
        released = await wait_released(window, 1, idle=True) if cancelled else False
        text = window.text()
        stopped = task_events(text)
        idle = text.rfind("all slots are idle") > text.rfind("stop processing")
        batch_stopped = batch_cancel_proven(
            control, stopped, len(request.inputs), client_cancelled=cancelled, idle=idle
        )
        events = window.evidence()
        recovered = await OllamaEmbeddingProvider(client, model).embed(
            EmbeddingRequest(model=model, inputs=("Synthetic recovery after cancel",))
        )
        return {
            "case_id": "embedding_server_cancel",
            "status": "PASS" if cancelled and (released or batch_stopped) else "INCONCLUSIVE",
            "reason": None
            if released or batch_stopped
            else "NO_MATCHING_SERVER_CANCEL_ACK_OR_BATCH_STOP_PROOF",
            "scope": "BATCH_REMAINDER_CANCELLED_WITH_INFLIGHT_PREFILL_DRAIN",
            "batch_remainder_stopped": batch_stopped,
            "inflight_kernel_preemption": "NOT_PROVEN",
            "control_vectors": len(control_result.vectors),
            "control_started_tasks": len(control),
            "cancelled_started_tasks": len(stopped),
            "control_runner_events": control_events,
            "identical_control_and_cancelled_inputs": True,
            "client_cancelled_after_runner_start": cancelled,
            "matching_runner_cancel_release": released,
            "runner_events": events,
            "recovery_dimensions": len(recovered.vectors[0].values),
            "usage": None,
            "input_count": len(request.inputs),
            "input_characters": sum(map(len, request.inputs)),
        }
    finally:
        if not operation.done():
            operation.cancel()
        await asyncio.gather(operation, return_exceptions=True)


async def concurrent_cancel(
    client: httpx.AsyncClient, daemon: OwnedDaemon, model: str
) -> dict[str, object]:
    window = LogWindow(daemon)
    reached = [asyncio.Event(), asyncio.Event()]
    chunks = [0, 0]
    done = [False, False]

    async def stream(index: int) -> None:
        async with client.stream(
            "POST",
            "/api/chat",
            json={
                "model": model,
                "stream": True,
                "messages": [
                    {
                        "role": "user",
                        "content": (
                            f"Synthetic stream {index}. Count from 1 to 1000000, "
                            "one per line, without stopping."
                        ),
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
                done[index] |= row.get("done") is True
                if row.get("message", {}).get("content"):
                    chunks[index] += 1
                    if chunks[index] >= 4:
                        reached[index].set()

    first = asyncio.create_task(stream(0))
    second: asyncio.Task[None] | None = None
    try:
        async with asyncio.timeout(25):
            await reached[0].wait()
            second = asyncio.create_task(stream(1))
            await reached[1].wait()
            active = not first.done() and not second.done()
            starts = list(task_events(window.text()))
            before = chunks[1]
            first.cancel()
            await asyncio.gather(first, return_exceptions=True)
            release_first = await wait_released(window, 1)
            while chunks[1] < before + 4 and not second.done():
                await asyncio.sleep(0.01)
            survivor = chunks[1] >= before + 4 and not done[1] and not second.done()
            second.cancel()
            await asyncio.gather(second, return_exceptions=True)
            release_both = await wait_released(window, 2, idle=True)
            state = task_events(window.text())
            distinct_slots = len({slot for slot, task in starts}) >= 2
            matching = all({"start", "cancel", "release"} <= state[key] for key in starts)
            passed = (
                active
                and distinct_slots
                and matching
                and release_first
                and release_both
                and survivor
            )
            return {
                "case_id": "concurrent_server_cancel",
                "status": "PASS" if passed else "FAIL",
                "two_active_streams": active,
                "distinct_slots": distinct_slots,
                "surviving_request_continued": survivor,
                "matching_cancel_release_both": matching,
                "task_slots": [list(pair) for pair in starts],
                "runner_events": window.evidence(),
                "normal_done": done,
                "content_chunks": chunks,
                "usage": None,
            }
    finally:
        for operation in (first, second):
            if operation is not None:
                operation.cancel()
                await asyncio.gather(operation, return_exceptions=True)


async def payload_faults(
    upstream: str, settings: Settings, model: EmbeddingModel, *, include_chat: bool = True
) -> list[dict[str, object]]:
    proxy = FaultProxy(upstream)
    proxy.start()
    cases: list[dict[str, object]] = []
    try:
        async with httpx.AsyncClient(
            base_url=proxy.base_url, trust_env=False, follow_redirects=False
        ) as client:
            embedding = OllamaEmbeddingProvider(client, model)
            request = EmbeddingRequest(
                model=model, inputs=("Synthetic vector one", "Synthetic vector two")
            )
            await embedding.embed(request)
            for mode in FAULTS:
                if mode == "chat_json" and not include_chat:
                    continue
                proxy.mode = mode
                before = len(proxy.ledger)
                try:
                    if mode == "chat_json":
                        await OllamaProvider(client).generate(
                            ModelRequest(
                                model=settings.llm_model,
                                messages=(
                                    ModelMessage(role="user", content="Reply with exactly OK."),
                                ),
                                max_output_tokens=64,
                                timeout_seconds=90.0,
                            )
                        )
                    else:
                        await embedding.embed(request)
                except VerificationFailedError as error:
                    valid = len(proxy.ledger) == before + 1
                    cases.append(
                        {
                            "case_id": "http_fault_" + mode,
                            "status": "PASS" if valid else "FAIL",
                            "evidence_mode": "LIVE_HTTP_FAULT_INJECTION",
                            "error": error.code.value,
                            "usage": error.usage.model_dump(mode="json") if error.usage else None,
                            "proxy_record": proxy.ledger[-1] if valid else None,
                        }
                    )
                else:
                    cases.append(
                        {
                            "case_id": "http_fault_" + mode,
                            "status": "FAIL",
                            "reason": "INVALID_PAYLOAD_ACCEPTED",
                        }
                    )
            proxy.mode = "pass"
            await embedding.embed(request)
        return cases
    finally:
        await asyncio.to_thread(proxy.close)


async def technical(daemon: OwnedDaemon, cases: list[dict[str, object]]) -> None:
    settings = Settings(ollama_base_url=HttpUrl(daemon.base_url))
    async with httpx.AsyncClient(
        base_url=daemon.base_url, trust_env=False, follow_redirects=False
    ) as client:
        daemon.start()
        await wait_up(client, daemon)
        runtime = await configured_runtime(client, settings)
        await runtime.warmup()
        cases.extend(await payload_faults(daemon.base_url, settings, runtime.embedding_model))
        try:
            cases.append(await embedding_cancel(client, daemon, runtime.embedding_model))
        except (AegisError, TimeoutError) as error:
            cases.append(
                {
                    "case_id": "embedding_server_cancel",
                    "status": "INCONCLUSIVE",
                    "reason": "INFLIGHT_EVIDENCE_NOT_OBTAINED",
                    "error_type": type(error).__name__,
                }
            )
        cases.append(await concurrent_cancel(client, daemon, settings.llm_model))
        before = daemon.process_tree()
        start = monotonic()
        code = await asyncio.to_thread(daemon.graceful_stop)
        log = daemon.output.with_name(
            f"{daemon.output.stem}.daemon-{len(daemon.pids) - 1}.log"
        ).read_text(errors="replace")
        acknowledged = 'AEGIS_CONSOLE_SIGNAL {"sent": true' in log
        exited = await owned_processes_exited(before)
        unavailable = await endpoint_unavailable(client)
        readiness_down = not await runtime.is_ready()
        cases.append(
            {
                "case_id": "graceful_shutdown",
                "status": "PASS"
                if code == 0 and acknowledged and exited and unavailable and readiness_down
                else "FAIL",
                "method": "PRIVATE_CONSOLE_CTRL_BREAK",
                "forced_stop_used": False,
                "exit_code": code,
                "signal_acknowledged": acknowledged,
                "owned_tree_before": before,
                "owned_tree_exited": exited,
                "endpoint_unavailable": unavailable,
                "readiness_down": readiness_down,
                "elapsed_seconds": round(monotonic() - start, 6),
                "scope": "IDLE_AFTER_REQUESTS_COMPLETE_OR_CANCELLED",
            }
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ollama-executable", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a fresh evidence path")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    daemon = OwnedDaemon(
        args.ollama_executable, args.output.with_suffix(".technical.json"), console=True, parallel=2
    )
    lifecycle = OwnedDaemon(args.ollama_executable, args.output.with_suffix(".lifecycle.json"))
    cases: list[dict[str, object]] = []
    prior: list[dict[str, object]] = []
    report: dict[str, object] = {}
    try:

        async def run() -> dict[str, object]:
            async with asyncio.timeout(1200):
                await technical(daemon, cases)
                daemon.close()
                return await run_acceptance(
                    lifecycle, Settings(ollama_base_url=HttpUrl(lifecycle.base_url)), prior
                )

        report = asyncio.run(run())
        rows = report["cases"]
        if not isinstance(rows, list):
            raise ValueError("Invalid lifecycle report")
        report["cases"] = rows + cases
    except (
        AegisError,
        httpx.HTTPError,
        ValueError,
        TimeoutError,
        RuntimeError,
        subprocess.SubprocessError,
    ) as error:
        report = {"cases": prior + cases, "terminal_error": type(error).__name__}
    finally:
        daemon.close()
        lifecycle.close()
        rows = report.get("cases", [])
        if not isinstance(rows, list):
            rows = []
        counts = {
            s: sum(row["status"] == s for row in rows)
            for s in ("PASS", "FAIL", "NOT_RUN", "BLOCKED", "INCONCLUSIVE")
        }
        report["counts"] = counts
        status: Literal["PASS", "FAIL", "INCOMPLETE"] = (
            "FAIL"
            if report.get("terminal_error") or counts["FAIL"] or counts["BLOCKED"]
            else "INCOMPLETE"
            if counts["NOT_RUN"] or counts["INCONCLUSIVE"]
            else "PASS"
        )
        report.update(
            executed_status=status,
            r1_status="PARTIAL",
            evidence_profile="R1_TECHNICAL_V1",
            source_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
            console_source_sha256=sha256(
                Path(__file__).with_name("ollama_console.py").read_bytes()
            ).hexdigest(),
            technical_daemon_pids=daemon.pids,
            technical_profile_parallel=2,
            owned_daemons_stopped=True,
        )
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("counts", "executed_status", "r1_status")}))
    if report["executed_status"] != "PASS":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
