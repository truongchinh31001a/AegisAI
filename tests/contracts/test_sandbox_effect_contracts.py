"""Synthetic admissions/outcomes cannot enable execution or replace ownership provenance."""

from uuid import uuid4

import pytest

from aegis.core.sandbox_bridge import JournalSession, OwnershipRecord
from aegis.core.sandbox_effects import (
    EffectAdmission,
    FakeEffectConsumerConfig,
    FakeEffectReceipt,
    validate_effect_transition,
)


def admission() -> EffectAdmission:
    session = JournalSession(store_id=uuid4().hex, fence=1)
    owner = OwnershipRecord(
        store_id=session.store_id,
        lease_id=uuid4().hex,
        runtime_instance_id=uuid4().hex,
        token_digest="a" * 64,
        service_id="worker",
        tenant_id="A",
        user_id="u",
        task_id="t",
        execution_id="e",
        snapshot_id="s",
        plan_checksum="b" * 64,
        profile_checksum="c" * 64,
        request_checksum="d" * 64,
        state="CREATE_PENDING",
        revision=1,
        writer_fence=1,
    )
    return EffectAdmission(
        effect_id=uuid4().hex, effect="CREATE", consumer_id="test", session=session, ownership=owner
    )


def receipt(a: EffectAdmission) -> FakeEffectReceipt:
    return FakeEffectReceipt(
        effect_id=a.effect_id,
        effect=a.effect,
        store_id=a.session.store_id,
        lease_id=a.ownership.lease_id,
        runtime_instance_id=a.ownership.runtime_instance_id,
        plan_checksum=a.ownership.plan_checksum,
        writer_fence=a.session.fence,
        ownership_revision=a.ownership.revision,
        resource_id=uuid4().hex,
    )


@pytest.mark.parametrize(
    "update",
    [
        {"execution": "enabled"},
        {"mode": "real"},
        {"command": "python"},
        {"consumer_id": ""},
        {"consumer_id": "two words"},
        {"effect": "DELETE"},
        {"revision": True},
        {"state": "UNKNOWN"},
        {"state": "DISPATCHING", "revision": 3},
        {"state": "ADMITTED", "revision": 2},
        {"state": "APPLIED", "revision": 3},
        {"session": {"store_id": "f" * 32, "fence": 1}},
    ],
)
def test_admission_contract_cannot_enable_actions_or_invent_state(
    update: dict[str, object],
) -> None:
    a = admission()
    with pytest.raises(ValueError):
        EffectAdmission.model_validate(a.model_dump() | update)


@pytest.mark.parametrize(
    "field,value",
    [
        ("effect_id", "f" * 32),
        ("store_id", "f" * 32),
        ("lease_id", "f" * 32),
        ("runtime_instance_id", "f" * 32),
        ("plan_checksum", "f" * 64),
        ("writer_fence", 2),
        ("ownership_revision", 2),
        ("effect", "START"),
    ],
)
def test_outcome_binding_cannot_replace_issued_effect(field: str, value: object) -> None:
    a = admission()
    result = receipt(a).model_dump() | {field: value}
    with pytest.raises(ValueError):
        EffectAdmission.model_validate(
            a.model_dump() | {"state": "APPLIED", "revision": 3, "outcome": result}
        )


def test_unknown_can_settle_once_and_terminal_outcomes_cannot_reopen() -> None:
    a = admission()
    begun = EffectAdmission.model_validate(a.model_dump() | {"state": "DISPATCHING", "revision": 2})
    unknown = EffectAdmission.model_validate(a.model_dump() | {"state": "UNKNOWN", "revision": 3})
    applied = EffectAdmission.model_validate(
        a.model_dump() | {"state": "APPLIED", "revision": 4, "outcome": receipt(a)}
    )
    for before, after in ((a, begun), (begun, unknown), (unknown, applied)):
        validate_effect_transition(before, after)
    for before, after in ((unknown, begun), (applied, unknown), (a, applied)):
        with pytest.raises(ValueError):
            validate_effect_transition(before, after)


@pytest.mark.parametrize("timeout", [0.0, -1.0, 5.1, float("nan"), float("inf"), True])
def test_consumer_deadline_configuration_is_finite_and_bounded(timeout: object) -> None:
    with pytest.raises(ValueError):
        FakeEffectConsumerConfig.model_validate(
            {"consumer_id": "test", "operation_timeout_seconds": timeout}
        )


def test_start_receipt_must_keep_the_previously_bound_resource() -> None:
    a = admission()
    owner = a.ownership.model_copy(update={"state": "START_PENDING", "resource_id": uuid4().hex})
    start = EffectAdmission.model_validate(a.model_dump() | {"effect": "START", "ownership": owner})
    wrong = receipt(start)
    with pytest.raises(ValueError):
        EffectAdmission.model_validate(
            start.model_dump() | {"state": "APPLIED", "revision": 3, "outcome": wrong}
        )
    correct = wrong.model_copy(update={"resource_id": owner.resource_id})
    assert (
        EffectAdmission.model_validate(
            start.model_dump() | {"state": "APPLIED", "revision": 3, "outcome": correct}
        ).outcome
        == correct
    )
