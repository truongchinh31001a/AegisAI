"""Pure authorized launch planning, separate from both fake and future runtime."""

from hashlib import sha256

from aegis.core.contracts import Principal, validate_contract
from aegis.core.errors import BudgetExceededError, ForbiddenError, InvalidInputError
from aegis.core.json import canonical_json
from aegis.core.mcp import MCPDataRef
from aegis.core.sandbox import ExecutionSpec, SandboxAuthorization, SandboxPolicy
from aegis.core.sandbox_launcher import (
    SandboxLaunchPlan,
    SandboxLaunchProfile,
    SandboxLaunchScope,
    validate_launch_capacity,
)


class SandboxPlanner:
    def __init__(self, profile: SandboxLaunchProfile, *, policy: SandboxPolicy) -> None:
        self._profile = validate_contract(SandboxLaunchProfile, profile)
        self._policy = policy

    def plan(
        self, spec: ExecutionSpec, approved_input_refs: tuple[MCPDataRef, ...], principal: Principal
    ) -> SandboxLaunchPlan:
        spec = validate_contract(ExecutionSpec, spec)
        principal = validate_contract(Principal, principal)
        if not isinstance(approved_input_refs, tuple) or len(approved_input_refs) > 16:
            raise InvalidInputError()
        refs = tuple(validate_contract(MCPDataRef, ref) for ref in approved_input_refs)
        stamp = validate_contract(SandboxAuthorization, self._policy.authorize(spec, principal))
        if any(
            ref.tenant_id != spec.tenant_id
            or ref.snapshot_id != spec.snapshot_id
            or ref.policy_version != spec.policy_version
            for ref in refs
        ):
            raise ForbiddenError()
        if len({ref.ref_id for ref in refs}) != len(refs):
            raise InvalidInputError()
        limits = spec.limits.model_dump()
        maxima = self._profile.max_limits.model_dump()
        code = spec.code.encode("utf-8")
        if (
            any(limits[key] > maxima[key] for key in limits)
            or len(code) > spec.limits.max_code_bytes
            or sum(ref.size_bytes for ref in refs) > spec.limits.max_input_bytes
        ):
            raise BudgetExceededError()
        try:
            validate_launch_capacity(self._profile, spec.limits)
        except ValueError:
            raise InvalidInputError() from None
        request = {
            "spec": spec.model_dump(mode="json"),
            "input_refs": [ref.model_dump(mode="json") for ref in refs],
        }
        return SandboxLaunchPlan(
            scope=SandboxLaunchScope(
                execution_id=spec.execution_id,
                task_id=spec.task_id,
                user_id=spec.user_id,
                tenant_id=spec.tenant_id,
                snapshot_id=spec.snapshot_id,
                policy_version=spec.policy_version,
            ),
            profile=self._profile,
            profile_checksum=self._profile.checksum,
            limits=spec.limits,
            authorization=stamp,
            input_refs=refs,
            code_checksum=sha256(code).hexdigest(),
            code_size_bytes=len(code),
            request_checksum=sha256(canonical_json(request).encode("utf-8")).hexdigest(),
        )
