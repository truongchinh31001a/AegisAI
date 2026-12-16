"""Content-free in-memory trace and the smoke loop's limited state transitions."""

from uuid import uuid4

from aegis.core.contracts import TaskState
from aegis.core.errors import InvalidInputError
from aegis.core.harness import TraceEvent

_TRANSITIONS = {
    TaskState.QUEUED: {
        TaskState.RUNNING,
        TaskState.FAILED,
        TaskState.BUDGET_EXCEEDED,
        TaskState.CANCELLED,
    },
    TaskState.RUNNING: {
        TaskState.VERIFYING,
        TaskState.PARTIAL,
        TaskState.FAILED,
        TaskState.BUDGET_EXCEEDED,
        TaskState.CANCELLED,
    },
    TaskState.VERIFYING: {
        TaskState.SUCCEEDED,
        TaskState.FAILED,
        TaskState.BUDGET_EXCEEDED,
        TaskState.CANCELLED,
    },
}


class RunState:
    def __init__(self) -> None:
        self.state = TaskState.QUEUED

    def transition(self, target: TaskState) -> None:
        if target not in _TRANSITIONS.get(self.state, set()):
            raise InvalidInputError()
        self.state = target


class RunTrace:
    """Caller may retain this recorder to inspect terminal metadata after cancellation.

    Never share a recorder between invocations. No prompts, arguments, tool data,
    candidate results, provider text or arbitrary exception messages are recorded.
    """

    def __init__(self) -> None:
        self.trace_id = str(uuid4())
        self._started = False
        self._events: list[TraceEvent] = []

    def begin(self) -> None:
        if self._started:
            raise InvalidInputError()
        self._started = True

    def append(self, event: TraceEvent) -> None:
        self._events.append(event.model_copy(deep=True))

    @property
    def events(self) -> tuple[TraceEvent, ...]:
        return tuple(event.model_copy(deep=True) for event in self._events)
