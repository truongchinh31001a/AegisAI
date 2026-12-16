import pytest

from aegis.core.contracts import TaskState
from aegis.core.errors import InvalidInputError
from aegis.harness.runtime import RunState, RunTrace


def test_success_requires_running_then_verifying_transition() -> None:
    state = RunState()
    with pytest.raises(InvalidInputError):
        state.transition(TaskState.SUCCEEDED)
    state.transition(TaskState.RUNNING)
    with pytest.raises(InvalidInputError):
        state.transition(TaskState.SUCCEEDED)
    state.transition(TaskState.VERIFYING)
    state.transition(TaskState.SUCCEEDED)
    with pytest.raises(InvalidInputError):
        state.transition(TaskState.RUNNING)


@pytest.mark.parametrize(
    "target",
    [TaskState.WAITING_APPROVAL, TaskState.RETRY_PENDING, TaskState.VERIFYING, TaskState.SUCCEEDED],
)
def test_unimplemented_and_invalid_transitions_are_denied(target: TaskState) -> None:
    with pytest.raises(InvalidInputError):
        RunState().transition(target)


def test_trace_cannot_be_shared_across_two_invocations() -> None:
    trace = RunTrace()
    trace.begin()
    with pytest.raises(InvalidInputError):
        trace.begin()
