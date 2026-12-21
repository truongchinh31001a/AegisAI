"""Opt-in Windows destructive R1 probes on an exclusively owned local daemon.

The existing server is never stopped. Server termination means a forced process
tree stop during streamed inference, not cooperative cancellation support.
"""

import argparse
import asyncio
import json
import os
import socket
import subprocess
import sys
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from time import monotonic
from typing import BinaryIO

import httpx
from pydantic import HttpUrl

from aegis.core.config import Settings
from aegis.core.embeddings import EmbeddingRequest
from aegis.core.errors import AegisError, ProviderUnavailableError, VerificationFailedError
from aegis.core.llm import ModelMessage, ModelRequest
from apps.adapters.ollama import OllamaProvider
from apps.adapters.ollama_embeddings import OllamaEmbeddingProvider
from apps.ollama_live import LiveConfig, run_live
from apps.ollama_runtime import configured_runtime


def summarize(report: dict[str, object], probes: list[dict[str, object]]) -> dict[str, object]:
    """Replace only matching placeholders; never manufacture success from missing evidence."""
    cases = report["cases"]
    if not isinstance(cases, list):
        raise ValueError("Invalid core report")
    replacements = {row["case_id"]: row for row in probes}
    combined: list[dict[str, object]] = []
    for row in cases:
        if not isinstance(row, dict):
            raise ValueError("Invalid case")
        replacement = replacements.get(row["case_id"])
        combined.append(row if replacement is None else replacement)
    counts = {
        s: sum(row["status"] == s for row in combined)
        for s in ("PASS", "FAIL", "BLOCKED", "NOT_RUN")
    }
    status = (
        "FAIL"
        if report["terminal_error"] or counts["FAIL"] or counts["BLOCKED"]
        else "INCOMPLETE"
        if counts["NOT_RUN"]
        else "PASS"
    )
    return {
        **report,
        "cases": combined,
        "counts": counts,
        "executed_status": status,
        "r1_status": "PARTIAL" if status == "PASS" else "NOT_ACCEPTED",
    }


def invalid_whitespace_stop(payload: object, model: str) -> bool:
    """Prove the rejected value, rather than treating every adapter error as success."""
    if not isinstance(payload, dict) or payload.get("model") != model:
        return False
    if payload.get("done") is not True or payload.get("done_reason") != "stop":
        return False
    message = payload.get("message")
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return False
    try:
        decoded = json.loads(message["content"])
    except (ValueError, TypeError, KeyError):
        return False
    if not isinstance(decoded, dict) or not isinstance(decoded.get("action"), dict):
        return False
    action = decoded["action"]
    reason = action.get("reason")
    return (
        action.get("type") == "STOP"
        and isinstance(reason, str)
        and bool(reason)
        and not reason.strip()
    )


class OwnedDaemon:
    def __init__(
        self, executable: Path, output: Path, *, console: bool = False, parallel: int = 1
    ) -> None:
        if (
            sys.platform != "win32"
            or executable.name.lower() != "ollama.exe"
            or not executable.is_file()
        ):
            raise ValueError("Requires an explicit installed Windows ollama.exe")
        self.executable: Path = executable.resolve()
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            self.port: int = reserved.getsockname()[1]
        self.base_url: str = f"http://127.0.0.1:{self.port}"
        self.output: Path = output
        self.process: subprocess.Popen[bytes] | None = None
        self.logs: list[BinaryIO] = []
        self.pids: list[int] = []
        if parallel not in {1, 2}:
            raise ValueError("Acceptance parallelism must be one or two")
        self.console: bool = console
        self.parallel: int = parallel

    def start(self) -> None:
        if sys.platform != "win32":
            raise ValueError("Owned daemon startup requires Windows")
        if self.process is not None and self.process.poll() is None:
            raise ValueError("Owned daemon is already running")
        if self.process is not None and self.process.stdin is not None:
            self.process.stdin.close()
        env = dict(os.environ)
        env.update(
            OLLAMA_HOST=f"127.0.0.1:{self.port}",
            OLLAMA_CONTEXT_LENGTH="4096",
            OLLAMA_NUM_PARALLEL=str(self.parallel),
            OLLAMA_MAX_LOADED_MODELS="2",
            OLLAMA_DEBUG="0",
        )
        log = self.output.with_name(f"{self.output.stem}.daemon-{len(self.pids)}.log").open("xb")
        self.logs.append(log)
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 0
        command = (
            [
                sys.executable,
                str(Path(__file__).with_name("ollama_console.py")),
                str(self.executable),
            ]
            if self.console
            else [str(self.executable), "serve"]
        )
        self.process = subprocess.Popen(
            command,
            cwd=self.executable.parent,
            env=env,
            stdout=log,
            stderr=log,
            stdin=subprocess.PIPE if self.console else subprocess.DEVNULL,
            startupinfo=startup,
            creationflags=(
                subprocess.CREATE_NEW_CONSOLE if self.console else subprocess.CREATE_NO_WINDOW
            ),
        )
        self.pids.append(self.process.pid)

    def graceful_stop(self) -> int:
        if not self.console or self.process is None or self.process.stdin is None:
            raise ValueError("Graceful stop requires our private console bridge")
        self.process.stdin.write(b"shutdown\n")
        self.process.stdin.flush()
        return self.process.wait(timeout=35)

    def process_tree(self) -> list[int]:
        if sys.platform != "win32":
            raise ValueError("Owned process tree query requires Windows")
        if self.process is None or self.process.poll() is not None:
            raise ValueError("Owned daemon is not running")
        # Root PID comes only from our Popen handle, never a user-supplied PID.
        script = (
            "$rows = @(Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId); "
            f"$owned = @({self.process.pid}); "
            "do { $next = @($rows | Where-Object { $_.ParentProcessId -in $owned "
            "-and $_.ProcessId -notin $owned } | ForEach-Object { $_.ProcessId }); "
            "$owned += $next } while ($next.Count -gt 0); "
            "ConvertTo-Json -InputObject @($owned) -Compress"
        )
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        ids = json.loads(result.stdout)
        if not isinstance(ids, list) or self.process.pid not in ids:
            raise ValueError("Cannot establish owned process tree")
        return [int(pid) for pid in ids]

    def stop(self) -> None:
        if self.process is not None and self.process.poll() is None:
            if sys.platform != "win32":
                raise ValueError("Owned process tree cleanup requires Windows")
            subprocess.run(
                ["taskkill", "/PID", str(self.process.pid), "/T", "/F"],
                capture_output=True,
                timeout=15,
                check=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            self.process.wait(timeout=10)

    def close(self) -> None:
        self.stop()
        if self.process is not None and self.process.stdin is not None:
            self.process.stdin.close()
        for log in self.logs:
            log.close()


async def wait_up(client: httpx.AsyncClient, daemon: OwnedDaemon) -> None:
    async with asyncio.timeout(30):
        while True:
            if daemon.process is None or daemon.process.poll() is not None:
                raise RuntimeError("Owned daemon exited before startup")
            try:
                response = await client.get("/api/version", timeout=1)
                response.raise_for_status()
                return
            except httpx.HTTPError:
                await asyncio.sleep(0.1)


async def malformed_case(client: httpx.AsyncClient, settings: Settings) -> dict[str, object]:
    """Use actual constrained output: wire grammar allows whitespace; local schema does not."""
    observed: list[dict[str, object]] = []
    captured: list[object] = []

    async def capture(response: httpx.Response) -> None:
        if response.request.url.path == "/api/chat":
            await response.aread()
            try:
                captured.append(response.json())
            except ValueError:
                captured.append(None)

    for reason in (" ", "\t", "\u00a0"):
        request = ModelRequest(
            model=settings.llm_model,
            output_mode="action",
            max_output_tokens=64,
            timeout_seconds=90.0,
            messages=(
                ModelMessage(
                    role="user",
                    content=(
                        "Synthetic validator negative test. Return exactly this JSON, preserving "
                        "reason "
                        "whitespace, without repairing it: "
                        + json.dumps({"action": {"type": "STOP", "reason": reason}})
                    ),
                ),
            ),
        )
        captured.clear()
        client.event_hooks["response"].append(capture)
        try:
            result = await OllamaProvider(client).generate(request)
            observed.append(
                {"result": "MODEL_REPAIRED", "usage": result.usage.model_dump(mode="json")}
            )
        except VerificationFailedError as error:
            observed.append(
                {
                    "result": error.code.value,
                    "usage": error.usage.model_dump(mode="json") if error.usage else None,
                }
            )
            if len(captured) == 1 and invalid_whitespace_stop(captured[0], settings.llm_model):
                return {
                    "case_id": "malformed_live_model_response",
                    "status": "PASS",
                    "scope": "REAL_WHITESPACE_STOP_REASON_REJECTED_BY_NATIVE_ADAPTER",
                    "attempts": observed,
                    "raw_ollama_response": captured[0],
                    "fault_injection": False,
                    "executed_actions": 0,
                }
        finally:
            client.event_hooks["response"].remove(capture)
    return {
        "case_id": "malformed_live_model_response",
        "status": "NOT_RUN",
        "reason": "MODEL_DID_NOT_EMIT_INVALID_ACTION",
        "attempts": observed,
    }


async def run_acceptance(
    daemon: OwnedDaemon, settings: Settings, probes: list[dict[str, object]]
) -> dict[str, object]:
    if sys.platform != "win32":
        raise ValueError("Ollama lifecycle acceptance requires Windows")
    ledger: list[str] = []

    async def count(request: httpx.Request) -> None:
        path = request.url.path
        inference = path in {"/api/chat", "/api/embed"}
        if sum(p in {"/api/chat", "/api/embed"} for p in ledger) >= 18 and inference:
            raise RuntimeError("Lifecycle model request budget exhausted")
        if len(ledger) >= 82:
            raise RuntimeError("Lifecycle HTTP request budget exhausted")
        ledger.append(path)

    async with httpx.AsyncClient(
        base_url=daemon.base_url,
        trust_env=False,
        follow_redirects=False,
        event_hooks={"request": [count]},
    ) as client:
        daemon.start()
        await wait_up(client, daemon)
        runtime = await configured_runtime(client, settings)
        await runtime.warmup()
        old_pid = daemon.pids[-1]
        await asyncio.to_thread(daemon.stop)
        outages: list[str] = []
        try:
            await OllamaProvider(client).generate(
                ModelRequest(
                    model=settings.llm_model,
                    messages=(ModelMessage(role="user", content="Synthetic outage check"),),
                    max_output_tokens=16,
                    timeout_seconds=5.0,
                )
            )
        except ProviderUnavailableError:
            outages.append("generation")
        try:
            await OllamaEmbeddingProvider(client, runtime.embedding_model).embed(
                EmbeddingRequest(
                    model=runtime.embedding_model,
                    inputs=("Synthetic outage check",),
                    timeout_seconds=5.0,
                )
            )
        except ProviderUnavailableError:
            outages.append("embedding")
        ready_while_down = await runtime.is_ready()
        daemon.start()
        await wait_up(client, daemon)
        restored = await configured_runtime(client, settings)
        await restored.warmup()
        probes.append(
            {
                "case_id": "real_daemon_stop_restart",
                "status": "PASS"
                if len(outages) == 2 and not ready_while_down and old_pid != daemon.pids[-1]
                else "FAIL",
                "stop_method": "OWNED_PROCESS_TREE_FORCED_STOP",
                "old_pid": old_pid,
                "new_pid": daemon.pids[-1],
                "typed_unavailable": outages,
                "ready_while_down": ready_while_down,
                "recovery_warmup": restored.report.model_dump(mode="json"),
            }
        )
        probes.append(await malformed_case(client, settings))
        tree = await asyncio.to_thread(daemon.process_tree)
        tokens_seen = 0
        saw_done = False
        transport_interrupted = False
        stopped = False
        async with asyncio.timeout(35):
            try:
                async with client.stream(
                    "POST",
                    "/api/chat",
                    json={
                        "model": settings.llm_model,
                        "stream": True,
                        "messages": [
                            {
                                "role": "user",
                                "content": (
                                    "Count from 1 to 1000000, one number per line. "
                                    "Keep counting without explanations."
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
                        chunk = json.loads(line)
                        saw_done |= chunk.get("done") is True
                        if chunk.get("message", {}).get("content"):
                            tokens_seen += 1
                        if tokens_seen == 4 and not saw_done and not stopped:
                            await asyncio.to_thread(daemon.stop)
                            stopped = True
            except (httpx.RemoteProtocolError, httpx.ReadError):
                transport_interrupted = True
        # Query existence, do not infer GPU termination from low utilization.
        script = (
            "@(Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -in "
            f"@({','.join(str(pid) for pid in tree)}) "
            "}).Count | ConvertTo-Json -Compress"
        )
        alive = await asyncio.to_thread(
            subprocess.run,
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        all_exited = alive.returncode == 0 and alive.stdout.strip() == "0"
        probes.append(
            {
                "case_id": "server_inference_termination",
                "status": "PASS"
                if stopped and tokens_seen >= 4 and not saw_done and all_exited
                else "FAIL",
                "scope": "FORCED_OWNED_DAEMON_AND_RUNNER_TERMINATION",
                "owned_tree_pids": tree,
                "all_owned_processes_exited": all_exited,
                "content_chunks_before_stop": tokens_seen,
                "normal_done_received": saw_done,
                "transport_interrupted": transport_interrupted,
                "cooperative_client_cancellation": "NOT_ACCEPTED",
                "usage": None,
            }
        )
        daemon.start()
        await wait_up(client, daemon)
        core = await run_live(
            LiveConfig(
                base_url=HttpUrl(daemon.base_url),
                generation_model=settings.llm_model,
                embedding_model=settings.ollama_embedding_model,
                embedding_dimensions=settings.ollama_embedding_dimensions,
                expected_generation_digest=restored.generation_digest,
                expected_embedding_digest=restored.embedding_model.revision,
            )
        )
        result = summarize(core, probes)
        result["lifecycle"] = {
            "isolation": "EXCLUSIVELY_OWNED_LOOPBACK_DAEMON",
            "daemon_pids": daemon.pids,
            "request_paths": ledger,
            "max_additional_model_requests": 18,
            "shared_daemon_modified": False,
            "source_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        }
        return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ollama-executable", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a fresh output path")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    daemon = OwnedDaemon(args.ollama_executable, args.output)
    settings = Settings(ollama_base_url=HttpUrl(daemon.base_url))
    started = monotonic()
    result: dict[str, object] = {}
    probes: list[dict[str, object]] = []
    try:

        async def bounded() -> dict[str, object]:
            async with asyncio.timeout(900):
                return await run_acceptance(daemon, settings, probes)

        result = asyncio.run(bounded())
    except (
        AegisError,
        TimeoutError,
        RuntimeError,
        ValueError,
        httpx.HTTPError,
        subprocess.SubprocessError,
    ) as error:
        result = {
            "executed_status": "FAIL",
            "error_type": type(error).__name__,
            "cases": probes,
            "reason": "PROBE_INTERRUPTED_NO_ACCEPTANCE_CLAIM",
        }
    finally:
        daemon.close()
        result.update(
            created_at_utc=datetime.now(UTC).isoformat(),
            acceptance_elapsed_seconds=round(monotonic() - started, 6),
            owned_daemon_stopped=True,
        )
        args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                key: result.get(key)
                for key in ("executed_status", "counts", "r1_status", "error_type")
            }
        )
    )
    if result.get("executed_status") != "PASS":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
