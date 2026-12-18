"""Finite in-memory launcher simulator. No Docker, process, files or code execution."""

from collections import Counter, deque
from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256
from typing import Annotated, Literal
from uuid import uuid4

import httpx
from pydantic import Field, StrictBool

from aegis.core.contracts import Contract, validate_contract
from aegis.core.errors import AegisError, ForbiddenError, InvalidInputError
from aegis.core.json import canonical_json, parse_json
from aegis.core.sandbox import ExecutionArtifact, ExecutionSpec
from aegis.core.sandbox_launcher import SandboxLaunchPlan
from aegis.core.sandbox_runtime import (
    RUNTIME_CONTROLS,
    RuntimeAck,
    RuntimeCollection,
    RuntimeHandle,
    RuntimeInput,
    RuntimeInspection,
    RuntimeLease,
    RuntimeOwnership,
    RuntimePoll,
    RuntimeReadiness,
    RuntimeSample,
)
from apps.adapters.sandbox_docker import DockerSandboxDesign, MockSandboxImage, render_docker_create
from apps.adapters.sandbox_runtime import PROTOCOL


class MockLifecycleScript(Contract):
    samples: Annotated[tuple[RuntimeSample, ...], Field(min_length=1, max_length=128)] = (
        RuntimeSample(state="EXITED", exit_code=0, stdout="synthetic\n"),
    )
    artifacts: Annotated[tuple[ExecutionArtifact, ...], Field(max_length=16)] = ()
    ignore_term: StrictBool = False
    ignore_kill: StrictBool = False
    retain_on_remove: StrictBool = False
    orphan_after_remove: StrictBool = False


@dataclass
class _Resource:
    plan: SandboxLaunchPlan
    handle: RuntimeHandle
    script: MockLifecycleScript
    state: Literal["CREATED", "RUNNING", "STOPPED"] = "CREATED"
    staged: bool = False
    removed: bool = False
    polls: int = 0


class MockSandboxLauncher:
    """Synthetic RPC server with bounded records, late-create fences and counters.

    Controls/statistics are scripted assertions, not observed OS measurements.
    Completed records and sealed leases are retained, never evicted for replay.
    """

    def __init__(
        self,
        script: Sequence[MockLifecycleScript],
        *,
        design: DockerSandboxDesign,
        image: MockSandboxImage,
    ) -> None:
        self.design = validate_contract(DockerSandboxDesign, design)
        self.image = validate_contract(MockSandboxImage, image)
        if len(script) > 128:
            raise InvalidInputError()
        self._script = deque(validate_contract(MockLifecycleScript, step) for step in script)
        if (
            sum(
                len(canonical_json(step.model_dump(mode="json")).encode("utf-8"))
                for step in self._script
            )
            > 8_388_608
        ):
            raise InvalidInputError()
        self._resources: dict[str, _Resource] = {}
        self._sealed: dict[str, RuntimeLease] = {}
        self.calls: Counter[str] = Counter()
        self.events: deque[tuple[str, str | None]] = deque(maxlen=256)

    @property
    def live_resources(self) -> int:
        return sum(not r.removed or r.script.orphan_after_remove for r in self._resources.values())

    def _ready(self, plan: SandboxLaunchPlan) -> RuntimeReadiness:
        render_docker_create(plan, self.design, self.image)
        return RuntimeReadiness(
            profile_checksum=plan.profile_checksum,
            image_digest=self.image.image_ref.rsplit(":", 1)[1],
            controls=RUNTIME_CONTROLS,
        )

    def _resource(self, value: object) -> _Resource:
        handle = validate_contract(RuntimeHandle, value)
        resource = self._resources.get(handle.lease.lease_id)
        if resource is None or resource.handle != handle or resource.removed:
            raise ForbiddenError()
        return resource

    async def handle_request(self, request: httpx.Request) -> httpx.Response:
        # Only an in-process MockTransport calls this method. Code remains inert
        # even when syntactically valid or containing host/network/process probes.
        operation = request.url.path.removeprefix("/v1/runtime/")
        allowed = {
            "preflight": {"plan"},
            "create": {"plan", "lease"},
            "inspect": {"handle"},
            "stage": {"handle", "input"},
            "start": {"handle"},
            "poll": {"handle"},
            "collect": {"handle"},
            "signal": {"handle", "signal"},
            "remove": {"handle"},
            "reconcile": {"lease"},
        }
        if request.method != "POST" or operation not in allowed or len(request.content) > 8_388_608:
            return httpx.Response(400)
        try:
            wire = parse_json(request.content.decode("utf-8"))
            if (
                not isinstance(wire, dict)
                or set(wire) != {"protocol", "payload"}
                or wire["protocol"] != PROTOCOL
                or not isinstance(wire["payload"], dict)
                or set(wire["payload"]) != allowed[operation]
            ):
                raise InvalidInputError()
            payload = wire["payload"]
            self.calls[operation] += 1
            self.events.append((operation, None))  # never retain code, bodies or tokens
            result = self._dispatch(operation, payload)
            return httpx.Response(
                200, json={"protocol": PROTOCOL, "result": result.model_dump(mode="json")}
            )
        except ForbiddenError:
            return httpx.Response(403)
        except (AegisError, ValueError, UnicodeError):
            return httpx.Response(400)

    def _dispatch(self, op: str, payload: dict[str, object]) -> Contract:
        if op in {"preflight", "create"}:
            plan = validate_contract(SandboxLaunchPlan, payload["plan"])
            ready = self._ready(plan)
            if op == "preflight":
                return ready
            lease = validate_contract(RuntimeLease, payload["lease"])
            if (
                lease.plan_checksum != plan.checksum
                or lease.lease_id in self._resources
                or lease.lease_id in self._sealed
                or len(self._resources) >= 128
                or not self._script
            ):
                raise InvalidInputError()
            handle = RuntimeHandle(resource_id=uuid4().hex, lease=lease)
            self._resources[lease.lease_id] = _Resource(plan, handle, self._script.popleft())
            return handle
        if op == "reconcile":
            lease = validate_contract(RuntimeLease, payload["lease"])
            resource = self._resources.get(lease.lease_id)
            sealed = self._sealed.get(lease.lease_id)
            if (resource is not None and resource.handle.lease != lease) or (
                sealed is not None and sealed != lease
            ):
                raise ForbiddenError()
            if sealed is None and len(self._sealed) >= 128:
                return RuntimeOwnership(lease=lease, state="UNKNOWN")
            # Atomic in this single-loop mock: prevent any subsequent late create.
            self._sealed[lease.lease_id] = lease
            if resource is None or resource.removed:
                return RuntimeOwnership(
                    lease=lease,
                    state="ABSENT",
                    creation_settled=True,
                    no_descendants=resource is None or not resource.script.orphan_after_remove,
                )
            return RuntimeOwnership(
                lease=lease,
                state=resource.state,
                handle=resource.handle,
                creation_settled=True,
                no_descendants=resource.state != "RUNNING",
            )
        resource = self._resource(payload["handle"])
        handle = resource.handle
        if op == "inspect":
            return RuntimeInspection(
                **self._ready(resource.plan).model_dump(), handle=handle, state=resource.state
            )
        if op == "stage":
            if resource.state != "CREATED" or resource.staged:
                raise InvalidInputError()
            incoming = validate_contract(RuntimeInput, payload["input"])
            spec = ExecutionSpec(
                **resource.plan.scope.model_dump(), code=incoming.code, limits=resource.plan.limits
            )
            refs = resource.plan.input_refs
            request = {
                "spec": spec.model_dump(mode="json"),
                "input_refs": [r.model_dump(mode="json") for r in refs],
            }
            if sha256(
                canonical_json(request).encode("utf-8")
            ).hexdigest() != resource.plan.request_checksum or len(incoming.inputs) != len(refs):
                raise InvalidInputError()
            for expected, data in zip(refs, incoming.inputs, strict=True):
                raw = canonical_json(data.data).encode("utf-8")
                if (
                    data.reference != expected
                    or len(raw) != expected.size_bytes
                    or sha256(raw).hexdigest() != expected.checksum
                ):
                    raise InvalidInputError()
            resource.staged = True  # body/code deliberately not saved or interpreted
        elif op == "start":
            if (
                not resource.staged
                or resource.state != "CREATED"
                or handle.lease.lease_id in self._sealed
            ):
                raise InvalidInputError()
            resource.state = "RUNNING"
        elif op == "poll":
            if resource.state != "RUNNING":
                raise InvalidInputError()
            step = resource.script.samples[min(resource.polls, len(resource.script.samples) - 1)]
            resource.polls += 1
            if step.state == "EXITED":
                resource.state = "STOPPED"
            return RuntimePoll(**step.model_dump(), sequence=resource.polls, handle=handle)
        elif op == "collect":
            if resource.state != "STOPPED":
                raise InvalidInputError()
            return RuntimeCollection(handle=handle, artifacts=resource.script.artifacts)
        elif op == "signal":
            signal = payload["signal"]
            if signal not in {"TERM", "KILL"}:
                raise InvalidInputError()
            if not (
                resource.script.ignore_term if signal == "TERM" else resource.script.ignore_kill
            ):
                resource.state = "STOPPED"
        elif op == "remove":
            if resource.state == "RUNNING":
                raise InvalidInputError()
            if not resource.script.retain_on_remove:
                resource.removed = True
        return RuntimeAck(handle=handle)
