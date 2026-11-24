# Independent diagnostic / launcher review — 2026-10-23

Scope: read-only source review of `scheduler.rs`, `execution.rs`, `launcher.py`, and supporting planner/sidecar paths. No tests, source edits, daemon operations or workloads were performed by this review. Build and runtime evidence remain the main coordinator's responsibility.

## Diagnostic findings and disposition

1. Initial forced-eviction implementation could leave the sole idle process with unmapped allocations and then enable it without restore. The prefetch queue clears `LastActive` to `None`, while ordinary `handle_sched_request` invoked `perform_migration` only when an active/last-active process existed. The migration author was notified before execution. Latest reviewed source adds an opt-in `active_client=None` before-enable call to the ordinary restore planner. Default behavior remains unchanged when `NIXIE_DIAGNOSTIC_EVICTION` is absent.
2. Initial proposed explicit restore through existing `gpu_prefetch_task` would not restore a sole process: that planner budgets incoming handles only against donor process GPU handles, so an empty donor list yields zero selected restore entries and can return an empty successful task. Latest reviewed source adds an explicitly diagnostic bounded SHM-to-GPU direct task that verifies the selected handles actually exist in SHM and checks physical NVML free space. It bypasses only the donor-dependent diagnostic restore case, preserving the default planner.
3. `DataMigrationTask::run()` returns unit and continues after logging worker/RPC failure. Therefore a before-enable restore call is insufficient by itself to guarantee residency. Reviewer requested a diagnostic-only fresh off-GPU residual check before Enable. Final source was re-read and now makes that query, logs an ERROR and returns Unavailable before setting Active / issuing Enable if any off-GPU entries remain. Runtime verification remains the coordinator's responsibility. The external controller must not release the workload's host hold based only on CLI success or the generic completion summary.

Observed bounds in latest source: opt-in environment value must be exactly `1`; one transfer request; supported directions GPU-to-SHM / SHM-to-GPU; request 0 < bytes <= 256 MiB; whole-handle selection total <= 256 MiB; currently active target rejected; target registration/device mapping checked; Disable/synchronize acknowledgement before enumeration; physical SHM existence or NVML free capacity checked as appropriate. The implementation's restore headroom is 256 MiB; actual experiment admission should retain the harness's 1 GiB physical free safety margin.

## Event accounting

GPU/SHM event end records use `MigrationResponse::Success` bytes; AlreadyFreed is false with no migrated-byte claim, and RPC failure is false. The sidecar Success reply is after CUDA event synchronization and relevant residency processing. The events establish copy/RPC completion reports, with workload data verification still needed for integrity.

Backend success events are emitted after the store/load operation and record actual fallback destination. SHM-to-HostMem fallback may have a start event naming intended HostMem and an end event naming actual Storage. Current parser counts standalone end events using their own duration/source/destination, so fallback does not mispair those totals. Future paired timelines need an operation identity or an intended-destination field.

Generic `Data migration completed` remains a planned aggregate summary even when a worker failed; use per-buffer successful ends, residency and checksum verification as evidence. This was communicated to the coordinator and migration author.

## Launcher findings

Concrete issues were communicated to the coordinator:

- Resource checks in finalization originally could throw before saving results and mirroring evidence. Latest observed launcher catches final resource snapshot failure and retains it.
- Inherited diagnostic/event environment flags originally could silently activate behavior in a labeled baseline. Latest observed launcher explicitly removes both before opt-in configuration.
- Startup retries originally overwrote one startup-status log. Latest observed launcher uses an attempt-specific filename.
- Preflight checks remain outside the run try/finally in the last reviewed version; an early resources/daemon/SHM failure can leave an empty run directory without results or mirror. Coordinator was notified to preserve these stopped attempts.

No findings above should be interpreted as an observed GPU failure or migration experiment result. They were found by source inspection.

## Final-source follow-up

The migration author additionally added `DataMigrationTask::has_work()` and an early return at the beginning of `run()` before constructing channels or spawning workers. Read-only review confirms the predicate covers nonempty incoming/outgoing GPU handle lists and every existing backend transfer list. A present GPU specification with no handle entries is correctly treated as no work. This is a change to the normal no-op path, separate from diagnostic gating. It is described by the author/coordinator as mitigation after an observed empty-migration hang; this review does not establish the original hang's root cause or claim runtime confirmation.

The final opt-in restore/guard changes have no additional blocking issue from this read-only review. Compilation and experiments must still establish their behavior; no tests were run by this reviewer during this follow-up.
