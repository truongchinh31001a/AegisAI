"""Bounded exact read-cache: authorization before lookup and at publication."""

import asyncio
import math
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from threading import RLock
from time import monotonic

from pydantic import ValidationError

from aegis.core.cache import (
    CacheAuthorization,
    CacheLimits,
    CacheOperation,
    CachePolicy,
    CacheValue,
    ExactCacheContext,
    ExactCacheEntry,
    ExactCacheKey,
    cache_context_hash,
    cache_key_hash,
    cache_principal_hash,
)
from aegis.core.contracts import Principal, validate_contract
from aegis.core.errors import (
    AegisError,
    BudgetExceededError,
    ForbiddenError,
    InvalidInputError,
    ProviderUnavailableError,
    VerificationFailedError,
)
from aegis.core.json import canonical_json, parse_json

type CacheScope = tuple[str, str, str, str]


def cache_input_digest(data: object) -> str:
    """Exact JSON inputs only; no lowercasing, fuzzy matching or semantic equality."""
    value = validate_contract(CacheValue, {"data": data})
    try:
        raw = canonical_json(value.data).encode()
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise InvalidInputError() from None
    if len(raw) > 131072:
        raise BudgetExceededError()
    return sha256(raw).hexdigest()


@dataclass(frozen=True)
class _Stored:
    raw: str
    reserved_bytes: int
    expires_at: float
    scope: CacheScope


class InMemoryExactCache:
    """Ephemeral reference; no I/O, producer dispatch, fallback or saved cost claims.

    The application owns context/source/model pins and fresh authenticated principal.
    Policy ports must check current source access, not just possession of a key.
    The lock protects local storage; it is not an atomic transaction with policy.
    """

    def __init__(
        self,
        *,
        policy: CachePolicy,
        limits: CacheLimits | None = None,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._policy = policy
        self._limits = validate_contract(CacheLimits, CacheLimits() if limits is None else limits)
        self._clock = clock
        self._last_now = 0.0
        self._entries: OrderedDict[str, _Stored] = OrderedDict()
        self._total_bytes = 0
        self._epoch = 0
        self._lock = RLock()

    @property
    def entry_count(self) -> int:
        with self._lock:
            return len(self._entries)

    @property
    def total_bytes(self) -> int:
        with self._lock:
            return self._total_bytes

    def _now(self) -> float:
        try:
            now = self._clock()
            if type(now) not in {int, float} or not math.isfinite(now) or now < self._last_now:
                raise ValueError()
            result = float(now)
        except Exception:
            raise ProviderUnavailableError() from None
        finally:
            self._cancelled()
        self._last_now = result
        return result

    @staticmethod
    def _cancelled() -> None:
        task = asyncio.current_task()
        if task is not None and task.cancelling():
            raise asyncio.CancelledError()

    def _authorize(
        self, context: ExactCacheContext, principal: Principal, operation: CacheOperation
    ) -> CacheAuthorization:
        try:
            auth = validate_contract(
                CacheAuthorization, self._policy.authorize(context, principal, operation)
            )
        except AegisError:
            raise
        except Exception:
            raise ProviderUnavailableError() from None
        finally:
            self._cancelled()
        if (
            auth.tenant_id != principal.tenant_id
            or auth.principal_hash != cache_principal_hash(principal)
            or auth.context_hash != cache_context_hash(context)
            or auth.policy_version != principal.policy_version
            or auth.operation != operation
        ):
            raise ForbiddenError()
        return auth

    def _fresh(
        self,
        auth: CacheAuthorization,
        context: ExactCacheContext,
        principal: Principal,
        epoch: int,
    ) -> None:
        try:
            self._policy.check(auth, context, principal)
        except AegisError:
            raise
        except Exception:
            raise ProviderUnavailableError() from None
        finally:
            self._cancelled()
        self._current(epoch)

    def _current(self, epoch: int) -> None:
        self._cancelled()
        if self._epoch != epoch:
            raise VerificationFailedError()

    @staticmethod
    def _key(context: ExactCacheContext, auth: CacheAuthorization) -> ExactCacheKey:
        return ExactCacheKey(
            tenant_id=auth.tenant_id,
            principal_hash=auth.principal_hash,
            policy_version=auth.policy_version,
            policy_revision=auth.revision,
            context=context,
        )

    @staticmethod
    def _scope(context: ExactCacheContext, principal: Principal) -> CacheScope:
        return principal.tenant_id, context.namespace, context.task_type, context.snapshot_id

    def _drop(self, digest: str) -> None:
        entry = self._entries.pop(digest, None)
        if entry is not None:
            self._total_bytes -= entry.reserved_bytes

    def _prune(self, now: float) -> None:
        for digest, entry in tuple(self._entries.items()):
            if now >= entry.expires_at:
                self._drop(digest)

    async def get(self, context: ExactCacheContext, principal: Principal) -> ExactCacheEntry | None:
        context = validate_contract(ExactCacheContext, context)
        principal = validate_contract(Principal, principal)
        self._cancelled()
        with self._lock:
            epoch = self._epoch
            auth = self._authorize(context, principal, "read")
            self._fresh(auth, context, principal, epoch)
            key = self._key(context, auth)
            digest = cache_key_hash(key)
            now = self._now()
            self._current(epoch)
            stored = self._entries.get(digest)
            if stored is None or now >= stored.expires_at:
                if stored is not None:
                    self._drop(digest)
                self._fresh(auth, context, principal, epoch)
                return None
            try:
                if (
                    len(stored.raw.encode()) != stored.reserved_bytes
                    or stored.reserved_bytes > self._limits.max_entry_bytes
                    or stored.scope != self._scope(context, principal)
                ):
                    raise ValueError("Storage size mismatch")
                parse_json(stored.raw)
                entry = ExactCacheEntry.model_validate_json(stored.raw)
                if (
                    entry.key != key
                    or entry.expires_at != stored.expires_at
                    or entry.created_at > now
                    or entry.expires_at > entry.created_at + self._limits.max_ttl_seconds
                ):
                    raise ValueError("Stored binding mismatch")
            except (ValueError, TypeError, RecursionError, UnicodeError):
                self._drop(digest)
                raise VerificationFailedError() from None
            self._fresh(auth, context, principal, epoch)
            now = self._now()
            self._current(epoch)
            if self._entries.get(digest) is not stored:
                raise VerificationFailedError()
            if now >= entry.expires_at:
                self._drop(digest)
                return None
            self._entries.move_to_end(digest)
            return entry

    async def put(
        self,
        context: ExactCacheContext,
        value: CacheValue,
        principal: Principal,
        *,
        ttl_seconds: float | None = None,
    ) -> None:
        context = validate_contract(ExactCacheContext, context)
        principal = validate_contract(Principal, principal)
        value = validate_contract(CacheValue, value)
        self._cancelled()
        ttl = self._limits.default_ttl_seconds if ttl_seconds is None else ttl_seconds
        if (
            type(ttl) not in {float, int}
            or not (0 < ttl <= self._limits.max_ttl_seconds)
            or not math.isfinite(ttl)
        ):
            raise InvalidInputError()
        try:
            raw_value = canonical_json(value.model_dump(mode="json")).encode()
        except (ValueError, TypeError, RecursionError, UnicodeError):
            raise InvalidInputError() from None
        if len(raw_value) > 1_048_576:
            raise BudgetExceededError()
        with self._lock:
            epoch = self._epoch
            auth = self._authorize(context, principal, "write")
            key = self._key(context, auth)
            self._fresh(auth, context, principal, epoch)
            now = self._now()
            self._current(epoch)
            if not math.isfinite(now + ttl) or now + ttl <= now:
                raise ProviderUnavailableError()
            try:
                entry = ExactCacheEntry(
                    key=key,
                    value=value,
                    checksum=sha256(raw_value).hexdigest(),
                    value_bytes=len(raw_value),
                    created_at=now,
                    expires_at=now + ttl,
                )
                raw = canonical_json(entry.model_dump(mode="json"))
            except (ValidationError, ValueError, TypeError, RecursionError, UnicodeError):
                raise InvalidInputError() from None
            size = len(raw.encode())
            if size > self._limits.max_entry_bytes:
                raise BudgetExceededError()
            self._cancelled()
            if self._limits.max_entries == 0 or self._limits.max_total_bytes == 0:
                return  # Disabled cache still requires authorization; no producer is run.
            if size > self._limits.max_total_bytes:
                raise BudgetExceededError()
            self._fresh(auth, context, principal, epoch)
            now = self._now()
            self._current(epoch)
            if now >= entry.expires_at:
                return
            self._prune(now)
            digest = cache_key_hash(key)
            self._drop(digest)
            while self._entries and (
                len(self._entries) >= self._limits.max_entries
                or self._total_bytes + size > self._limits.max_total_bytes
            ):
                self._drop(next(iter(self._entries)))
            self._entries[digest] = _Stored(
                raw=raw,
                reserved_bytes=size,
                expires_at=entry.expires_at,
                scope=self._scope(context, principal),
            )
            self._total_bytes += size

    async def invalidate(self, context: ExactCacheContext, principal: Principal) -> None:
        """Invalidate this tenant/namespace/task/snapshot across all principal keys."""
        context = validate_contract(ExactCacheContext, context)
        principal = validate_contract(Principal, principal)
        self._cancelled()
        with self._lock:
            epoch = self._epoch
            auth = self._authorize(context, principal, "invalidate")
            self._fresh(auth, context, principal, epoch)
            scope = self._scope(context, principal)
            self._epoch += 1
            for digest, stored in tuple(self._entries.items()):
                if stored.scope == scope:
                    self._drop(digest)
