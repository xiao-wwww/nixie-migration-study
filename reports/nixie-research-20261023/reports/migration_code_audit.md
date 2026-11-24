# Nixie small migration code audit — 2026-10-23

Read-only inspection of `/home/biubiu/Nixie` in Ubuntu-22.04 as `biubiu`. No source changes, daemon changes, GPU work, sudo, or installs were made during this audit. The existing modified source was preserved.

## What the current interfaces can prove

`--device-limit 'g:256m'` is a **per-process logical allocation ceiling**. The `g` means default for GPU devices, not a single memory budget shared among all clients. `runtime/mod.rs:get_allowed_devices_mem` computes it, each handshake in `runtime/daemon_server.rs` sends that same ceiling to its client, and `sidecar/intercept.rs:cudaMalloc` checks the process-local `CURRENT_ALLOCATION_SIZE` against it and immediately returns CUDA OOM on excess. Updating this setting does not update existing clients' `OnceLock` ceiling.

`migration_plan.rs:AbstractDataHandle::gpu_free_space` reads actual NVML `memory_info().free`; it does not subtract the logical ceiling. `sidecar/intercept.rs:cuda_mem_get_info_impl` likewise calls the real CUDA memory-info function. Therefore lowering this ceiling while physical GPU memory remains plentiful does **not** force small allocations out of GPU. Artificially filling the laptop GPU would violate the intended small experiment and is not proposed.

The CLI accepts move syntax such as:

```sh
./target/release/nixie prefetch '1234:shm->hostmem=32m'
./target/release/nixie prefetch '1234:hostmem->shm=32m'
./target/release/nixie prefetch '1234:shm->gpu0=32m'
```

`1234` must be a currently registered PID and the process must not be actively computing when the request is handled. `scheduler.rs:handle_prefetch_request` explicitly rejects **every source GPU** request (`Cannot prefetch from GPU buffers`). GPU prefetch accepts only existing off-GPU residual allocations and caps arrivals to the other inactive processes' evictable data; it cannot bootstrap the first GPU-to-SHM transfer when all allocations remain on GPU. Local prefetch uses `allow_incomplete: true`: absent source data produces an empty plan rather than proving migration. Moreover `control/client.rs:prefetch` can print `Prefetch request failed` but still return `Ok(PrefetchResponse)`; a CLI exit code of zero alone is insufficient.

## Granularity and SHM

`common/constant.rs` defines `MIN_ALLOCATION_SIZE = 2 MiB`, `MAX_ALLOCATION_SIZE = 128 MiB`, control-plane reserve 256 MiB and CUDA process reserve 768 MiB. Intercepted large allocations are rounded up to 2 MiB and split into at most 128 MiB handles. Transfers select whole handles and may exceed a requested byte count.

`ShmBufferManager::new` requires SHM capacity be a multiple of 128 MiB. `shm_buffer.rs:try_reserve` checks an already-present PID's current bytes plus new handle plus **256 MiB >= capacity**, rejecting that reservation. The first handle for a PID has no existing `pid_counter` entry, so this is not an unconditional 256 MiB minimum; however 128/256 MiB capacity is unsuitable for multiple simultaneously resident handles of one PID. A **512 MiB SHM buffer** permits a small 32–128 MiB payload plus headroom without increasing task payload to hundreds of MiB. It does pin/register a larger SHM mapping, so explicitly record its capacity. This is an experimental configuration recommendation, not a change performed by this audit.

For ordinary scheduling, incoming off-GPU residual bytes are compared to physical free memory after a 256 MiB safety subtraction. Allocation-driven memory requests instead ask for a supplied amount directly. A real first eviction with small GPU load therefore needs a deliberately invoked test/control memory request or a new narrowly scoped explicit eviction interface. Existing public CLI alone has no such interface under plentiful physical memory. This capability gap should be reported honestly, or addressed with an isolated, clearly labeled test-only extension rather than claimed as validation of original CLI behavior.

## Evidence limits in existing logs

`Created migration task` and `Created organize task` are **plans**, not completions. The trailing microseconds measure plan construction only. `{}` and `0.00 B(0)` must never count as positive transfer.

`execution.rs:DataMigrationTask::run` reports `Data migration completed ... largest transfer size ...`, but this byte number is the maximum of selected plan groups, **not total transferred bytes**. Its duration is the time spent awaiting spawned workers (workers are spawned beforehand); display precision is 0.001 s. It ignores `join_all` results, so the completion string by itself is not conclusive success if a worker panicked. D2H `moved ... buffers` uses the initial selected entry count even if an RPC warns; H2D processed counters also require error-log inspection. Require positive plan, successful post-migration correctness, location/status transitions and no relevant errors for a stronger conclusion.

SHM-to-backend can fall back from HostMem to storage if host capacity is exhausted. `shm -> backend` summary does not identify actual destination. A plan and aggregate completion cannot establish HostMem specifically without the status transition and absence of fallback/error evidence.

Profiling feature logs `!! D2H-Profile` and `!! H2D-Profile` contain tuples `(size_bytes, elapsed_microseconds, system_epoch_microseconds)`. These sizes and system timestamps are explicit, but duration includes local waits/coordination between profile entries and does not isolate PCIe copy latency. The profile push itself can occur after an error/warning, so tuples are reported activity rather than unconditional correctness proof.

Trace file log timestamps contain full UTC dates. Stdout prints local time-of-day only; do not invent a date/timezone for those lines. The parser leaves their timestamp null unless metadata explicitly supplies `daemon_log_date` and `daemon_timezone_offset`. Log timestamps are wall clock; they are never substituted for `monotonic_ns`.

Human-readable sizes are rounded. The parser keeps such sizes as evidence estimates and leaves `bytes` null except when exact byte units or integer byte records are present. Human-readable 0-byte plans are safely classified empty; positive rounded size proves a positive reported amount, not exact bytes.

## Isolated diagnostic implementation added after the read-only audit

The parent experiment approved a deliberately opt-in extension to address the bootstrap gap. The source was then modified in `scheduler.rs` and `execution.rs`; all unrelated existing modifications were preserved. These changes should not be described as evidence that original Nixie naturally evicted under the configured logical ceiling.

With the daemon environment `NIXIE_DIAGNOSTIC_EVICTION=1`, a **single** operation `PID:gpu0->shm=32m` or `PID:shm->gpu0=32m` uses a bounded direct diagnostic plan. It accepts only known, inactive targets, synchronizes via a Disable RPC before collecting handles, requires positive requested bytes up to 256 MiB, and caps selected whole handles at 256 MiB. Eviction requires SHM free capacity greater than selected bytes plus 256 MiB. Restore selects only handles actually in SHM and requires physical NVML free bytes greater than selected bytes plus 256 MiB. It does not depend on donor data. No re-enable occurs in this diagnostic operation; the experiment must explicitly restore and verify before releasing the host HOLD.

The default source-GPU rejection and default donor-based GPU prefetch planner remain unchanged when this environment variable is absent. In diagnostic mode only, scheduling from the no-active-client state performs residual restoration before enabling; a fresh off-GPU residual query blocks Enable if any handle remains. This protects the diagnostic case from the original scheduling path that otherwise skips migration when prefetch has cleared LastActive.

With `NIXIE_EVENT_TRACE=1`, per-buffer start/end JSON records include true Linux `CLOCK_MONOTONIC` nanoseconds, independent epoch wall nanoseconds, PID/device/handle, actual RPC response bytes, source and actual destination, duration, and response outcome. AlreadyFreed and RPC errors are distinct failed outcomes. SHM-to-backend fallback records storage as the actual destination. These measurements are copy/RPC interval reports and still require post-copy content validation. Worker join errors are now logged explicitly; aggregate completion remains a weaker report.

An observed original-binary pilot hang ended after an empty migration plan without its completion log. A minimal `has_work()` predicate and an early return at the start of `DataMigrationTask::run` now avoid spawning any channels/workers for a wholly empty plan. The predicate checks empty incoming/outgoing GPU specifications and every backend vector/map. A pure unit test covers empty and nonempty task shapes without CUDA. This is a targeted mitigation for the observed empty-task wait; the observation alone does not prove the original deadlock's root cause. Build and execution validation are owned by the parent experiment.

`scripts/parser.py --run-dir DIR` writes only `events.jsonl` and `parser-summary.json`. It ingests structured events, legacy daemon trace/stdout, workload JSONL and nested sampler status/command records. Its schema keeps unknown fields null, records rounded byte estimates only in evidence, never substitutes wall timestamps for monotonic timestamps, and separates plan/no-op/completion/profile/copy outcomes. The synthetic fidelity checks and a temporary copy of the previous dual-process run both passed; the preserved previous run correctly yields two workload final passes and zero positive migration completions.
