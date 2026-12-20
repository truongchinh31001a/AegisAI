"""Policy-first deterministic selection only; no provider, fallback or budget ledger."""

import asyncio
from decimal import Decimal

from aegis.core.contracts import Principal, validate_contract
from aegis.core.errors import (
    AegisError,
    ForbiddenError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.routing import (
    NoRouteReason,
    RoutingAuthorization,
    RoutingCandidate,
    RoutingCatalog,
    RoutingDecision,
    RoutingPolicy,
    RoutingRequest,
    estimated_route_cost,
    routing_hash,
    routing_principal_hash,
)


class PolicyFirstModelRouter:
    def __init__(self, catalog: RoutingCatalog, *, policy: RoutingPolicy) -> None:
        self._catalog = validate_contract(RoutingCatalog, catalog)
        self._policy = policy

    @staticmethod
    def _cancelled() -> None:
        try:
            task = asyncio.current_task()
        except RuntimeError:
            return  # check() can also run at a synchronous composition boundary.
        if task is not None and task.cancelling():
            raise asyncio.CancelledError()

    def _bind(
        self, auth: RoutingAuthorization, request: RoutingRequest, principal: Principal
    ) -> None:
        if (
            auth.tenant_id != principal.tenant_id
            or auth.principal_hash != routing_principal_hash(principal)
            or auth.request_hash != routing_hash(request)
            or auth.catalog_hash != routing_hash(self._catalog)
            or auth.policy_version != principal.policy_version
            or not set(auth.allowed_target_ids).issubset(
                c.target.target_id for c in self._catalog.candidates
            )
        ):
            raise VerificationFailedError()

    def _fresh(
        self, auth: RoutingAuthorization, request: RoutingRequest, principal: Principal
    ) -> None:
        self._bind(auth, request, principal)
        try:
            self._policy.check(auth, request, self._catalog, principal)
        except AegisError:
            raise
        except Exception:
            raise ProviderUnavailableError() from None
        finally:
            self._cancelled()

    def _estimate(self, candidate: RoutingCandidate, request: RoutingRequest) -> Decimal | None:
        return estimated_route_cost(candidate, request)

    def _choose(
        self, request: RoutingRequest, auth: RoutingAuthorization
    ) -> tuple[RoutingCandidate | None, Decimal | None, NoRouteReason | None]:
        allowed = [
            c
            for c in self._catalog.candidates
            if c.target.target_id in auth.allowed_target_ids
            and not (request.data_class == "restricted" and c.target.residency == "cloud")
        ]
        if not allowed:
            return None, None, "NO_ALLOWED_TARGET"
        if (
            request.remaining_llm_calls < 1
            or request.input_token_bound + request.max_output_tokens > request.remaining_tokens
        ):
            return None, None, "BUDGET_UNAVAILABLE"
        capable = [
            c
            for c in allowed
            if request.output_mode in c.target.output_modes
            and request.max_output_tokens <= c.target.max_output_tokens
            and request.input_token_bound + request.max_output_tokens
            <= c.target.context_window_tokens
        ]
        if not capable:
            return None, None, "CAPABILITY_UNAVAILABLE"
        estimated = [
            (c, self._estimate(c, request))
            for c in capable
            if c.quality_score is not None and c.estimated_latency_ms is not None
        ]
        known = [(c, cost) for c, cost in estimated if cost is not None]
        if not known:
            return None, None, "ESTIMATE_UNAVAILABLE"
        quality = [
            (c, cost)
            for c, cost in known
            if c.quality_score is not None and c.quality_score >= request.min_quality_score
        ]
        if not quality:
            return None, None, "QUALITY_THRESHOLD"
        timely = [
            (c, cost)
            for c, cost in quality
            if c.estimated_latency_ms is not None
            and c.estimated_latency_ms <= request.max_estimated_latency_ms
        ]
        if not timely:
            return None, None, "LATENCY_THRESHOLD"
        affordable = [(c, cost) for c, cost in timely if cost <= request.remaining_cost_usd]
        if not affordable:
            return None, None, "BUDGET_UNAVAILABLE"

        def rank(pair: tuple[RoutingCandidate, Decimal]) -> tuple[Decimal, int, Decimal, str]:
            c, cost = pair
            assert c.estimated_latency_ms is not None and c.quality_score is not None
            return cost, c.estimated_latency_ms, c.quality_score.copy_negate(), c.target.target_id

        selected, cost = min(affordable, key=rank)
        return selected, cost, None

    async def select(self, request: RoutingRequest, principal: Principal) -> RoutingDecision:
        request = validate_contract(RoutingRequest, request)
        principal = validate_contract(Principal, principal)
        self._cancelled()
        try:
            auth = validate_contract(
                RoutingAuthorization, self._policy.authorize(request, self._catalog, principal)
            )
        except AegisError:
            raise
        except Exception:
            raise ProviderUnavailableError() from None
        finally:
            self._cancelled()
        self._fresh(auth, request, principal)
        candidate, cost, reason = self._choose(request, auth)
        result = RoutingDecision(
            status="SELECTED" if candidate is not None else "NO_ROUTE",
            reason=reason or "LOWEST_ESTIMATED_COST",
            request=request,
            authorization=auth,
            selected=candidate,
            estimated_cost_usd=cost,
        )
        self._fresh(auth, request, principal)
        return result

    def check(
        self, decision: RoutingDecision, request: RoutingRequest, principal: Principal
    ) -> None:
        decision = validate_contract(RoutingDecision, decision)
        request = validate_contract(RoutingRequest, request)
        principal = validate_contract(Principal, principal)
        self._cancelled()
        if decision.status != "SELECTED":
            raise ForbiddenError()
        if decision.request != request or decision.selected not in self._catalog.candidates:
            raise VerificationFailedError()
        self._fresh(decision.authorization, request, principal)
        chosen, cost, reason = self._choose(request, decision.authorization)
        if reason is not None or chosen != decision.selected or cost != decision.estimated_cost_usd:
            raise VerificationFailedError()
        self._fresh(decision.authorization, request, principal)
