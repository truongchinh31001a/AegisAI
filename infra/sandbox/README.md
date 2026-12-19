# Sandbox design bundle P4-02

- [profile.v1.json](profile.v1.json): versioned resource/profile declaration,
  execution disabled and image unset.
- [isolation-environment.v1.json](isolation-environment.v1.json): required disposable
  VM/environment constraints and 18 NOT_RUN scenario designs.

Review with `uv run python -m apps.sandbox_design`. The CLI validates/prints metadata;
it never runs Docker or submitted code. Both JSON files ship in the wheel; this
directory also ships in the source distribution. No secrets or host paths belong here.

See [launcher design and future evidence procedure](../../docs/sandbox-launcher.md)
and [ADR 0002](../../docs/adr/0002-sandbox-launcher.md). There is no Dockerfile,
Compose launcher service, built image, daemon adapter or executable isolation suite.
The CI configuration runs offline tests only. Real SBX/E2E isolation gates stay open.

P4-03 adds [restricted HTTP mock lifecycle/supervisor tests](../../docs/sandbox-runtime.md)
to the offline suite. The bundle remains disabled/NOT_RUN and its image remains unset;
no runtime bridge, Dockerfile or daemon has been added.

P4-04 adds the [offline failure/recovery matrix](../../docs/phase-four-acceptance.md)
and [inert wire/frame codec](../../docs/sandbox-wire.md). Both JSON declarations stay
unchanged/NOT_RUN; no executable isolation suite or durable recovery is implied.

P4-05 provides [authenticated bridge and local ownership design](../../docs/sandbox-bridge.md)
with a temporary SQLite metadata smoke. No daemon service, public listener, TLS/JWT
configuration, effect dispatcher, Dockerfile or live credentials are provided here.
