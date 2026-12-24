"""Public synthetic verifier conformance; no live inference or quality benchmark."""

import argparse
import asyncio
import platform
import subprocess
from decimal import Decimal
from hashlib import sha256
from importlib.resources import files
from pathlib import Path
from typing import cast

from aegis.core.contracts import Usage, validate_contract
from aegis.core.errors import AegisError, InvalidInputError, VerificationFailedError
from aegis.core.evaluation import EvalProvenance, EvalSplit
from aegis.core.json import canonical_json, parse_json
from aegis.core.summary_evaluation import (
    SummaryEvalConfig,
    SummaryEvalDataset,
    SummaryEvalInput,
    SummaryEvalObservation,
    SummaryEvalReport,
)
from aegis.core.verification import verification_digest
from aegis.evaluation.summary_datasets import validate_summary_dataset
from aegis.evaluation.summary_runner import SummaryEvaluationRunner
from aegis.evaluation.verification import DeterministicSummaryVerifier
from apps.adapters.verification import InMemorySummaryReferenceSource

SYSTEM_VERSION = "independent-summary-conformance-v1"
DATASET_SHA256 = "fd6418de9cfb07de7013008fdeddcb84eb33d5a106e6d50221ec52a7ff70984a"
CONFIG_SHA256 = "fa233f93f1ed69b56e32b147080837a28b09c26224176dbd01c5a20852ea4ff7"


def _input(path: Path | None, kind: str, pin: str) -> object:
    try:
        resource = files("aegis.evaluation").joinpath(f"data/{kind}/summary_smoke_v1.json")
        if path is not None:
            payload = path.read_bytes()
        elif resource.is_file():
            payload = resource.read_bytes()
        else:
            payload = (
                Path(__file__).resolve().parents[1] / "evals" / kind / "summary_smoke_v1.json"
            ).read_bytes()
        if len(payload) > 1_048_576 or path is None and sha256(payload).hexdigest() != pin:
            raise VerificationFailedError()
        return parse_json(payload.decode("utf-8"))
    except AegisError:
        raise
    except (OSError, ValueError, UnicodeError, RecursionError):
        raise InvalidInputError() from None


def load_inputs(
    dataset_path: Path | None = None,
    config_path: Path | None = None,
) -> tuple[SummaryEvalDataset, SummaryEvalConfig]:
    dataset = validate_summary_dataset(_input(dataset_path, "datasets", DATASET_SHA256))
    config = validate_contract(SummaryEvalConfig, _input(config_path, "configs", CONFIG_SHA256))
    if (
        config.dataset_hash != verification_digest(dataset)
        or config.system_version != SYSTEM_VERSION
    ):
        raise VerificationFailedError()
    return dataset, config


class FixtureSummarySystem:
    def __init__(self, dataset: SummaryEvalDataset) -> None:
        # Only the trusted authority registry enters construction. Expected case
        # outcomes, IDs, families and splits are never retained by this system.
        self._authorities = {verification_digest(a.reference.scope): a for a in dataset.references}

    async def evaluate(self, request: SummaryEvalInput) -> SummaryEvalObservation:
        request = validate_contract(SummaryEvalInput, request)
        authority = self._authorities.get(verification_digest(request.scope))
        if authority is None:
            raise VerificationFailedError()
        source = InMemorySummaryReferenceSource(authority.reference, authority.principal)
        verifier = DeterministicSummaryVerifier(source)
        # This composition makes no provider/tool call, including failure cases.
        zero = Usage(
            llm_calls=0,
            tool_calls=0,
            input_tokens=0,
            output_tokens=0,
            total_tokens=0,
            cost_usd=Decimal(0),
        )
        try:
            report = await verifier.verify(request.scope, request.candidate, request.principal)
            return SummaryEvalObservation(report=report, usage=zero)
        except AegisError as error:
            return SummaryEvalObservation(error_code=error.code, usage=zero)


def provenance() -> EvalProvenance:
    paths = (
        "aegis/core/contracts.py",
        "aegis/core/json.py",
        "aegis/core/errors.py",
        "aegis/core/evaluation.py",
        "aegis/core/bnpl.py",
        "aegis/core/verification.py",
        "aegis/core/summary_evaluation.py",
        "aegis/evaluation/verification.py",
        "aegis/evaluation/summary_datasets.py",
        "aegis/evaluation/summary_runner.py",
        "apps/adapters/verification.py",
        "apps/summary_eval.py",
    )
    source_hashes: dict[str, str] = {}
    root = Path(__file__).resolve().parents[1]
    # importlib resources also works for zip-imported wheels.
    for name in paths:
        package, relative = name.split("/", 1)
        data = files(package).joinpath(relative).read_bytes().replace(b"\r\n", b"\n")
        source_hashes[name] = sha256(data).hexdigest()
    revision: str | None = None
    dirty: bool | None = None
    if (root / ".git").exists():
        try:
            revision = subprocess.run(
                ["git", "-C", str(root), "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                check=True,
                timeout=5,
            ).stdout.strip()
            dirty = bool(
                subprocess.run(
                    ["git", "-C", str(root), "status", "--porcelain"],
                    capture_output=True,
                    text=True,
                    check=True,
                    timeout=5,
                ).stdout.strip()
            )
        except (OSError, subprocess.SubprocessError):
            revision, dirty = None, None
    return EvalProvenance(
        python_version=platform.python_version(),
        code_revision=revision,
        code_dirty=dirty,
        source_hash=sha256(canonical_json(source_hashes).encode()).hexdigest(),
    )


async def run_evaluation(
    dataset: SummaryEvalDataset,
    config: SummaryEvalConfig,
    *,
    split: EvalSplit = "dev",
) -> SummaryEvalReport:
    dataset = validate_summary_dataset(dataset)
    if config.system_version != SYSTEM_VERSION:
        raise VerificationFailedError()
    return await SummaryEvaluationRunner().run(
        dataset,
        config,
        FixtureSummarySystem(dataset),
        provenance(),
        split=split,
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Synthetic summary verifier conformance, not model quality."
    )
    parser.add_argument("--dataset", type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--split", choices=("dev", "held_out"), default="dev")
    args = parser.parse_args()
    try:
        dataset, config = load_inputs(args.dataset, args.config)
        report = asyncio.run(run_evaluation(dataset, config, split=cast(EvalSplit, args.split)))
        print(report.model_dump_json())
        return 0 if report.passed else 1
    except AegisError as error:
        print(canonical_json({"error": error.to_dict()}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
