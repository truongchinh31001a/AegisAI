"""Bounded, policy-checked fake-only dispatch/fallback with task reservations."""

import asyncio
from collections.abc import Mapping
from decimal import Context, localcontext

from aegis.core.contracts import Principal, validate_contract
from aegis.core.dispatch import (
    DispatchConfig,
    DispatchRequest,
    DispatchScope,
    FakeDispatchPolicy,
    FakeDispatchResult,
    RoutedAttempt,
    SyntheticGenerationPort,
    SyntheticProviderBinding,
    dispatch_input_digest,
    dispatch_usage,
    generation_attempts,
)
from aegis.core.errors import (
    AegisError,
    BudgetExceededError,
    ErrorCode,
    InternalError,
    InvalidInputError,
    OperationTimeoutError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.json import canonical_json
from aegis.core.llm import ModelRequest, ModelResponse
from aegis.core.routing import (
    RoutingCatalog,
    RoutingDecision,
    RoutingRequest,
    routing_principal_hash,
)
from aegis.gateway.dispatch_budget import LocalDispatchBudgetLedger
from aegis.gateway.router import PolicyFirstModelRouter


class BoundedFakeDispatcher:
    def __init__(
        self,
        catalog: RoutingCatalog,
        *,
        policy: FakeDispatchPolicy,
        providers: Mapping[str, SyntheticGenerationPort],
        config: DispatchConfig | None = None,
    ) -> None:
        self._catalog = validate_contract(RoutingCatalog, catalog)
        self._policy = policy
        self._config = validate_contract(
            DispatchConfig, DispatchConfig() if config is None else config
        )
        self._providers: dict[str, tuple[SyntheticGenerationPort, SyntheticProviderBinding]] = {}
        targets = {c.target.target_id: c.target for c in self._catalog.candidates}
        if len(providers) > 64:
            raise InvalidInputError()
        for name, provider in providers.items():
            try:
                binding = validate_contract(SyntheticProviderBinding, provider.binding)
            except Exception:
                raise InvalidInputError() from None
            if binding.target.target_id != name or targets.get(name) != binding.target:
                raise InvalidInputError()
            self._providers[name] = provider, binding

    @staticmethod
    def _cancelled() -> None:
        task = asyncio.current_task()
        if task is not None and task.cancelling():
            raise asyncio.CancelledError()

    def _pin(self, provider: SyntheticGenerationPort, expected: SyntheticProviderBinding) -> None:
        try:
            if validate_contract(SyntheticProviderBinding, provider.binding) != expected:
                raise ValueError()
        except Exception:
            raise VerificationFailedError() from None
        self._cancelled()

    def _remaining(self, ledger: LocalDispatchBudgetLedger) -> float:
        try:
            return ledger.remaining_seconds()
        finally:
            self._cancelled()

    def _access(
        self,
        router: PolicyFirstModelRouter,
        decision: RoutingDecision,
        catalog: RoutingCatalog,
        principal: Principal,
    ) -> None:
        router.check(decision, decision.request, principal)
        try:
            self._policy.check_dispatch(
                decision.authorization, decision.request, catalog, principal
            )
        except AegisError:
            raise
        except Exception:
            raise ProviderUnavailableError() from None
        self._cancelled()

    @staticmethod
    def _observed(raw: object) -> object:
        return (
            raw.usage
            if isinstance(raw, ModelResponse)
            else raw.get("usage")
            if isinstance(raw, dict)
            else None
        )

    def _response(
        self,
        raw: object,
        binding: SyntheticProviderBinding,
        req: RoutingRequest,
        ledger: LocalDispatchBudgetLedger,
    ) -> ModelResponse:
        try:
            response = ModelResponse.model_validate(raw)
            if (
                response.provider != "fake"
                or response.model != binding.target.model
                or response.attempts
                or (req.output_mode == "text") != bool(response.messages)
                or (req.output_mode == "action") != (response.structured_action is not None)
                or (
                    response.usage.input_tokens is not None
                    and response.usage.input_tokens > req.input_token_bound
                )
                or (
                    response.usage.output_tokens is not None
                    and response.usage.output_tokens > req.max_output_tokens
                )
                or len(
                    canonical_json(
                        {
                            "messages": [m.model_dump(mode="json") for m in response.messages],
                            "action": response.structured_action.model_dump(mode="json")
                            if response.structured_action
                            else None,
                        }
                    )
                )
                > self._config.max_output_chars
            ):
                raise ValueError()
            return response
        except Exception:
            ledger.block(ErrorCode.VERIFICATION_FAILED)
            raise VerificationFailedError() from None

    async def _invoke(
        self,
        intent: DispatchRequest,
        principal: Principal,
        ledger: LocalDispatchBudgetLedger,
        router: PolicyFirstModelRouter,
        catalog: RoutingCatalog,
        decision: RoutingDecision,
        revision: int,
        number: int,
        attempts: list[RoutedAttempt],
    ) -> tuple[ModelResponse | None, AegisError | None]:
        assert decision.selected is not None
        target = decision.selected.target
        provider, binding = self._providers[target.target_id]
        req = decision.request
        self._pin(provider, binding)
        self._remaining(ledger)
        self._access(router, decision, catalog, principal)
        self._cancelled()
        receipt = ledger.reserve(
            target.target_id, req.input_digest, binding.charge(), expected_revision=revision
        )
        dispatched = False
        try:
            self._pin(provider, binding)
            self._access(router, decision, catalog, principal)
            started_remaining = self._remaining(ledger)
            duration = min(started_remaining, self._config.attempt_timeout_seconds)
            model_request = ModelRequest(
                model=target.model,
                messages=intent.messages,
                output_mode=req.output_mode,
                max_output_tokens=req.max_output_tokens,
                timeout_seconds=duration,
            )
            self._cancelled()
            receipt = ledger.dispatched(receipt)
            dispatched = True
            raw: object = None
            failure: AegisError | None = None
            cancelled = False
            timer = asyncio.timeout(duration)
            try:
                async with timer:
                    raw = await provider.generate(model_request)
            except asyncio.CancelledError:
                cancelled = True
            except TimeoutError:
                failure = OperationTimeoutError(retryable=True)
            except AegisError as error:
                failure = error
            except Exception:
                failure = InternalError()
            settlement_error: AegisError | None = None
            try:
                settled = ledger.settle(
                    receipt, failure.usage if failure is not None else self._observed(raw)
                )
            except AegisError as error:
                settlement_error = error
                settled = ledger.read(receipt.reservation_id)
            reported_error = settlement_error if settlement_error is not None else failure
            attempts.append(
                RoutedAttempt(
                    number=number,
                    target=target,
                    reservation=settled,
                    error_code=reported_error.code if reported_error is not None else None,
                )
            )
            if cancelled:
                raise asyncio.CancelledError()
            if settlement_error is not None:
                raise settlement_error
            self._pin(provider, binding)
            self._access(router, decision, catalog, principal)
            remaining_after = self._remaining(ledger)
            self._cancelled()
            if failure is not None:
                if failure.attempts:
                    ledger.block(ErrorCode.VERIFICATION_FAILED)
                    raise VerificationFailedError()
                return None, failure
            response = self._response(raw, binding, req, ledger)
            self._access(router, decision, catalog, principal)
            remaining_after = self._remaining(ledger)
            if timer.expired() or started_remaining - remaining_after >= duration:
                failure = OperationTimeoutError(retryable=True)
                attempts[-1] = attempts[-1].model_copy(update={"error_code": failure.code})
                return None, failure
            return response, None
        finally:
            current = ledger.read(receipt.reservation_id)
            if not dispatched and current.state == "RESERVED":
                ledger.release(current)
            elif current.state == "DISPATCHED":
                # Exceptions between acceptance and ordinary settlement retain the full bound.
                try:
                    ledger.settle(current, None)
                finally:
                    settled = ledger.read(current.reservation_id)
                    attempts.append(
                        RoutedAttempt(number=number, target=target, reservation=settled)
                    )

    async def generate(
        self, intent: DispatchRequest, principal: Principal, ledger: LocalDispatchBudgetLedger
    ) -> FakeDispatchResult:
        intent = validate_contract(DispatchRequest, intent).model_copy(deep=True)
        principal = validate_contract(Principal, principal)
        req = intent.routing
        ledger.assert_scope(
            DispatchScope(
                task_id=intent.task_id,
                tenant_id=principal.tenant_id,
                principal_hash=routing_principal_hash(principal),
                policy_version=principal.policy_version,
                task_type=req.task_type,
                data_class=req.data_class,
            )
        )
        if sum(len(m.content) for m in intent.messages) > self._config.max_input_chars:
            raise BudgetExceededError()
        try:
            actual_digest = dispatch_input_digest(
                intent.messages, req.output_mode, req.max_output_tokens
            )
        except (ValueError, TypeError, UnicodeError, RecursionError):
            raise InvalidInputError() from None
        if actual_digest != req.input_digest:
            raise VerificationFailedError()
        attempts: list[RoutedAttempt] = []
        used: set[str] = set()
        last_error: AegisError | None = None
        try:
            for number in range(1, self._config.max_attempts + 1):
                self._remaining(ledger)
                snap = ledger.snapshot
                if snap.blocked is not None:
                    if snap.blocked == ErrorCode.BUDGET_EXCEEDED:
                        raise BudgetExceededError()
                    raise VerificationFailedError()
                with localcontext(Context(prec=50)):
                    spent_tokens = sum(a.reservation.charged.tokens for a in attempts)
                    spent_cost = sum(a.reservation.charged.cost_usd for a in attempts)
                    current_req = RoutingRequest.model_validate(
                        req.model_dump()
                        | {
                            "remaining_llm_calls": max(
                                0,
                                min(
                                    req.remaining_llm_calls - len(attempts),
                                    snap.budget.max_calls - snap.charged.calls,
                                ),
                            ),
                            "remaining_tokens": max(
                                0,
                                min(
                                    req.remaining_tokens - spent_tokens,
                                    snap.budget.max_tokens - snap.charged.tokens,
                                ),
                            ),
                            "remaining_cost_usd": max(
                                0,
                                min(
                                    req.remaining_cost_usd - spent_cost,
                                    snap.budget.max_cost_usd - snap.charged.cost_usd,
                                ),
                            ),
                        }
                    )
                possible = [
                    c
                    for c in self._catalog.candidates
                    if c.target.target_id not in used and c.target.target_id in self._providers
                ]
                bounded = [
                    c
                    for c in possible
                    if (
                        self._providers[c.target.target_id][1].token_bound
                        >= req.input_token_bound + req.max_output_tokens
                        and self._providers[c.target.target_id][1].token_bound
                        <= current_req.remaining_tokens
                        and self._providers[c.target.target_id][1].cost_bound_usd
                        <= current_req.remaining_cost_usd
                    )
                ]
                current_catalog = RoutingCatalog(candidates=tuple(bounded))
                router = PolicyFirstModelRouter(current_catalog, policy=self._policy)
                decision = await router.select(current_req, principal)
                self._remaining(ledger)
                if decision.status != "SELECTED":
                    if decision.reason == "BUDGET_UNAVAILABLE" or (possible and not bounded):
                        raise BudgetExceededError()
                    raise last_error or ProviderUnavailableError()
                response, error = await self._invoke(
                    intent,
                    principal,
                    ledger,
                    router,
                    current_catalog,
                    decision,
                    snap.revision,
                    number,
                    attempts,
                )
                assert decision.selected is not None
                used.add(decision.selected.target.target_id)
                if error is None:
                    assert response is not None
                    result_attempts = tuple(attempts)
                    response = response.model_copy(
                        update={
                            "usage": dispatch_usage(result_attempts),
                            "attempts": generation_attempts(result_attempts),
                        }
                    )
                    self._cancelled()
                    accounting = ledger.snapshot
                    if accounting.blocked == ErrorCode.BUDGET_EXCEEDED:
                        raise BudgetExceededError()
                    if accounting.blocked is not None:
                        raise VerificationFailedError()
                    self._cancelled()
                    return FakeDispatchResult(
                        response=response, attempts=result_attempts, accounting=accounting
                    )
                last_error = error
                if not error.retryable or error.code not in {
                    ErrorCode.TIMEOUT,
                    ErrorCode.PROVIDER_UNAVAILABLE,
                }:
                    raise error
            raise last_error or ProviderUnavailableError()
        except AegisError as error:
            self._cancelled()
            if attempts and attempts[-1].error_code is None:
                attempts[-1] = attempts[-1].model_copy(update={"error_code": error.code})
            raise type(error)(
                usage=dispatch_usage(tuple(attempts)), attempts=generation_attempts(tuple(attempts))
            ) from None
        except Exception:
            self._cancelled()
            raise InternalError(
                usage=dispatch_usage(tuple(attempts)), attempts=generation_attempts(tuple(attempts))
            ) from None
