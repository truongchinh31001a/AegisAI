"""Deterministic retrieval evaluation over explicit synthetic oracles and injected systems."""

from aegis.evaluation.datasets import validate_dataset
from aegis.evaluation.repair import BoundedSummaryRepair
from aegis.evaluation.retrieval import RetrievalEvaluationRunner
from aegis.evaluation.verification import DeterministicSummaryVerifier

__all__ = [
    "BoundedSummaryRepair",
    "DeterministicSummaryVerifier",
    "RetrievalEvaluationRunner",
    "validate_dataset",
]
