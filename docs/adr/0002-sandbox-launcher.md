# ADR 0002 — Design-only restricted sandbox launcher

Status: Accepted for P4-02 planning/preview boundaries; runtime/isolation acceptance open.

## Context

The design separates untrusted Python execution from API/worker credentials and
the daemon control plane. P4-01 supplies a scripted fake, not isolation. P4-02 is
authorized to design a launcher/profile and isolation environment without executing
submitted code on the host or in containers.

## Decision

Use core profile/plan contracts and a pure policy-aware metadata planner. Keep Docker
field translation in `apps.adapters`, with no client/endpoint/start API. A preview
is permanently marked design-only/disabled and accepts synthetic image metadata
only. No feature flag can enable execution. The image stays unset until a separate
reviewed image/runner exists. No change to the existing fake or RUN_CODE harness.

Target a disposable Linux VM with rootless user namespaces and observed cgroup v2
delegation. Use a fixed non-root, network-none, read-only-root profile, bounded tmpfs,
capability drop, no-new-privileges and active default seccomp. Inherited image volumes
and unapproved environment must be rejected. Never expose raw Docker options or
host paths through a future launcher API. Unsupported controls must fail closed.

Declare 30 seconds maximum execution, 2 seconds termination grace and 5 seconds
cleanup, all subject to the outer task budget. CPU rate and per-process RLIMIT are
separate from aggregate CPU monitoring. A future supervisor must implement output/
artifact caps, current authorization, cancellation-safe cleanup and reconciliation
of ambiguous transport outcomes. Current code does none of those runtime actions.

Record required isolation scenarios as a versioned NOT_RUN inventory. Offline
configuration tests cannot close an isolation gate or establish public/adversarial
container safety. Follow the [launcher design](../sandbox-launcher.md) before adding
an operational transport/runner and actual runtime evidence in a later task.

## Consequences

The design and security settings are reviewable/testable offline, and domain code
remains infrastructure independent. There is no runnable image, Dockerfile, daemon
adapter or isolation test runner yet. The existing fake remains the only executor.
Plans/hashes are metadata, not authorization, authentication or proof of enforcement.
