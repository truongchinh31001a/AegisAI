"""Independent fake backend identities are distinct from ownership writer fences."""

from uuid import uuid4

import pytest
from test_sandbox_effect_contracts import admission

from aegis.core.sandbox_backend import (
    BackendFence,
    BackendObservation,
    BackendRecord,
    IndependentBackendConfig,
    effect_binding,
    validate_backend_transition,
)
from aegis.core.sandbox_effects import EffectAdmission


def record() -> BackendRecord:
    return BackendRecord(
        backend_id=uuid4().hex, issued_epoch=1, binding=admission(), state="REGISTERED", revision=1
    )


def fence(r: BackendRecord) -> BackendFence:
    return BackendFence(
        backend_id=r.backend_id,
        journal_store_id=r.binding.session.store_id,
        epoch=1,
        journal_fence=r.binding.session.fence,
        phase="ACTIVE",
    )


@pytest.mark.parametrize(
    "update",
    [
        {"execution": "enabled"},
        {"mode": "real"},
        {"epoch": 0},
        {"journal_fence": 0},
        {"phase": "RUNNING"},
        {"backend_id": ""},
    ],
)
def test_fence_cannot_enable_execution_or_omit_active_journal_pin(
    update: dict[str, object],
) -> None:
    r = record()
    with pytest.raises(ValueError):
        BackendFence.model_validate(fence(r).model_dump() | update)


@pytest.mark.parametrize(
    "update",
    [
        {"execution": "enabled"},
        {"state": "APPLIED"},
        {"issued_epoch": 0},
        {"state": "IN_FLIGHT", "revision": 1},
        {"revision": 4},
    ],
)
def test_record_shape_keeps_finite_attempts_and_disabled_execution(
    update: dict[str, object],
) -> None:
    with pytest.raises(ValueError):
        BackendRecord.model_validate(record().model_dump() | update)


@pytest.mark.parametrize(
    "fault",
    ["unknown-with-record", "conclusive-without-record", "backend-id", "epoch", "effect", "lease"],
)
def test_lookup_is_not_absence_and_cannot_relabel_registered_authority(fault: str) -> None:
    r = record()
    f = fence(r)
    body: dict[str, object] = {
        "fence": f,
        "lease_id": r.binding.ownership.lease_id,
        "effect": r.binding.effect,
        "state": r.state,
        "record": r,
    }
    if fault == "unknown-with-record":
        body["state"] = "UNKNOWN"
    elif fault == "conclusive-without-record":
        body.update(state="ABORTED", record=None)
    elif fault == "backend-id":
        body["fence"] = f.model_copy(update={"backend_id": uuid4().hex})
    elif fault == "epoch":
        body["record"] = r.model_copy(update={"issued_epoch": 2})
    elif fault == "effect":
        body["effect"] = "START"
    else:
        body["lease_id"] = uuid4().hex
    with pytest.raises(ValueError):
        BackendObservation.model_validate(body)


def test_normalized_binding_is_only_identity_and_terminal_backend_cannot_reopen() -> None:
    r = record()
    dispatched = EffectAdmission.model_validate(
        r.binding.model_dump() | {"state": "DISPATCHING", "revision": 2}
    )
    assert effect_binding(dispatched) == r.binding
    begun = BackendRecord.model_validate(r.model_dump() | {"state": "IN_FLIGHT", "revision": 2})
    aborted = BackendRecord.model_validate(r.model_dump() | {"state": "ABORTED", "revision": 3})
    validate_backend_transition(r, begun)
    validate_backend_transition(begun, aborted)
    with pytest.raises(ValueError):
        validate_backend_transition(aborted, begun)


@pytest.mark.parametrize(
    "config",
    [
        {"max_commands": 0},
        {"max_commands": 257},
        {"max_epochs": 0},
        {"max_epochs": 129},
        {"max_epochs": True},
    ],
)
def test_backend_capacity_and_epoch_history_are_bounded(config: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        IndependentBackendConfig.model_validate(config)
