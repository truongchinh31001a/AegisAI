"""Opt-in local vLLM/Ollama comparison on the unchanged synthetic Vietnamese catalog.

No promotion, model download, implicit fallback, grading-label prompt or cloud call.
Quality review is separate from objective transport/citation measurements.
"""

import argparse
import asyncio
import json
import math
import random
import sys
from dataclasses import asdict
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from statistics import median
from time import monotonic
from typing import Any, Literal

import httpx

from aegis.core.embeddings import EmbeddingModel
from aegis.core.json import parse_json
from apps.adapters.ollama_embeddings import OllamaEmbeddingProvider
from apps.business_qa_inputs import (
    DATASET,
    ROOT,
    SUPPORT_POLICY,
    PreparedQuestion,
    digest,
    load_business_dataset,
    prepare_questions,
)
from apps.business_qa_publication import POLICY_VERSION, abstention_publication, publish_answer
from apps.vllm_live import DIGEST, EMBEDDING, MODEL, OLLAMA_CHAT, Pilot

type Backend = Literal["vllm", "ollama"]
OUTPUT_TOKENS = 512
CONTEXT_TOKENS = 2048
PERFORMANCE_CASES = ("POL-01", "RAG-02", "RAG-04", "BNPL-02", "BNPL-09", "BNPL-12")


def percentile(values: list[float], fraction: float) -> float | None:
    """Nearest rank; small samples deliberately do not imply an accurate tail SLO."""
    if not values:
        return None
    return sorted(values)[max(0, math.ceil(len(values) * fraction) - 1)]


def wire_body(backend: Backend, messages: list[dict[str, str]]) -> dict[str, Any]:
    if backend == "vllm":
        return {
            "model": MODEL,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
            "max_tokens": OUTPUT_TOKENS,
            "temperature": 0,
            "seed": 42,
            "top_p": 1.0,
            "repetition_penalty": 1.0,
        }
    return {
        "model": OLLAMA_CHAT,
        "messages": messages,
        "stream": True,
        "keep_alive": -1,
        "options": {
            "num_ctx": CONTEXT_TOKENS,
            "num_predict": OUTPUT_TOKENS,
            "temperature": 0,
            "seed": 42,
            "top_p": 1.0,
            "top_k": 0,
            "repeat_penalty": 1.0,
        },
    }


def answer_checks(text: str, sources: list[dict[str, Any]]) -> dict[str, Any]:
    try:
        raw = parse_json(text)
        if not isinstance(raw, dict) or set(raw) != {"answer_vi", "sources"}:
            raise ValueError()
        if not isinstance(raw["answer_vi"], str) or not raw["answer_vi"].strip():
            raise ValueError()
        refs = raw["sources"]
        if not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs):
            raise ValueError()
        allowed = {s["ref"] for s in sources}
        invalid = sorted(set(refs) - allowed)
        return {
            "valid_answer_json": True,
            "invalid_source_refs": invalid,
            "duplicate_source_refs": len(refs) != len(set(refs)),
            "answer": raw,
            "semantic_quality": "REQUIRES_RUBRIC_REVIEW",
        }
    except (ValueError, TypeError):
        return {
            "valid_answer_json": False,
            "invalid_source_refs": None,
            "duplicate_source_refs": None,
            "answer": None,
            "semantic_quality": "REQUIRES_RUBRIC_REVIEW",
        }


async def generate(
    client: httpx.AsyncClient,
    backend: Backend,
    question: PreparedQuestion,
) -> dict[str, Any]:
    if question.denied:
        return {
            "case_id": question.case_id,
            "category": question.category,
            "no_model_dispatch": True,
            "application_error_code": "FORBIDDEN",
            "application_status": "FORBIDDEN",
            "publication": None,
        }
    if question.abstain:
        return {
            "case_id": question.case_id,
            "category": question.category,
            "no_model_dispatch": True,
            "application_status": "ABSTAIN",
            "publication": abstention_publication(),
        }
    started = monotonic()
    first: float | None = None
    last: float | None = None
    chunks: list[str] = []
    usage: dict[str, Any] = {}
    finish: str | None = None
    saw_done = False
    status = "FAIL"
    error_code: str | None = None
    try:
        async with asyncio.timeout(90):
            path = "/v1/chat/completions" if backend == "vllm" else "/api/chat"
            async with client.stream(
                "POST", path, json=wire_body(backend, question.messages())
            ) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line:
                        continue
                    if backend == "vllm":
                        if line == "data: [DONE]":
                            saw_done = True
                            continue
                        if not line.startswith("data: "):
                            continue
                        payload = json.loads(line[6:])
                        if payload.get("model") != MODEL:
                            raise ValueError("Unexpected model")
                        if payload.get("usage"):
                            usage = payload["usage"]
                        choices = payload.get("choices", [])
                        part = choices[0].get("delta", {}).get("content", "") if choices else ""
                        if choices and choices[0].get("finish_reason"):
                            finish = choices[0]["finish_reason"]
                    else:
                        payload = json.loads(line)
                        if payload.get("model") != OLLAMA_CHAT or payload.get("error"):
                            raise ValueError("Unexpected model or server error")
                        part = payload.get("message", {}).get("content", "")
                        if payload.get("done"):
                            saw_done = True
                            finish = payload.get("done_reason")
                            usage = {
                                "prompt_tokens": payload.get("prompt_eval_count"),
                                "completion_tokens": payload.get("eval_count"),
                                "prompt_cached_tokens": payload.get("prompt_eval_cached_count"),
                                "load_duration_ns": payload.get("load_duration"),
                                "eval_duration_ns": payload.get("eval_duration"),
                            }
                    if part:
                        if not isinstance(part, str):
                            raise ValueError("Invalid stream content")
                        elapsed = monotonic() - started
                        if first is None:
                            first = elapsed
                        last = elapsed
                        chunks.append(part)
        incoming, outgoing = usage.get("prompt_tokens"), usage.get("completion_tokens")
        if not all(type(n) is int and n >= 0 for n in (incoming, outgoing)):
            raise ValueError("Missing token measurements")
        if not saw_done or finish != "stop" or first is None:
            raise ValueError("Incomplete generation")
        status = "PASS"
    except (httpx.HTTPError, TimeoutError, ValueError, TypeError, KeyError) as error:
        # Avoid response bodies, authorization headers or provider exception text.
        error_code = (
            "TIMEOUT"
            if isinstance(error, TimeoutError | httpx.TimeoutException)
            else type(error).__name__
        )
    text = "".join(chunks)
    elapsed = monotonic() - started
    checks = answer_checks(text, question.sources)
    publication_started = monotonic()
    publication = publish_answer(
        question.category, question.trusted_sources, question.scope, checks, status
    )
    return {
        "case_id": question.case_id,
        "category": question.category,
        "transport_status": status,
        "error_code": error_code,
        "elapsed_seconds": elapsed,
        "ttft_seconds": first,
        "last_content_seconds": last,
        "finish_reason": finish,
        "usage": usage,
        "raw_output": text,
        "prompt_sha256": digest(question.messages()),
        "checks": checks,
        "publication": publication,
        "publication_elapsed_seconds": monotonic() - publication_started,
    }


def summarize(rows: list[dict[str, Any]], wall: float) -> dict[str, Any]:
    attempted = [r for r in rows if not r.get("no_model_dispatch")]
    successful = [r for r in attempted if r["transport_status"] == "PASS"]
    latencies = [float(r["elapsed_seconds"]) for r in successful]
    ttft = [float(r["ttft_seconds"]) for r in successful]
    tokens = sum(r["usage"]["completion_tokens"] for r in successful)
    return {
        "attempted": len(attempted),
        "transport_pass": len(successful),
        "transport_fail": len(attempted) - len(successful),
        "latency_p50_seconds": median(latencies) if latencies else None,
        "latency_p95_seconds": percentile(latencies, 0.95),
        "ttft_p50_seconds": median(ttft) if ttft else None,
        "ttft_p95_seconds": percentile(ttft, 0.95),
        "output_tokens_successful": tokens,
        "successful_output_tokens_per_wall_second": tokens / wall if wall > 0 else None,
        "wall_seconds": wall,
        "valid_answer_json": sum(r["checks"]["valid_answer_json"] for r in successful),
        "invalid_citation_cases": sum(bool(r["checks"]["invalid_source_refs"]) for r in successful),
        "semantic_pass_count": None,
        "usd_cost": None,
        "failures_remain_in_denominator": True,
        "application_abstentions": sum(r.get("application_status") == "ABSTAIN" for r in rows),
        "application_denials": sum(r.get("application_status") == "FORBIDDEN" for r in rows),
        "deterministic_tool_publications": sum(
            r.get("publication", {}).get("mode") == "DETERMINISTIC_TOOL_FACTS"
            for r in rows
            if r.get("publication")
        ),
        "blocked_publications": sum(
            r.get("publication", {}).get("status") == "BLOCKED"
            for r in rows
            if r.get("publication")
        ),
    }


class Comparison:
    def __init__(self, root: Path, distro: str, output: Path) -> None:
        self.pilot = Pilot(root, distro)
        self.output = output
        self.phase = "preflight"
        self.samples: list[dict[str, Any]] = []
        self.rows: list[dict[str, Any]] = []

    def save(self, name: str, value: object) -> None:
        content = json.dumps(value, ensure_ascii=False, indent=2)
        if self.pilot.secret in content:
            raise ValueError("Credential must never enter evidence")
        (self.output / name).write_text(content + "\n", encoding="utf-8")

    async def monitor(self, finished: asyncio.Event) -> None:
        while not finished.is_set() and len(self.samples) < 7200:
            await self.pilot.sample()
            if self.pilot.samples:
                self.samples.append({"phase": self.phase, **self.pilot.samples[-1]})
            try:
                await asyncio.wait_for(finished.wait(), timeout=0.5)
            except TimeoutError:
                pass

    async def unload_ollama_chat(self) -> None:
        # Empty chat + keep_alive=0 is an explicit unload of THIS model only.
        response = await self.pilot.ollama.post(
            "/api/chat",
            json={"model": OLLAMA_CHAT, "keep_alive": 0},
            timeout=30,
        )
        response.raise_for_status()
        async with asyncio.timeout(30):
            while any(
                m["name"] == OLLAMA_CHAT
                for m in (await self.pilot.ollama.get("/api/ps")).json()["models"]
            ):
                await asyncio.sleep(0.2)

    async def hold_embedding(self) -> None:
        response = await self.pilot.ollama.post(
            "/api/embed",
            json={
                "model": EMBEDDING,
                "input": ["review window"],
                "dimensions": 1024,
                "truncate": False,
                "keep_alive": -1,
            },
            timeout=60,
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get("model") != EMBEDDING or len(payload.get("embeddings", [[]])[0]) != 1024:
            raise ValueError("Embedding hold did not return the expected space")

    async def residency(self, backend: Backend) -> dict[str, Any]:
        payload: dict[str, Any] = (await self.pilot.ollama.get("/api/ps")).json()
        models = {m["name"]: m for m in payload["models"]}
        embedding = models.get(EMBEDDING)
        if (
            embedding is None
            or embedding["digest"] != DIGEST
            or embedding["size_vram"] != embedding["size"]
        ):
            raise ValueError("Embedding must remain fully GPU resident for both backends")
        if backend == "vllm" and OLLAMA_CHAT in models:
            raise ValueError("Spare Ollama chat must be unloaded during vLLM measurements")
        if backend == "ollama" and (
            OLLAMA_CHAT not in models
            or models[OLLAMA_CHAT]["size_vram"] != models[OLLAMA_CHAT]["size"]
        ):
            raise ValueError("Ollama chat must be fully GPU resident during measurements")
        return payload

    async def inventory(self) -> dict[str, Any]:
        version = (await self.pilot.ollama.get("/api/version")).json()
        tags = (await self.pilot.ollama.get("/api/tags")).json()["models"]
        installed = {m["name"]: m["digest"] for m in tags}
        if installed.get(EMBEDDING) != DIGEST:
            raise ValueError("Embedding digest changed")
        if (
            installed.get(OLLAMA_CHAT)
            != "0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0"
        ):
            raise ValueError("Ollama chat digest changed")
        return {
            "ollama_version": version,
            "digests": {n: installed[n] for n in (EMBEDDING, OLLAMA_CHAT)},
            "vllm_manifest": json.loads((self.pilot.root / "model-manifest.json").read_text()),
            "vllm_service": self.pilot.state,
        }

    def record(self, backend: Backend, phase: str, repeat: int, row: dict[str, Any]) -> None:
        entry = {"backend": backend, "phase": phase, "repeat": repeat, **row}
        self.rows.append(entry)
        with (self.output / "requests.jsonl").open("a", encoding="utf-8") as stream:
            content = json.dumps(entry, ensure_ascii=False)
            if self.pilot.secret in content:
                raise ValueError("Credential in output")
            stream.write(content + "\n")

    async def run_backend(
        self, backend: Backend, questions: list[PreparedQuestion]
    ) -> dict[str, Any]:
        self.phase = f"{backend}:cold"
        started = monotonic()
        if backend == "vllm":
            await self.unload_ollama_chat()
            await self.pilot.control("start")
            await self.pilot.ready()
        ready = monotonic() - started
        client = self.pilot.client if backend == "vllm" else self.pilot.ollama
        warmup = await generate(client, backend, questions[0])
        self.record(backend, "cold_first_generation", 0, warmup)
        if warmup["transport_status"] != "PASS":
            raise ValueError("Cold generation failed; not falling back")
        residency = await self.residency(backend)
        backend_result: dict[str, Any] = {
            "service_start_to_health_seconds": ready if backend == "vllm" else None,
            "cold_first_generation_seconds": warmup["elapsed_seconds"],
            "cold_including_health_seconds": ready + warmup["elapsed_seconds"],
            "ollama_loaded_models_during_backend": residency,
            "quality_rounds": [],
            "concurrent_rounds": [],
            "residency_checks": [{"boundary": "after_cold", "models": residency}],
        }
        for repeat in range(1, 4):
            self.phase = f"{backend}:quality:{repeat}"
            backend_result["residency_checks"].append(
                {"boundary": f"quality_{repeat}_before", "models": await self.residency(backend)}
            )
            order = list(questions)
            random.Random(42 + repeat).shuffle(order)
            rows = []
            began = monotonic()
            for question in order:
                row = await generate(client, backend, question)
                self.record(backend, "quality_sequential", repeat, row)
                rows.append(row)
            backend_result["quality_rounds"].append(summarize(rows, monotonic() - began))
            backend_result["residency_checks"].append(
                {"boundary": f"quality_{repeat}_after", "models": await self.residency(backend)}
            )
            print(
                json.dumps(
                    {
                        "backend": backend,
                        "quality_repeat_finished": repeat,
                        **backend_result["quality_rounds"][-1],
                    }
                ),
                flush=True,
            )
        selected = [q for name in PERFORMANCE_CASES for q in questions if q.case_id == name]
        for repeat in range(1, 4):
            self.phase = f"{backend}:concurrency2:{repeat}"
            backend_result["residency_checks"].append(
                {
                    "boundary": f"concurrency2_{repeat}_before",
                    "models": await self.residency(backend),
                }
            )
            rows = []
            began = monotonic()
            for index in range(0, len(selected), 2):
                batch = await asyncio.gather(
                    *(generate(client, backend, q) for q in selected[index : index + 2])
                )
                for row in batch:
                    self.record(backend, "concurrency2", repeat, row)
                rows.extend(batch)
            backend_result["concurrent_rounds"].append(summarize(rows, monotonic() - began))
            backend_result["residency_checks"].append(
                {
                    "boundary": f"concurrency2_{repeat}_after",
                    "models": await self.residency(backend),
                }
            )
        return backend_result

    async def run(self) -> dict[str, Any]:
        dataset = load_business_dataset()
        self.output.mkdir(parents=True, exist_ok=False)
        report: dict[str, Any] = {
            "schema_version": "business-qa-local-comparison-v1",
            "synthetic": True,
            "split": "dev",
            "dataset": str(DATASET.relative_to(ROOT)),
            "dataset_sha256": digest(dataset),
            "created_at": datetime.now(UTC).isoformat(),
            "source_sha256": {
                p.name: sha256(p.read_bytes()).hexdigest()
                for p in (
                    Path(__file__),
                    Path(__file__).with_name("business_qa_inputs.py"),
                )
            },
            "guard_source_sha256": {
                name: sha256((ROOT / name).read_bytes()).hexdigest()
                for name in (
                    "aegis/core/context.py",
                    "aegis/rag/support.py",
                    "aegis/mcp/bnpl_presentation.py",
                    "apps/business_qa_publication.py",
                    "infra/business-qa-support.v1.json",
                )
            },
            "config": {
                "quality_repeats": 3,
                "quality_cases_per_repeat": 38,
                "performance_case_ids": PERFORMANCE_CASES,
                "concurrency": [1, 2],
                "seed": 42,
                "temperature": 0,
                "max_output_tokens": OUTPUT_TOKENS,
                "max_context_tokens": CONTEXT_TOKENS,
                "request_timeout_seconds": 90,
                "run_timeout_seconds": 1800,
                "max_generation_requests": 261,
                "cache_policy": (
                    "native caches enabled, warm repeats; not a cache-free engine comparison"
                ),
                "backend_order": ["vllm", "ollama"],
                "absolute_latency_slo": None,
                "cost_usd": None,
                "quality_gate": "manual rubric, no approved held-out quality threshold",
                "publication_policy": POLICY_VERSION,
                "support_policy_sha256": sha256(SUPPORT_POLICY.read_bytes()).hexdigest(),
                "raw_and_published_answers_separate": True,
                "embedding_keep_alive": -1,
                "residency_required": (
                    "embedding fully GPU resident, checked at every round boundary"
                ),
            },
            "r1_status": "PARTIAL",
            "promotion": "NOT_PERFORMED",
            "held_out": "NOT_AVAILABLE",
            "human_independent_review": "NOT_RUN",
        }
        self.save("manifest.json", report)
        finished = asyncio.Event()
        monitor = asyncio.create_task(self.monitor(finished))
        try:
            async with (
                httpx.AsyncClient(
                    base_url="http://127.0.0.1:18080",
                    headers=self.pilot.headers,
                    trust_env=False,
                    follow_redirects=False,
                    timeout=90,
                ) as self.pilot.client,
                httpx.AsyncClient(
                    base_url="http://127.0.0.1:11434",
                    trust_env=False,
                    follow_redirects=False,
                    timeout=90,
                ) as self.pilot.ollama,
            ):
                try:
                    async with asyncio.timeout(1800):
                        await self.pilot.ready()
                        report["inventory_before"] = await self.inventory()
                        # Stop the owned chat service during embedding preparation;
                        # no second chat model is loaded while it owns GPU memory.
                        await self.pilot.control("stop")
                        self.phase = "shared_real_embedding_preparation"
                        model = EmbeddingModel(
                            provider="ollama", name=EMBEDDING, revision=DIGEST, dimensions=1024
                        )
                        questions = await prepare_questions(
                            dataset, OllamaEmbeddingProvider(self.pilot.ollama, model), model
                        )
                        # Native embed defaults can expire before the last round.
                        # Pin AFTER all preparation calls, which reset keep-alive.
                        await self.hold_embedding()
                        report["expected_quality_generation_count"] = (
                            sum(not q.denied and not q.abstain for q in questions) * 3 * 2
                        )
                        self.save("inputs.json", [asdict(q) for q in questions])
                        report["shared_inputs_sha256"] = digest([q.messages() for q in questions])
                        await self.unload_ollama_chat()
                        await self.pilot.control("start")
                        await self.pilot.ready()
                        counts = {}
                        for question in questions:
                            response = await self.pilot.client.post(
                                "/tokenize",
                                json={
                                    "model": MODEL,
                                    "messages": question.messages(),
                                    "add_generation_prompt": True,
                                },
                            )
                            response.raise_for_status()
                            counts[question.case_id] = response.json()["count"]
                        report["input_token_counts_vllm"] = counts
                        self.save("manifest.json", report)
                        if any(count + OUTPUT_TOKENS > CONTEXT_TOKENS for count in counts.values()):
                            raise ValueError("Input would exceed the frozen 2048-token profile")
                        await self.pilot.control("stop")
                        report["backends"] = {}
                        for backend in ("vllm", "ollama"):
                            report["backends"][backend] = await self.run_backend(backend, questions)
                            self.save("report.json", report)
                            if backend == "vllm":
                                await self.pilot.control("stop")
                        report["inventory_after"] = await self.inventory()
                        report["execution_status"] = "COMPLETED"
                finally:
                    self.phase = "restore_pilot"
                    await self.unload_ollama_chat()
                    await self.hold_embedding()
                    state = await self.pilot.control("status")
                    if not state.get("alive"):
                        await self.pilot.control("start")
                    await self.pilot.ready()
                    report["pilot_restored"] = True
        except Exception as error:
            report["execution_status"] = "FAILED"
            report["error_type"] = type(error).__name__
            # Safe local diagnosis without secrets or raw HTTP exceptions.
            if type(error) is ValueError:
                report["local_precondition_error"] = str(error).replace(
                    self.pilot.secret, "[REDACTED]"
                )
        finally:
            finished.set()
            await monitor
            self.save("gpu-samples.json", self.samples)
            report["gpu_by_phase"] = {
                phase: {
                    "samples": len(rows),
                    "maximum_used_mib": max(r["used_mib"] for r in rows),
                    "minimum_free_mib": min(r["free_mib"] for r in rows),
                }
                for phase in sorted({s["phase"] for s in self.samples})
                if (rows := [s for s in self.samples if s["phase"] == phase])
            }
            quality = [
                r
                for r in self.rows
                if r["phase"] == "quality_sequential" and not r.get("no_model_dispatch")
            ]
            report["paired_prompt_hashes_match"] = (
                bool(quality) and len(quality) == report.get("expected_quality_generation_count")
            ) and all(
                len({r["prompt_sha256"] for r in quality if r["case_id"] == case_id}) == 1
                for case_id in {r["case_id"] for r in quality}
            )
            self.save("report.json", report)
        return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--distro", default="Ubuntu-24.04")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = asyncio.run(Comparison(args.state_dir, args.distro, args.output).run())
    print(json.dumps({"execution_status": result["execution_status"], "output": str(args.output)}))
    sys.exit(0 if result["execution_status"] == "COMPLETED" else 1)


if __name__ == "__main__":
    main()
