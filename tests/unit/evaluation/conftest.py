import pytest

from aegis.core.evaluation import RetrievalDataset, RetrievalEvalConfig
from apps.retrieval_eval import load_inputs


@pytest.fixture
def dataset() -> RetrievalDataset:
    return load_inputs()[0]


@pytest.fixture
def eval_config() -> RetrievalEvalConfig:
    return load_inputs()[1]
