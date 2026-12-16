"""Deterministic retrieval evaluation over explicit synthetic oracles and injected systems."""

from aegis.evaluation.datasets import validate_dataset
from aegis.evaluation.retrieval import RetrievalEvaluationRunner

__all__ = ["RetrievalEvaluationRunner", "validate_dataset"]
