"""Per-run synchronous reservation ledger for trusted bounded smoke operations."""

from decimal import Decimal
from typing import Literal

from aegis.core.contracts import Budget, Usage, validate_contract
from aegis.core.errors import BudgetExceededError, InvalidInputError, VerificationFailedError
from aegis.core.harness import BudgetCharge


class BudgetLedger:
    def __init__(self, budget: Budget) -> None:
        self._budget = validate_contract(Budget, budget)
        self._charged = BudgetCharge()
        self._usage = Usage(
            llm_calls=0,
            tool_calls=0,
            input_tokens=0,
            output_tokens=0,
            total_tokens=0,
            cost_usd=Decimal(0),
        )
        self._pending: dict[int, tuple[Literal["llm", "tool"], BudgetCharge]] = {}
        self._next = 0

    @property
    def charged(self) -> BudgetCharge:
        return self._charged

    @property
    def usage(self) -> Usage:
        return self._usage

    def reserve(self, resource: Literal["llm", "tool"], bound: BudgetCharge) -> int:
        bound = validate_contract(BudgetCharge, bound)
        if resource not in {"llm", "tool"}:
            raise InvalidInputError()
        if resource == "llm" and (bound.llm_calls != 1 or bound.tool_calls != 0):
            raise InvalidInputError()
        if resource == "tool" and (
            bound.tool_calls != 1 or bound.llm_calls != 0 or bound.tokens != 0
        ):
            raise InvalidInputError()
        proposed = BudgetCharge.model_validate(
            {
                key: getattr(self._charged, key) + getattr(bound, key)
                for key in BudgetCharge.model_fields
            }
        )
        if (
            proposed.llm_calls > self._budget.max_llm_calls
            or proposed.tool_calls > self._budget.max_tool_calls
            or proposed.tokens > self._budget.max_tokens
            or proposed.cost_usd > self._budget.max_cost_usd
        ):
            raise BudgetExceededError()
        # No await between check and mutation: one ledger belongs to one sequential
        # run. This is not a distributed/shared-task reservation implementation.
        self._charged = proposed
        self._next += 1
        self._pending[self._next] = (resource, bound)
        return self._next

    def settle(self, reservation: int, measured: Usage | None) -> None:
        if reservation not in self._pending:
            raise InvalidInputError()
        resource, bound = self._pending.pop(reservation)
        invalid = False
        try:
            measured = validate_contract(Usage, measured) if measured is not None else Usage()
        except InvalidInputError:
            measured = Usage()
            invalid = True
        if resource == "llm":
            invalid |= measured.llm_calls not in {None, 1} or measured.tool_calls not in {None, 0}
        else:
            invalid |= (
                measured.llm_calls not in {None, 0}
                or measured.tool_calls not in {None, 1}
                or any(
                    value not in {None, 0}
                    for value in (
                        measured.input_tokens,
                        measured.output_tokens,
                        measured.total_tokens,
                    )
                )
            )
        # The port is single-attempt and the tool is pure: dispatch counts are known
        # even when measurements from a failed operation are missing.
        usage = Usage(
            llm_calls=1 if resource == "llm" else 0,
            tool_calls=1 if resource == "tool" else 0,
            input_tokens=measured.input_tokens if resource == "llm" else 0,
            output_tokens=measured.output_tokens if resource == "llm" else 0,
            total_tokens=measured.total_tokens if resource == "llm" else 0,
            cost_usd=measured.cost_usd,
        )
        self._usage = Usage.model_validate(
            {
                key: (
                    getattr(self._usage, key) + getattr(usage, key)
                    if getattr(self._usage, key) is not None and getattr(usage, key) is not None
                    else None
                )
                for key in Usage.model_fields
            }
        )
        known_tokens = usage.total_tokens
        if known_tokens is None:
            lower_bound = (usage.input_tokens or 0) + (usage.output_tokens or 0)
            known_tokens = (
                lower_bound
                if usage.input_tokens is not None and usage.output_tokens is not None
                else max(bound.tokens, lower_bound)
            )
        charged = BudgetCharge(
            llm_calls=bound.llm_calls,
            tool_calls=bound.tool_calls,
            tokens=known_tokens if known_tokens is not None else bound.tokens,
            cost_usd=usage.cost_usd if usage.cost_usd is not None else bound.cost_usd,
        )
        self._charged = BudgetCharge.model_validate(
            {
                key: getattr(self._charged, key) - getattr(bound, key) + getattr(charged, key)
                for key in BudgetCharge.model_fields
            }
        )
        if charged.tokens > bound.tokens or charged.cost_usd > bound.cost_usd:
            # A false trusted bound cannot undo incurred usage. Preserve it and stop;
            # never continue under a fabricated within-budget claim.
            raise BudgetExceededError()
        if invalid:
            raise VerificationFailedError()

    def release(self, reservation: int) -> None:
        """Refund an operation that was reserved but never dispatched."""
        if reservation not in self._pending:
            raise InvalidInputError()
        _, bound = self._pending.pop(reservation)
        self._charged = BudgetCharge.model_validate(
            {
                key: getattr(self._charged, key) - getattr(bound, key)
                for key in BudgetCharge.model_fields
            }
        )
