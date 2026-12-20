"""GAT-06 synthetic-only boundaries and budget/attempt provenance contracts."""

from decimal import Decimal

import pytest
from pydantic import ValidationError

from aegis.core.dispatch import (
    DispatchBudget,
    DispatchCharge,
    DispatchConfig,
    DispatchReservation,
    SyntheticProviderBinding,
    dispatch_input_digest,
)
from aegis.core.llm import ModelMessage
from apps.fake_dispatch_smoke import demo_budget, demo_intent
from apps.routing_smoke import demo_catalog, demo_grant


@pytest.mark.parametrize(
    "update",
    [
        {"max_calls": True},
        {"max_calls": 65},
        {"max_tokens": -1},
        {"max_cost_usd": "NaN"},
        {"max_duration_seconds": 0.0},
        {"max_duration_seconds": float("inf")},
    ],
)
def test_budget_has_finite_hard_limits(update: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        DispatchBudget.model_validate(demo_budget().model_dump() | update)


@pytest.mark.parametrize(
    "update",
    [
        {"max_attempts": 0},
        {"max_attempts": 5},
        {"max_attempts": True},
        {"attempt_timeout_seconds": -1.0},
        {"max_input_chars": 0},
    ],
)
def test_attempts_and_payload_timeout_configuration_are_bounded(update: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        DispatchConfig.model_validate(DispatchConfig().model_dump() | update)


def binding() -> SyntheticProviderBinding:
    return SyntheticProviderBinding(
        target=demo_catalog().candidates[0].target,
        token_bound=1100,
        cost_bound_usd=Decimal("0.003"),
    )


@pytest.mark.parametrize(
    "update",
    [
        {"mode": "live"},
        {"attempts": "retry"},
        {"token_bound": True},
        {"token_bound": 0},
        {"cost_bound_usd": "Infinity"},
    ],
)
def test_provider_binding_cannot_enable_real_or_hidden_retry_dispatch(
    update: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        SyntheticProviderBinding.model_validate(binding().model_dump() | update)


def test_real_provider_target_and_implicit_dispatch_permission_are_refused() -> None:
    original = binding()
    with pytest.raises(ValidationError):
        SyntheticProviderBinding.model_validate(
            original.model_dump()
            | {"target": original.target.model_dump() | {"provider": "ollama"}}
        )
    assert demo_grant().allow_fake_dispatch is False


def test_actual_input_digest_binds_roles_contents_and_output_contract() -> None:
    request = demo_intent()
    original = dispatch_input_digest(request.messages, "text", 100)
    changes = [
        dispatch_input_digest(
            (ModelMessage(role="developer", content=request.messages[0].content),), "text", 100
        ),
        dispatch_input_digest((ModelMessage(role="user", content="changed"),), "text", 100),
        dispatch_input_digest(request.messages, "action", 100),
        dispatch_input_digest(request.messages, "text", 101),
    ]
    assert request.routing.input_digest == original and original not in changes


@pytest.mark.parametrize(
    "update",
    [
        {"bound": DispatchCharge(calls=2, tokens=1100, cost_usd=Decimal("0.003"))},
        {"state": "RELEASED"},
        {"state": "SETTLED"},
        {"charged": DispatchCharge()},
    ],
)
def test_pending_reservation_cannot_claim_refund_or_completion(update: dict[str, object]) -> None:
    payload = {
        "ledger_id": "a" * 32,
        "reservation_id": "b" * 32,
        "scope_hash": "c" * 64,
        "target_id": "model",
        "input_digest": "d" * 64,
        "bound": binding().charge(),
        "charged": binding().charge(),
        "state": "RESERVED",
    }
    with pytest.raises(ValidationError):
        DispatchReservation.model_validate(payload | update)
