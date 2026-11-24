use std::{
    collections::{BTreeSet, HashMap, HashSet},
    io::{IoSlice, IoSliceMut},
    sync::{Arc, Mutex},
    future::Future,
    panic::AssertUnwindSafe,
};

use itertools::Itertools;
use futures::FutureExt;
use nixie_common::{
    GlobalDeviceId, MigrationArgs, MigrationResponse, ProcessLocalDeviceId, general::pretty_size,
    rpc::SidecarClient, shm::PhysicalMemoryHandleId,
};
use tokio::{
    sync::{mpsc, watch},
    task::JoinSet,
};

use crate::{
    error::HybridBufferError,
    runtime::{
        daemon_server::DeviceOrdinalMapping,
        migration::{
            BufferLocation, DataManagerHandle, ShmBufferRequest,
            channel::{
                InDataReadyRx, InDataReadyTx, OutDataReadyRx, OutDataReadyTx, RequestForSpaceRx,
                ShmCoordinator, ShmRequestRxResp, create_data_ready_channel,
                create_request_for_space_channel,
            },
            hostmem_buffer::HostMemBufferManager,
            shm_buffer::ShmBlock,
            storage_buffer::StorageBufferManager,
        },
    },
};

use super::{AllocationCount, BufferId, ShmBufferManager};


struct MigrationAudit {
    cycle_id: u64,
    errors: Mutex<Vec<String>>,
    cancellation: Mutex<Option<watch::Sender<bool>>>,
    workers: std::sync::atomic::AtomicUsize,
    worker_changed: tokio::sync::Notify,
}

static NEXT_MIGRATION_CYCLE_ID: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(1);

impl Default for MigrationAudit {
    fn default() -> Self {
        Self {
            cycle_id: NEXT_MIGRATION_CYCLE_ID.fetch_add(1, std::sync::atomic::Ordering::Relaxed),
            errors: Mutex::new(Vec::new()), cancellation: Mutex::new(None),
            workers: std::sync::atomic::AtomicUsize::new(0), worker_changed: tokio::sync::Notify::new(),
        }
    }
}

pub(super) fn current_migration_cycle_id() -> Option<u64> {
    MIGRATION_AUDIT.try_with(|audit| audit.cycle_id).ok()
}

impl MigrationAudit {
    fn fail(&self, error: String) {
        let mut errors = self.errors.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        let first = errors.is_empty();
        if errors.len() < 32 { errors.push(error); }
        drop(errors);
        if first {
            if let Some(cancel) = self.cancellation.lock().unwrap_or_else(|poisoned| poisoned.into_inner()).as_ref() {
                let _ = cancel.send(false);
            }
        }
    }

    async fn drain(&self) {
        loop {
            let changed = self.worker_changed.notified();
            if self.workers.load(std::sync::atomic::Ordering::SeqCst) == 0 { return; }
            changed.await;
        }
    }
}

struct MigrationWorkerGuard(Option<Arc<MigrationAudit>>);
impl MigrationWorkerGuard {
    fn new() -> Self {
        let audit = MIGRATION_AUDIT.try_with(Arc::clone).ok();
        if let Some(audit) = &audit { audit.workers.fetch_add(1, std::sync::atomic::Ordering::SeqCst); }
        Self(audit)
    }
}
impl Drop for MigrationWorkerGuard {
    fn drop(&mut self) {
        if let Some(audit) = &self.0 {
            audit.workers.fetch_sub(1, std::sync::atomic::Ordering::SeqCst);
            audit.worker_changed.notify_waiters();
        }
    }
}

tokio::task_local! { static MIGRATION_AUDIT: Arc<MigrationAudit>; }

fn migration_failure(error: impl Into<String>) {
    let error = error.into();
    let _ = MIGRATION_AUDIT.try_with(|audit| audit.fail(error));
}

async fn migration_scope<F: Future>(future: F) -> F::Output {
    let audit = MIGRATION_AUDIT.try_with(Arc::clone).ok();
    let checked = async move {
        match AssertUnwindSafe(future).catch_unwind().await {
            Ok(value) => value,
            Err(payload) => {
                migration_failure("migration worker panicked");
                std::panic::resume_unwind(payload)
            }
        }
    };
    match audit {
        Some(audit) => MIGRATION_AUDIT.scope(audit, checked).await,
        None => checked.await,
    }
}

fn migration_spawn<F>(future: F) -> tokio::task::JoinHandle<F::Output>
where F: Future + Send + 'static, F::Output: Send + 'static {
    let audit = MIGRATION_AUDIT.try_with(Arc::clone).ok();
    let guard = MigrationWorkerGuard::new();
    tokio::spawn(async move {
        let _guard = guard;
        match audit {
            Some(audit) => MIGRATION_AUDIT.scope(audit, migration_scope(future)).await,
            None => migration_scope(future).await,
        }
    })
}

fn migration_spawn_blocking<F, T>(function: F) -> tokio::task::JoinHandle<T>
where F: FnOnce() -> T + Send + 'static, T: Send + 'static {
    let guard = MigrationWorkerGuard::new();
    tokio::task::spawn_blocking(move || {
        let _guard = guard;
        match std::panic::catch_unwind(AssertUnwindSafe(function)) {
            Ok(value) => value,
            Err(payload) => {
                if let Some(audit) = &_guard.0 { audit.fail("blocking migration copy worker panicked".into()); }
                std::panic::resume_unwind(payload)
            }
        }
    })
}


/// An RPC deadline or an unsuccessful CUDA drain does not establish that DMA
/// stopped. Keep the reservation and this worker alive until process death;
/// cancellation/deadline must not release these bytes for another transfer.
async fn wait_for_uncertain_transfer_exit(pid: i32, reason: &str) {
    migration_failure(format!("unconfirmed DMA quiescence for pid {}: {}", pid, reason));
    tracing::error!("Migration keeps SHM pinned until OS confirms pid {} exited: {}", pid, reason);
    while nixie_common::general::process_is_alive(pid) {
        tokio::time::sleep(std::time::Duration::from_millis(25)).await;
    }
}

fn response_is_quiescent_failure(response: &MigrationResponse) -> bool {
    matches!(response, MigrationResponse::Failure { quiescent: true, .. })
}

#[derive(Debug, Clone, Copy)]
struct ProcessExitProof { pid: i32, observed_ns: Option<u64> }

fn observed_process_exit(pid: i32) -> Option<ProcessExitProof> {
    (!nixie_common::general::process_is_alive(pid)).then(|| ProcessExitProof {
        pid, observed_ns: migration_monotonic_ns(),
    })
}

async fn wait_for_process_exit(pid: i32, timeout: std::time::Duration) -> Option<ProcessExitProof> {
    let deadline = tokio::time::Instant::now() + timeout;
    loop {
        if let Some(proof) = observed_process_exit(pid) { return Some(proof); }
        if tokio::time::Instant::now() >= deadline { return None; }
        tokio::time::sleep(std::time::Duration::from_millis(10)).await;
    }
}

/// Only a typed failed RPC may become an exited-owner cancellation. A bad
/// Success/AlreadyFreed identity is always a protocol failure, even after exit.
async fn failed_response_exit(
    buffer: &BufferId, response: &MigrationResponse, timeout: std::time::Duration,
) -> Option<ProcessExitProof> {
    let MigrationResponse::Failure { reason, quiescent } = response else { return None; };
    if std::env::var("NIXIE_EVENT_TRACE").as_deref() == Ok("1") {
        tracing::debug!("NIXIE_EVENT {}", serde_json::json!({
            "event_type":"migration_response_failure", "pid":buffer.pid,
            "device":buffer.device_id.0, "allocation_id":format!("{}<{}>",buffer.block_id.idx,buffer.block_id.alloc_generation),
            "planned_bytes":buffer.size, "reason":reason, "quiescent":quiescent,
            "migration_cycle_id":current_migration_cycle_id(), "monotonic_ns":migration_monotonic_ns(),
            "policy":"typed_failure_requires_os_death", "copy_success":false,
        }));
    }
    wait_for_process_exit(buffer.pid, timeout).await
}

#[derive(Debug, Clone, Copy)]
enum GpuSpaceReason { Copied, AlreadyFreed, ProcessExited }

#[derive(Debug)]
struct GpuSpaceToken { buffer: BufferId, reason: GpuSpaceReason }

fn send_gpu_space_token(
    sender: &mpsc::UnboundedSender<GpuSpaceToken>, buffer: &BufferId, reason: GpuSpaceReason,
) {
    if std::env::var("NIXIE_EVENT_TRACE").as_deref() == Ok("1") {
        tracing::debug!("NIXIE_EVENT {}", serde_json::json!({
            "event_type":"gpu_space_token", "pid":buffer.pid, "device":buffer.device_id.0,
            "allocation_id":format!("{}<{}>",buffer.block_id.idx,buffer.block_id.alloc_generation),
            "released_bytes":buffer.size, "reason":format!("{:?}",reason),
            "copy_success":matches!(reason,GpuSpaceReason::Copied),
            "migration_cycle_id":current_migration_cycle_id(), "monotonic_ns":migration_monotonic_ns(),
        }));
    }
    let _ = sender.send(GpuSpaceToken { buffer:buffer.clone(), reason });
}

fn record_exited_transfer(
    buffer: &BufferId, proof: ProcessExitProof, source: &str, destination: &str,
    started: Option<u64>, rpc_submitted: bool, reason: &str,
) {
    assert_eq!(proof.pid, buffer.pid);
    if std::env::var("NIXIE_EVENT_TRACE").as_deref() == Ok("1") {
        tracing::debug!("NIXIE_EVENT {}", serde_json::json!({
            "event_type":"migration_process_exit_cancelled", "pid":buffer.pid,
            "device":buffer.device_id.0, "allocation_id":format!("{}<{}>",buffer.block_id.idx,buffer.block_id.alloc_generation),
            "planned_bytes":buffer.size, "source":source, "destination":destination,
            "os_confirmed_dead":true, "os_death_observed_ns":proof.observed_ns,
            "rpc_submitted":rpc_submitted, "reason":reason, "copy_success":false,
            "data_ready":false, "migration_cycle_id":current_migration_cycle_id(),
            "monotonic_ns":migration_monotonic_ns(),
        }));
    }
    migration_event("cancelled",buffer,source,destination,started,Some(0),Some(false),Some(reason));
}

fn response_matches(buffer: &BufferId, device: ProcessLocalDeviceId, response: &MigrationResponse) -> bool {
    match response {
        MigrationResponse::Failure { .. } => false,
        MigrationResponse::Success { handle_idx, device: actual, size }
        | MigrationResponse::AlreadyFreed { handle_idx, device: actual, size } =>
            *handle_idx == buffer.block_id && *actual == device && *size == buffer.size as u64,
    }
}

// Opt-in observation only. CLOCK_MONOTONIC shares the Linux clock domain
// used by Python time.monotonic_ns; wall timestamps remain separate.
fn migration_monotonic_ns() -> Option<u64> {
    let mut value = nix::libc::timespec { tv_sec: 0, tv_nsec: 0 };
    let result = unsafe { nix::libc::clock_gettime(nix::libc::CLOCK_MONOTONIC, &mut value) };
    (result == 0).then_some(value.tv_sec as u64 * 1_000_000_000 + value.tv_nsec as u64)
}

#[allow(clippy::too_many_arguments)]
fn migration_event(
    phase: &str, buffer: &BufferId, source: &str, destination: &str,
    started: Option<u64>, bytes: Option<u64>, success: Option<bool>, error: Option<&str>,
) -> Option<u64> {
    if std::env::var("NIXIE_EVENT_TRACE").as_deref() != Ok("1") { return None; }
    let monotonic = migration_monotonic_ns();
    let timestamp = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)
        .ok().and_then(|value| u64::try_from(value.as_nanos()).ok());
    let duration = started.zip(monotonic).map(|(start, end)| end.saturating_sub(start));
    let event = serde_json::json!({
        "event_type": format!("migration_{}", phase), "timestamp_ns": timestamp,
        "monotonic_ns": monotonic, "pid": buffer.pid, "device": buffer.device_id.0,
        "allocation_id": format!("{}<{}>", buffer.block_id.idx, buffer.block_id.alloc_generation),
        "bytes": bytes, "planned_bytes": buffer.size, "source": source,
        "destination": destination, "duration_ns": duration, "success": success, "error": error,
        "migration_cycle_id": current_migration_cycle_id(),
        "experiment_mode": if std::env::var("NIXIE_DIAGNOSTIC_EVICTION").as_deref() == Ok("1")
            { "DIAGNOSTIC_FORCED_ENABLED" }
            else if nixie_common::experimental_residency_budget().is_some() { "RESIDENCY_BUDGET_PROTOTYPE" }
            else { "standard" },
    });
    tracing::debug!("NIXIE_EVENT {}", event);
    monotonic
}

macro_rules! warn_on_send_error {
    ($res:expr) => {
        if let Err(_) = $res {
            migration_failure(format!("Migration readiness channel send failed: {}", stringify!($res)));
            tracing::warn!("Failed to send on channel: {}", stringify!($res));
        }
    };
}

#[derive(Debug, Clone)]
pub struct MigrationSpecEntry {
    pub size: u32,
    pub handle_idx: PhysicalMemoryHandleId,
    // When ready is true, the buffer should be on GPU or in shm.
    pub ready_for_pcie_xfer: bool,
}

impl MigrationSpecEntry {
    pub fn to_buffer_id(&self, pid: i32, device_id: GlobalDeviceId) -> BufferId {
        BufferId {
            pid,
            device_id,
            block_id: self.handle_idx,
            size: self.size,
        }
    }
}

pub struct MigrationSpec {
    pub device_map: HashMap<GlobalDeviceId, Vec<MigrationSpecEntry>>,
}

pub struct DataMigrationTask<Client, Handle> {
    // movement involving client processes
    pub(super) out_from_gpu: Vec<(i32, MigrationSpec, Client, Arc<DeviceOrdinalMapping>)>,
    pub(super) into_gpu: Option<(i32, MigrationSpec, Client, Arc<DeviceOrdinalMapping>)>,

    // reorganization of buffers within daemon
    pub(super) storage_to_shm: Vec<BufferId>,
    pub(super) hostmem_to_shm: Vec<BufferId>,
    pub(super) shm_to_backend: HashMap<BufferId, BufferLocation>,
    pub(super) storage_to_hostmem: Vec<BufferId>,
    pub(super) hostmem_to_storage: Vec<BufferId>,

    pub(super) data_manager: Handle,
}

impl<Client, Handle> DataMigrationTask<Client, Handle> {
    #[allow(clippy::too_many_arguments)]
    pub fn new(
        out_from_gpu: Vec<(i32, MigrationSpec, Client, Arc<DeviceOrdinalMapping>)>,
        into_gpu: Option<(i32, MigrationSpec, Client, Arc<DeviceOrdinalMapping>)>,
        storage_to_shm: Vec<BufferId>,
        host_mem_to_shm: Vec<BufferId>,
        shm_to_backend: HashMap<BufferId, BufferLocation>,
        storage_to_hostmem: Vec<BufferId>,
        hostmem_to_storage: Vec<BufferId>,
        data_manager: Handle,
    ) -> Self {
        Self {
            out_from_gpu,
            into_gpu,
            storage_to_shm,
            hostmem_to_shm: host_mem_to_shm,
            shm_to_backend,
            storage_to_hostmem,
            hostmem_to_storage,
            data_manager,
        }
    }

    /// A present incoming specification can still contain no handles at all.
    /// Such a task needs no channels or workers and must complete immediately.
    fn has_work(&self) -> bool {
        self.out_from_gpu.iter().any(|(_, spec, _, _)| spec.device_map.values().any(|entries| !entries.is_empty()))
            || self.into_gpu.as_ref().is_some_and(|(_, spec, _, _)| spec.device_map.values().any(|entries| !entries.is_empty()))
            || !self.storage_to_shm.is_empty()
            || !self.hostmem_to_shm.is_empty()
            || !self.shm_to_backend.is_empty()
            || !self.storage_to_hostmem.is_empty()
            || !self.hostmem_to_storage.is_empty()
    }

    pub fn json_summary(&self) -> String {
        let into_gpu_size = self
            .into_gpu
            .as_ref()
            .map(|into_gpu| {
                into_gpu
                    .1
                    .device_map
                    .values()
                    .flatten()
                    .map(|e| e.size as u64)
                    .sum::<u64>()
            })
            .unwrap_or_default();
        let into_gpu_chunk_count = self
            .into_gpu
            .as_ref()
            .map(|into_gpu| into_gpu.1.device_map.values().flatten().count())
            .unwrap_or_default();
        let income_pid_str = self
            .into_gpu
            .as_ref()
            .map(|(pid, _, _, _)| format!("{}", *pid))
            .unwrap_or("N/A".to_string());
        // size per pid
        let out_from_gpu_size = self
            .out_from_gpu
            .iter()
            .map(|(pid, specs, _, _)| {
                (
                    format!("{}", pid),
                    format!(
                        "{}({})",
                        pretty_size(
                            specs
                                .device_map
                                .values()
                                .flatten()
                                .map(|e| e.size as u64)
                                .sum::<u64>(),
                        ),
                        specs.device_map.values().flatten().count()
                    ),
                )
            })
            .collect::<HashMap<_, _>>();
        let mut data = HashMap::new();
        if self.into_gpu.is_some() {
            data.insert(
                "shm -> gpu",
                HashMap::from([(
                    income_pid_str.clone(),
                    format!("{}({})", pretty_size(into_gpu_size), into_gpu_chunk_count),
                )]),
            );
        }
        if !self.out_from_gpu.is_empty() {
            data.insert("gpu -> shm", out_from_gpu_size);
        }
        if !self.hostmem_to_shm.is_empty() {
            let hostmem_to_shm_mapping = self
                .hostmem_to_shm
                .iter()
                .map(|b| (format!("{}", b.pid), b.size))
                .into_group_map()
                .into_iter()
                .map(|(pid, sizes)| {
                    (
                        pid,
                        pretty_size(sizes.iter().map(|x| *x as u64).sum::<u64>()),
                    )
                })
                .collect::<HashMap<_, _>>();
            data.insert("hostmem -> shm", hostmem_to_shm_mapping);
        }
        if !self.storage_to_shm.is_empty() {
            let storage_to_shm_mapping = self
                .storage_to_shm
                .iter()
                .map(|b| (format!("{}", b.pid), b.size))
                .into_group_map()
                .into_iter()
                .map(|(pid, sizes)| {
                    (
                        pid,
                        pretty_size(sizes.iter().map(|x| *x as u64).sum::<u64>()),
                    )
                })
                .collect::<HashMap<_, _>>();
            data.insert("storage -> shm", storage_to_shm_mapping);
        }
        if !self.shm_to_backend.is_empty() {
            let shm_to_backend_mapping = self
                .shm_to_backend
                .keys()
                .map(|b| (format!("{}", b.pid), b.size))
                .into_group_map()
                .into_iter()
                .map(|(pid, sizes)| {
                    (
                        pid,
                        pretty_size(sizes.iter().map(|x| *x as u64).sum::<u64>()),
                    )
                })
                .collect::<HashMap<_, _>>();
            data.insert("shm -> backend", shm_to_backend_mapping);
        }
        if !self.storage_to_hostmem.is_empty() {
            let storage_to_hostmem_mapping = self
                .storage_to_hostmem
                .iter()
                .map(|b| (format!("{}", b.pid), b.size))
                .into_group_map()
                .into_iter()
                .map(|(pid, sizes)| {
                    (
                        pid,
                        pretty_size(sizes.iter().map(|x| *x as u64).sum::<u64>()),
                    )
                })
                .collect::<HashMap<_, _>>();
            data.insert("storage -> hostmem", storage_to_hostmem_mapping);
        }
        if !self.hostmem_to_storage.is_empty() {
            let hostmem_to_storage_mapping = self
                .hostmem_to_storage
                .iter()
                .map(|b| (format!("{}", b.pid), b.size))
                .into_group_map()
                .into_iter()
                .map(|(pid, sizes)| {
                    (
                        pid,
                        pretty_size(sizes.iter().map(|x| *x as u64).sum::<u64>()),
                    )
                })
                .collect::<HashMap<_, _>>();
            data.insert("hostmem -> storage", hostmem_to_storage_mapping);
        }
        serde_json::to_string(&data).unwrap_or_default()
    }
}

impl DataMigrationTask<SidecarClient, DataManagerHandle> {
    pub fn get_out_from_gpu(
        &self,
    ) -> &[(i32, MigrationSpec, SidecarClient, Arc<DeviceOrdinalMapping>)] {
        &self.out_from_gpu
    }

    pub async fn run(self) {
        if let Err(error) = self.run_checked().await {
            tracing::error!("Migration task failed: {}", error);
        }
    }

    /// A successful result means all workers drained without an unresolved
    /// failure. OS-dead-owner cancellations remain failed/no-copy operations.
    pub async fn run_checked(self) -> Result<(), String> {
        self.run_checked_tagged(None).await.map(|_|())
    }

    pub async fn run_bounded(self, operation_id: &str) -> Result<u64,String> {
        self.run_checked_tagged(Some(operation_id)).await
    }

    async fn run_checked_tagged(self, operation_id: Option<&str>) -> Result<u64,String> {
        let audit = Arc::new(MigrationAudit::default());
        if let Some(operation_id)=operation_id {
            tracing::debug!("NIXIE_EVENT {}",serde_json::json!({"event_type":"bounded_migration_cycle","phase":"begin",
                "operation_id":operation_id,"migration_cycle_id":audit.cycle_id,"monotonic_ns":migration_monotonic_ns()}));
        }
        let timer_audit = audit.clone();
        let deadline = tokio::spawn(async move {
            tokio::time::sleep(std::time::Duration::from_secs(30)).await;
            timer_audit.fail("migration exceeded the 30 second deadline; cancelling and draining workers".into());
        });
        let outcome = MIGRATION_AUDIT.scope(audit.clone(), AssertUnwindSafe(self.run_inner()).catch_unwind()).await;
        if outcome.is_err() { audit.fail("migration coordinator panicked".into()); }
        deadline.abort();
        let _ = deadline.await;
        // Do not release the scheduler to another migration while a detached
        // child or an uncancellable blocking copy can still touch its SHM.
        audit.drain().await;
        if std::env::var("NIXIE_EVENT_TRACE").as_deref() == Ok("1") {
            tracing::debug!("NIXIE_EVENT {}",serde_json::json!({
                "event_type":"migration_workers_drained", "migration_cycle_id":audit.cycle_id,
                "active_workers":audit.workers.load(std::sync::atomic::Ordering::SeqCst),
                "monotonic_ns":migration_monotonic_ns(),
            }));
        }
        let errors = audit.errors.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        if let Some(operation_id)=operation_id {
            tracing::debug!("NIXIE_EVENT {}",serde_json::json!({"event_type":"bounded_migration_cycle","phase":"end",
                "operation_id":operation_id,"migration_cycle_id":audit.cycle_id,"success":errors.is_empty(),
                "monotonic_ns":migration_monotonic_ns()}));
        }
        if errors.is_empty() { Ok(audit.cycle_id) } else { Err(errors.join("; ")) }
    }

    async fn run_inner(mut self) {
        // Mitigation for an observed zero-plan wait: do not create workers or
        // channel lifetimes when there is no data in any direction.
        if !self.has_work() {
            tracing::debug!("No migration needed");
            return;
        }
        // Reserving D2H space publishes an incomplete entry in SHM. Those
        // entries must never be mistaken for old, already resident SHM data,
        // even if the producer finishes before the backend worker starts.
        let expected_d2h = self.out_from_gpu.iter().flat_map(|(pid, spec, _, _)| {
            spec.device_map.iter().flat_map(move |(device, entries)| entries.iter().map(move |entry| BufferId {
                pid: *pid, device_id: *device, block_id: entry.handle_idx, size: entry.size,
            }))
        }).collect::<HashSet<_>>();
        let mut largest_transfer_size = [
            self.hostmem_to_shm
                .iter()
                .map(|b| b.size as u64)
                .sum::<u64>(),
            self.storage_to_shm
                .iter()
                .map(|b| b.size as u64)
                .sum::<u64>(),
            self.shm_to_backend
                .keys()
                .map(|b| b.size as u64)
                .sum::<u64>(),
            self.storage_to_hostmem
                .iter()
                .map(|b| b.size as u64)
                .sum::<u64>(),
            self.hostmem_to_storage
                .iter()
                .map(|b| b.size as u64)
                .sum::<u64>(),
        ]
        .into_iter()
        .max()
        .unwrap_or(0);

        // TODO: support cancellation
        #[allow(unused_variables)]
        let (cancel_tx, cancel_rx) = watch::channel(true);
        let _ = MIGRATION_AUDIT.try_with(|audit| {
            *audit.cancellation.lock().unwrap_or_else(|poisoned| poisoned.into_inner()) = Some(cancel_tx.clone());
        });

        // clustering by global device ID
        #[allow(clippy::type_complexity)]
        let mut src_per_device: HashMap<
            GlobalDeviceId,
            Vec<(
                i32,
                ProcessLocalDeviceId,
                SidecarClient,
                Vec<MigrationSpecEntry>,
            )>,
        > = HashMap::new();
        for (pid, spec, rpc_client, mapping) in self.out_from_gpu {
            for (device_id, entries) in spec.device_map {
                largest_transfer_size =
                    largest_transfer_size.max(entries.iter().map(|e| e.size as u64).sum::<u64>());
                src_per_device.entry(device_id).or_insert(Vec::new()).push((
                    pid,
                    mapping
                        .real_to_visible(device_id)
                        .unwrap_or_else(|| todo!("Handle missing device mapping")),
                    rpc_client.clone(),
                    entries,
                ));
            }
        }

        let (in_tx, device_junction, out_rx) = {
            let incoming_dev_map = self
                .into_gpu
                .as_ref()
                .map(|(_, spec, _, _)| spec.device_map.clone())
                .unwrap_or_default();
            create_data_ready_channel(
                src_per_device
                    .keys()
                    .chain(incoming_dev_map.keys())
                    .cloned()
                    .collect::<BTreeSet<_>>()
                    .into_iter(),
                self.shm_to_backend.clone(),
            )
        };
        let (req_shm_tx, req_shm_rx) = create_request_for_space_channel();
        let mut task_handles = Vec::new();
        let shm_coor = Arc::new(ShmCoordinator::new(
            self.data_manager.shm.clone(),
            req_shm_tx,
        ));
        for (device, (in_rx, out_tx)) in device_junction {
            let src_list = src_per_device.remove(&device).unwrap_or_default();
            let shm_coor = shm_coor.clone();
            let into_gpu = self.into_gpu.as_mut().map(|into_gpu| {
                let dst_entries = into_gpu.1.device_map.remove(&device).unwrap_or_default();
                // Run migration for each device
                let rpc_client = into_gpu.2.clone();
                let device_id = into_gpu
                    .3
                    .real_to_visible(device)
                    .unwrap_or_else(|| todo!("Handle missing device mapping"));
                largest_transfer_size = largest_transfer_size
                    .max(dst_entries.iter().map(|e| e.size as u64).sum::<u64>());
                (into_gpu.0, device_id, rpc_client, dst_entries)
            });
            let cancel_rx = cancel_rx.clone();

            task_handles.push(migration_spawn(async move {
                Self::run_for_device(
                    device, src_list, into_gpu, shm_coor, in_rx, out_tx, cancel_rx,
                )
                .await;
            }));
        }
        // interact with host mem and storage
        if !self.hostmem_to_shm.is_empty() {
            task_handles.push({
                let shm_coor = shm_coor.clone();
                let hostmem_buffer_mgr = self.data_manager.hostmem.clone();
                let in_tx = in_tx.clone();
                let cancel_rx = cancel_rx.clone();
                migration_spawn(async move {
                    backend_to_shm_transfer(
                        self.hostmem_to_shm,
                        in_tx,
                        shm_coor,
                        BackendManager::HostMem(hostmem_buffer_mgr),
                        cancel_rx,
                    )
                    .await
                })
            });
        }

        if !self.storage_to_shm.is_empty() {
            task_handles.push({
                let shm_coor = shm_coor.clone();
                let storage_buffer_mgr = self.data_manager.storage.clone();
                let in_tx = in_tx.clone();
                let cancel_rx = cancel_rx.clone();
                migration_spawn(async move {
                    backend_to_shm_transfer(
                        self.storage_to_shm,
                        in_tx,
                        shm_coor,
                        BackendManager::Storage(storage_buffer_mgr),
                        cancel_rx,
                    )
                    .await
                })
            });
        }

        // should always be enabled for spill over
        task_handles.push({
            let hostmem_buffer_mgr = self.data_manager.hostmem.clone();
            let storage_buffer_mgr = self.data_manager.storage.clone();
            let cancel_rx = cancel_rx.clone();
            migration_spawn(async move {
                shm_to_backend_transfer(
                    self.into_gpu
                        .as_ref()
                        .map(|(pid, _, _, _)| *pid)
                        .into_iter()
                        .collect(),
                    self.shm_to_backend,
                    expected_d2h,
                    out_rx,
                    self.data_manager.shm.clone(),
                    hostmem_buffer_mgr,
                    storage_buffer_mgr,
                    req_shm_rx,
                    cancel_rx,
                )
                .await
            })
        });

        if !self.hostmem_to_storage.is_empty() {
            task_handles.push({
                let hostmem_buffer_mgr = self.data_manager.hostmem.clone();
                let storage_buffer_mgr = self.data_manager.storage.clone();
                let cancel_rx = cancel_rx.clone();
                migration_spawn(async move {
                    hostmem_to_storage_transfer(
                        self.hostmem_to_storage,
                        hostmem_buffer_mgr,
                        storage_buffer_mgr,
                        cancel_rx,
                    )
                    .await
                })
            });
        }

        if !self.storage_to_hostmem.is_empty() {
            task_handles.push({
                let hostmem_buffer_mgr = self.data_manager.hostmem.clone();
                let storage_buffer_mgr = self.data_manager.storage.clone();
                let cancel_rx = cancel_rx.clone();
                migration_spawn(async move {
                    storage_to_hostmem_transfer(
                        self.storage_to_hostmem,
                        hostmem_buffer_mgr,
                        storage_buffer_mgr,
                        cancel_rx,
                    )
                    .await
                })
            });
        }
        drop(in_tx);
        drop(shm_coor);

        let ts_start = std::time::Instant::now();
        // Wait for all tasks to complete
        let worker_results = futures::future::join_all(task_handles).await;
        for result in worker_results {
            if let Err(error) = result {
                migration_failure(format!("Migration worker failed: {}", error));
                tracing::error!("Migration worker failed: {}", error);
            }
        }
        let elapsed = ts_start.elapsed();
        if largest_transfer_size > 0 {
            tracing::debug!(
                "Data migration completed in {:.3}s, largest transfer size = {}, speed = {:.3} GB/s",
                elapsed.as_secs_f64(),
                pretty_size(largest_transfer_size),
                (largest_transfer_size as f64 / elapsed.as_secs_f64() / 1e9) // We use 1000^3 for GB, is consistent with nvbandwidth
            );
        } else {
            tracing::debug!("No migration needed");
        }
    }

    #[allow(clippy::too_many_arguments)]
    async fn run_for_device(
        global_id: GlobalDeviceId,
        out_from_gpu: Vec<(
            i32,
            ProcessLocalDeviceId,
            SidecarClient,
            Vec<MigrationSpecEntry>,
        )>,
        into_gpu: Option<(
            i32,
            ProcessLocalDeviceId,
            SidecarClient,
            Vec<MigrationSpecEntry>,
        )>,
        shm_coor: Arc<ShmCoordinator>,
        in_data_ready_rx: InDataReadyRx,
        out_data_ready_tx: OutDataReadyTx,
        cancel_rx: watch::Receiver<bool>,
    ) {
        let (transfer_token_tx, transfer_token_rx) =
            tokio::sync::mpsc::unbounded_channel::<GpuSpaceToken>();
        // H2D direction
        let h2d_handle = into_gpu.map(|into_gpu| {
            migration_spawn(host_to_device_transfer(
                global_id,
                into_gpu,
                shm_coor.shm_buffer_manager(),
                transfer_token_rx,
                in_data_ready_rx,
                cancel_rx.clone(),
            ))
        });
        // D2H direction
        device_to_host_transfer(
            global_id,
            out_from_gpu,
            shm_coor,
            transfer_token_tx,
            out_data_ready_tx,
            cancel_rx,
        )
        .await;
        if let Some(h2d_handle) = h2d_handle {
            if let Err(error) = h2d_handle.await {
                migration_failure(format!("H2D worker failed: {}", error));
                tracing::error!("H2D worker failed: {}", error);
            }
        }
    }
}

macro_rules! with_cancel_rx_async {
    ($cancel_rx:expr, $body:expr) => {{
        if !*$cancel_rx.borrow() {
            migration_failure("migration cancelled before operation started");
            return;
        }
        tokio::select! {
            _ = $cancel_rx.changed() => {
                migration_failure("migration cancelled before all operations completed");
                tracing::info!("Cancellation received; aborting migration task");
                return;
            }
            res = $body => {
                res
            }
        }
    }};
}

macro_rules! check_cancellation {
    ($cancel_rx:expr) => {
        if !*$cancel_rx.borrow() || $cancel_rx.has_changed().is_ok_and(|v| v) {
            migration_failure("migration cancelled before all operations completed");
            return;
        }
    };
}

async fn device_to_host_transfer(
    global_id: GlobalDeviceId,
    out_from_gpu: Vec<(
        i32,
        ProcessLocalDeviceId,
        SidecarClient,
        Vec<MigrationSpecEntry>,
    )>,
    shm_coor: Arc<ShmCoordinator>,
    gpu_mem_token_tx: mpsc::UnboundedSender<GpuSpaceToken>,
    out_data_ready_tx: OutDataReadyTx,
    mut cancel_rx: watch::Receiver<bool>,
) {
    let total = out_from_gpu
        .iter()
        .map(|(_, _, _, entries)| entries.len())
        .sum::<usize>();

    #[allow(unused_variables, unused_mut)]
    let mut profiling_vec: Vec<(u32, u128, u128)> = Vec::with_capacity(512);
    #[allow(unused_variables, unused_mut)]
    let mut last_time = std::time::Instant::now();

    let mut processed_buffers = HashSet::new();
    for (out_from_gpu_pid, device, rpc_client, out_from_gpu_entries) in out_from_gpu {
        let mut exited = observed_process_exit(out_from_gpu_pid);
        // Migrate each entry
        for out_from_gpu_entry in out_from_gpu_entries {
            check_cancellation!(cancel_rx);
            let src_buffer_id = BufferId {
                pid: out_from_gpu_pid,
                device_id: global_id,
                block_id: out_from_gpu_entry.handle_idx,
                size: out_from_gpu_entry.size,
            };
            if !processed_buffers.insert((src_buffer_id.pid,src_buffer_id.device_id,src_buffer_id.block_id)) {
                migration_failure(format!("Duplicate D2H plan entry: {:?}",src_buffer_id)); return;
            }
            exited = exited.or_else(|| observed_process_exit(out_from_gpu_pid));
            if let Some(proof) = exited {
                record_exited_transfer(&src_buffer_id,proof,"gpu","shm",None,false,
                    "OS-dead owner: D2H not submitted");
                send_gpu_space_token(&gpu_mem_token_tx,&src_buffer_id,GpuSpaceReason::ProcessExited);
                out_data_ready_tx.cancel(src_buffer_id);
                continue;
            }
            let guard = with_cancel_rx_async!(cancel_rx, shm_coor.reserve_from_gpu(&src_buffer_id));
            // Reserving SHM can wait for another copy; recheck liveness before
            // issuing CUDA work after that wait.
            if let Some(proof) = observed_process_exit(out_from_gpu_pid) {
                exited = Some(proof);
                record_exited_transfer(&src_buffer_id,proof,"gpu","shm",None,false,
                    "Owner exited while reserving SHM: D2H not submitted");
                drop(guard);
                if let Err(error) = shm_coor.shm_buffer_manager().release(&src_buffer_id) {
                    migration_failure(format!("Failed to release unsubmitted D2H reservation: {:?}",error));
                    return;
                }
                send_gpu_space_token(&gpu_mem_token_tx,&src_buffer_id,GpuSpaceReason::ProcessExited);
                out_data_ready_tx.cancel(src_buffer_id);
                continue;
            }

            let args = MigrationArgs {
                host_buffer_offset: guard.blocks().iter().map(|b| b.offset.0).collect(),
                size: guard.blocks().iter().map(|b| b.data_size).collect(),
                device,
                handle_idx: out_from_gpu_entry.handle_idx,
                host_to_device: false,
            };

            #[allow(unused_variables)]
            let profiling_buf_size = src_buffer_id.size;

            // Send migration request to the source process
            let event_start = migration_event("start", &src_buffer_id, "gpu", "shm", None, None, None, None);
            match rpc_client.migrate(tarpc::context::current(), args).await {
                Ok(resp) => {
                    if !response_matches(&src_buffer_id, device, &resp) {
                        if let Some(proof) = failed_response_exit(&src_buffer_id,&resp,
                            std::time::Duration::from_millis(1200)).await {
                            // This incomplete reservation was never published,
                            // so no CPU reader may own it. OS death ends DMA;
                            // other completed reservations remain worker-owned.
                            exited = Some(proof);
                            record_exited_transfer(&src_buffer_id,proof,"gpu","shm",event_start,true,
                                "Failed D2H response cancelled after OS-confirmed owner exit");
                            drop(guard);
                            if let Err(error) = shm_coor.shm_buffer_manager().release(&src_buffer_id) {
                                migration_failure(format!("Failed to release exited D2H reservation: {:?}",error));
                                return;
                            }
                            send_gpu_space_token(&gpu_mem_token_tx,&src_buffer_id,GpuSpaceReason::ProcessExited);
                            out_data_ready_tx.cancel(src_buffer_id);
                            continue;
                        }
                        migration_event("end",&src_buffer_id,"gpu","shm",event_start,None,Some(false),
                            Some(&format!("{:?}",resp)));
                        migration_failure(format!("Invalid or failed D2H response for {:?}: {:?}", src_buffer_id, resp));
                        if !response_is_quiescent_failure(&resp) {
                            wait_for_uncertain_transfer_exit(out_from_gpu_pid, "failed or invalid D2H acknowledgement").await;
                        }
                        out_data_ready_tx.cancel(src_buffer_id.clone());
                        drop(guard);
                        let _ = shm_coor.shm_buffer_manager().release(&src_buffer_id);
                        continue;
                    }
                    if matches!(resp, MigrationResponse::AlreadyFreed { .. }) {
                        migration_event("cancelled", &src_buffer_id, "gpu", "shm", event_start,
                            None, None, Some("AlreadyFreed: no copy performed"));
                        send_gpu_space_token(&gpu_mem_token_tx,&src_buffer_id,GpuSpaceReason::AlreadyFreed);
                        out_data_ready_tx.cancel(src_buffer_id.clone());
                        drop(guard);
                        let _ = shm_coor.shm_buffer_manager().release(&src_buffer_id);
                        continue;
                    }
                    let (bytes, success, error) = match resp {
                        MigrationResponse::Success { size, .. } => (Some(size), Some(true), None),
                        MigrationResponse::AlreadyFreed { .. } => (None, Some(false), Some("AlreadyFreed")),
                        MigrationResponse::Failure { .. } => (None, Some(false), Some("Failure")),
                    };
                    migration_event("end", &src_buffer_id, "gpu", "shm", event_start, bytes, success, error);
                    // Only a validated successful D2H response publishes data.
                    // Ordinary guard Drop (including error/panic) stays incomplete.
                    guard.complete("gpu");
                    send_gpu_space_token(&gpu_mem_token_tx,&src_buffer_id,GpuSpaceReason::Copied);
                    let _ = out_data_ready_tx.send(src_buffer_id);
                }
                Err(error) => {
                    // Connection closure during normal CUDA/runtime exit is a
                    // cancellation only after the OS confirms process death.
                    if let Some(proof) = wait_for_process_exit(out_from_gpu_pid,
                        std::time::Duration::from_millis(1200)).await {
                        exited = Some(proof);
                        record_exited_transfer(&src_buffer_id,proof,"gpu","shm",event_start,true,
                            &format!("D2H transport error cancelled after OS-confirmed exit: {}",error));
                        drop(guard);
                        if let Err(error) = shm_coor.shm_buffer_manager().release(&src_buffer_id) {
                            migration_failure(format!("Failed to release exited D2H reservation: {:?}",error));
                            return;
                        }
                        send_gpu_space_token(&gpu_mem_token_tx,&src_buffer_id,GpuSpaceReason::ProcessExited);
                        out_data_ready_tx.cancel(src_buffer_id);
                        continue;
                    }
                    migration_event("end", &src_buffer_id, "gpu", "shm", event_start, None, Some(false), Some(&error.to_string()));
                    migration_failure(format!("D2H RPC failed for live source {}: {}", out_from_gpu_pid, error));
                    tracing::warn!("Failed to complete D2H migration RPC to live source process");
                    wait_for_uncertain_transfer_exit(out_from_gpu_pid, "D2H transport failure").await;
                    out_data_ready_tx.cancel(src_buffer_id.clone());
                    drop(guard);
                    let _ = shm_coor.shm_buffer_manager().release(&src_buffer_id);
                    continue;
                }
            }

            #[cfg(feature = "profiling")]
            {
                profiling_vec.push((
                    profiling_buf_size,
                    last_time.elapsed().as_micros(),
                    std::time::SystemTime::now()
                        .duration_since(std::time::UNIX_EPOCH)
                        .unwrap()
                        .as_micros(),
                ));
                last_time = std::time::Instant::now();
            }
        }
    }
    drop(gpu_mem_token_tx); // close the channel
    tracing::trace!("D2H migration processed {} planned buffers (including no-copy cancellations)", total);
    #[cfg(feature = "profiling")]
    tracing::trace!("!! D2H-Profile: {:?}", profiling_vec);
}

macro_rules! warn_no_buffer_id {
    ($res:expr) => {
        if let Err(buf_id) = $res {
            migration_failure(format!("Missing SHM buffer for H2D: {:?}", buf_id));
            tracing::warn!("Buffer ID {:?} not found in shm buffer manager", buf_id);
            return;
        }
    };
}

#[allow(unused_variables)]
async fn host_to_device_transfer(
    global_id: GlobalDeviceId,
    into_gpu: (
        i32,
        ProcessLocalDeviceId,
        SidecarClient,
        Vec<MigrationSpecEntry>,
    ),
    shm_buffer_mgr: Arc<ShmBufferManager>,
    mut gpu_mem_token_rx: mpsc::UnboundedReceiver<GpuSpaceToken>,
    mut data_available_rx: InDataReadyRx,
    mut cancel_rx: watch::Receiver<bool>,
) {
    let (dst_pid, dst_device, dst_rpc_client, dst_entries) = into_gpu;
    let (mut dst_entries, mut pending_dst_entries): (Vec<_>, HashSet<_>) =
        dst_entries.into_iter().rev().partition_map(|e| {
            if e.ready_for_pcie_xfer {
                itertools::Either::Left(e.to_buffer_id(dst_pid, global_id))
            } else {
                itertools::Either::Right(e.to_buffer_id(dst_pid, global_id))
            }
        });

    #[derive(Debug, Clone, Copy, PartialEq, Eq)]
    enum BufferSource {
        Ready,
        Pending,
    }

    let dst_count = dst_entries.len();
    let pending_count = pending_dst_entries.len();
    let mut accu_length = 0;
    let mut next_entry = dst_entries.pop().map(|i| (i, BufferSource::Ready));

    let mut dst_processed = 0;
    let mut pending_processed = 0;
    let mut token_not_enough = 0;
    let mut received_tokens = HashSet::new();

    #[allow(unused_variables, unused_mut)]
    let mut profiling_vec: Vec<(u32, u128, u128)> = Vec::with_capacity(512);
    #[allow(unused_variables, unused_mut)]
    let mut last_time = std::time::Instant::now();

    loop {
        check_cancellation!(cancel_rx);
        if next_entry.is_none() {
            // get next entry when dst_entries is depleted
            while next_entry.is_none()
                && !pending_dst_entries.is_empty()
                && let Some((buffer_id, _)) =
                    with_cancel_rx_async!(cancel_rx, data_available_rx.recv())
            {
                if pending_dst_entries.remove(&buffer_id) {
                    tracing::trace!(
                        "To H2D: {{\"pid\": {}, \"block_id\":,\"{}<{}>\"  \"size\": \"{}\"}}",
                        buffer_id.pid,
                        buffer_id.block_id.idx,
                        buffer_id.block_id.alloc_generation,
                        pretty_size(buffer_id.size)
                    );
                    next_entry = Some((buffer_id, BufferSource::Pending));
                } else {
                    migration_failure(format!("Unexpected H2D readiness for {:?}", buffer_id));
                    tracing::warn!("Received unexpected buffer ID to H2D: {:?}", buffer_id);
                }
            }
            if next_entry.is_none() {
                // no more entries to process
                tracing::trace!(
                    "H2D migration processed ({}+{})/({}+{}) buffers, including no-copy cancellations; token_not_enough = {}",
                    dst_processed,
                    pending_processed,
                    dst_count,
                    pending_count,
                    token_not_enough
                );
                if dst_processed != dst_count || pending_processed != pending_count {
                    if nixie_common::general::process_is_alive(dst_pid) {
                        migration_failure(format!("H2D incomplete for live destination {}", dst_pid));
                    }
                    tracing::warn!(
                        "H2D migration incomplete: moved ({}+{})/({}+{}) buffers; token_not_enough = {}",
                        dst_processed,
                        pending_processed,
                        dst_count,
                        pending_count,
                        token_not_enough
                    );
                }
                #[cfg(feature = "profiling")]
                tracing::trace!("!! H2D-Profile: {:?}", profiling_vec);
                return;
            }
        }

        let (buffer_id, buf_source) = next_entry.as_ref().unwrap();
        let buf_source = *buf_source;
        // get gpu tokens if we need
        if !gpu_mem_token_rx.is_closed()
            && let Some(d2h_resp) = with_cancel_rx_async!(cancel_rx, gpu_mem_token_rx.recv())
        {
            if d2h_resp.buffer.device_id != global_id || !received_tokens.insert((d2h_resp.buffer.pid,d2h_resp.buffer.device_id,d2h_resp.buffer.block_id)) {
                migration_failure(format!("Duplicate or wrong-device GPU space token: {:?}",d2h_resp)); return;
            }
            tracing::trace!("GPU space token {:?} for {:?}",d2h_resp.reason,d2h_resp.buffer);
            let resp_size = d2h_resp.buffer.size as u64;
            accu_length += resp_size;

            if accu_length >= buffer_id.size as u64 {
                accu_length -= buffer_id.size as u64;
            } else {
                // no enough vram; wait for more
                token_not_enough += 1;
                continue;
            }
        }
        #[allow(unused_variables)]
        let profiling_buf_size = buffer_id.size;
        warn_no_buffer_id!(
            host_to_device_transfer_inner(
                next_entry.take().unwrap().0,
                dst_device,
                &dst_rpc_client,
                &shm_buffer_mgr,
            )
            .await
        );

        #[cfg(feature = "profiling")]
        {
            profiling_vec.push((
                profiling_buf_size,
                last_time.elapsed().as_micros(),
                std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .unwrap()
                    .as_micros(),
            ));
            last_time = std::time::Instant::now();
        }

        match buf_source {
            BufferSource::Ready => dst_processed += 1,
            BufferSource::Pending => pending_processed += 1,
        }
        next_entry = dst_entries.pop().map(|i| (i, BufferSource::Ready));
    }
}

macro_rules! panic_on_error {
    ($expr:expr) => {
        match $expr {
            Ok(val) => val,
            Err(e) => {
                tracing::error!("Hybrid buffer operation failed: {:?}", e);
                panic!("Hybrid buffer operation failed: {:?}", e);
            }
        }
    };
}

async fn host_to_device_transfer_inner(
    buffer_id: BufferId,
    dst_device: ProcessLocalDeviceId,
    rpc_client: &SidecarClient,
    shm_buffer_mgr: &ShmBufferManager,
) -> Result<(), BufferId> {
    if let Some(proof) = observed_process_exit(buffer_id.pid) {
        record_exited_transfer(&buffer_id,proof,"shm","gpu",None,false,
            "OS-dead owner: H2D not submitted");
        // A backend producer may still own an incomplete reservation. Leave
        // those bytes to the drained-cycle process cleanup, never recycle here.
        if shm_buffer_mgr.find(|seen,_,incomplete| seen == &buffer_id
            && !incomplete.load(std::sync::atomic::Ordering::Acquire)).is_some() {
            shm_buffer_mgr.release(&buffer_id).map_err(|_| buffer_id.clone())?;
        }
        return Ok(());
    }
    let blocks = shm_buffer_mgr
        .get_completed_buffer(&buffer_id, "gpu")
        .ok_or_else(|| {
            migration_failure(format!("Missing H2D source data for {:?}", buffer_id));
            buffer_id.clone()
        })?;

    let args = MigrationArgs {
        host_buffer_offset: blocks.iter().map(|b| b.offset.0).collect(),
        size: blocks.iter().map(|b| b.data_size).collect(),
        device: dst_device,
        handle_idx: buffer_id.block_id,
        host_to_device: true,
    };
    let event_start = migration_event("start", &buffer_id, "shm", "gpu", None, None, None, None);
    match rpc_client.migrate(tarpc::context::current(), args).await {
        Ok(response) => {
            if !response_matches(&buffer_id, dst_device, &response) {
                if let Some(proof) = failed_response_exit(&buffer_id,&response,
                    std::time::Duration::from_millis(1200)).await {
                    record_exited_transfer(&buffer_id,proof,"shm","gpu",event_start,true,
                        "Failed H2D response cancelled after OS-confirmed owner exit");
                    shm_buffer_mgr.release(&buffer_id).map_err(|_| buffer_id.clone())?;
                    return Ok(());
                }
                migration_event("end",&buffer_id,"shm","gpu",event_start,None,Some(false),
                    Some(&format!("{:?}",response)));
                migration_failure(format!("Invalid or failed H2D response for {:?}: {:?}", buffer_id, response));
                if !response_is_quiescent_failure(&response) {
                    wait_for_uncertain_transfer_exit(buffer_id.pid, "failed or invalid H2D acknowledgement").await;
                }
                return Err(buffer_id);
            }
            if matches!(response, MigrationResponse::AlreadyFreed { .. }) {
                migration_event("cancelled", &buffer_id, "shm", "gpu", event_start,
                    None, None, Some("AlreadyFreed: no copy performed"));
                shm_buffer_mgr.release(&buffer_id).map_err(|_| buffer_id.clone())?;
                return Ok(());
            }
            let (bytes, success, error) = match response {
                MigrationResponse::Success { size, .. } => (Some(size), Some(true), None),
                MigrationResponse::AlreadyFreed { .. } => (None, Some(false), Some("AlreadyFreed")),
                MigrationResponse::Failure { .. } => (None, Some(false), Some("Failure")),
            };
            migration_event("end", &buffer_id, "shm", "gpu", event_start, bytes, success, error);
            shm_buffer_mgr.release(&buffer_id).expect("Failed to release buffer after migration");
        }
        Err(error) => {
            if let Some(proof) = wait_for_process_exit(buffer_id.pid,
                std::time::Duration::from_millis(1200)).await {
                record_exited_transfer(&buffer_id,proof,"shm","gpu",event_start,true,
                    &format!("H2D transport error cancelled after OS-confirmed exit: {}",error));
                shm_buffer_mgr.release(&buffer_id).map_err(|_| buffer_id.clone())?;
                return Ok(());
            }
            migration_event("end", &buffer_id, "shm", "gpu", event_start, None, Some(false), Some(&error.to_string()));
            migration_failure(format!("H2D RPC failed for live destination {}: {}", buffer_id.pid, error));
            tracing::warn!("Failed to complete H2D migration RPC to destination process");
            wait_for_uncertain_transfer_exit(buffer_id.pid, "H2D transport failure").await;
            return Err(buffer_id);
        }
    }
    Ok(())
}

enum BackendManager {
    HostMem(Arc<HostMemBufferManager>),
    Storage(Arc<StorageBufferManager>),
}

async fn backend_to_shm_transfer(
    host_mem_to_shm: Vec<BufferId>,
    in_data_ready_tx: InDataReadyTx,
    shm_coor: Arc<ShmCoordinator>,
    backend_mgr: BackendManager,
    mut cancel_rx: watch::Receiver<bool>,
) {
    let mut moved_cnt = 0;
    let total = host_mem_to_shm.len();
    for buffer_id in host_mem_to_shm {
        check_cancellation!(cancel_rx);
        let event_source = match &backend_mgr { BackendManager::HostMem(_) => "hostmem", BackendManager::Storage(_) => "storage" };
        let event_start = migration_event("start", &buffer_id, event_source, "shm", None, None, None, None);

        let guard = with_cancel_rx_async!(cancel_rx, shm_coor.reserve_from_backend(&buffer_id));
        let mut buf = unsafe {
            get_buffer_ref_mut(
                convert_to_static(&shm_coor.shm_buffer_manager()), // safety: the lifetime of the buffer will not exceed the end of the block
                guard.blocks(),
            )
        };
        match &backend_mgr {
            BackendManager::HostMem(mgr) => {
                panic_on_error!(mgr.load_to_vectored(guard.buffer_id(), &mut buf));
            }
            BackendManager::Storage(mgr) => {
                let buf_id = buffer_id.clone();
                let mgr = mgr.clone();
                // WARNING: must block, otherwise violating lifetime requirement
                panic_on_error!(panic_on_error!(
                    migration_spawn_blocking(move || mgr.load_to_vectored(&buf_id, &mut buf))
                        .await
                ));
            }
        }

        migration_event("end", &buffer_id, event_source, "shm", event_start, Some(buffer_id.size as u64), Some(true), None);
        guard.complete(event_source);
        let location = match &backend_mgr { BackendManager::HostMem(_) => BufferLocation::HostMem, BackendManager::Storage(_) => BufferLocation::Storage };
        warn_on_send_error!(in_data_ready_tx.send(buffer_id.clone(), location));
        moved_cnt += 1;
        tracing::trace!(
            "[Ongoing] Moved {}/{} buffers from backend to shm: {{\"pid\": {}, \"block_id\":,\"{}<{}>\"  \"size\": \"{}\"}}",
            moved_cnt,
            total,
            buffer_id.pid,
            buffer_id.block_id.idx,
            buffer_id.block_id.alloc_generation,
            pretty_size(buffer_id.size)
        );
    }
    if total > 0 {
        tracing::debug!("Moved {}/{} buffers from backend to shm", moved_cnt, total);
    }
}


enum ShmWorkerEvent {
    Cancelled,
    Buffer(Option<(BufferId, BufferLocation, bool)>),
    Space(Option<ShmBufferRequest>),
}

async fn next_shm_worker_event(
    wait_for_buffers: bool, wait_for_space: bool,
    out_data_ready_rx: &mut OutDataReadyRx,
    req_for_shm_rx: &mut RequestForSpaceRx,
    cancel_rx: &mut watch::Receiver<bool>,
) -> ShmWorkerEvent {
    // Guards come from one snapshot shared with the caller's completion check.
    // A channel closing after that snapshot must remain enabled here: recv()
    // then returns None and the caller can observe completion next iteration.
    tokio::select! {
        biased;
        _ = cancel_rx.changed() => ShmWorkerEvent::Cancelled,
        result = out_data_ready_rx.recv(), if wait_for_buffers => ShmWorkerEvent::Buffer(result),
        result = req_for_shm_rx.listen(), if wait_for_space => ShmWorkerEvent::Space(result),
    }
}

#[allow(clippy::too_many_arguments)]
pub(super) async fn shm_to_backend_transfer(
    excluding_list: HashSet<i32>,
    shm_to_hybrid: HashMap<BufferId, BufferLocation>,
    expected_d2h: HashSet<BufferId>,
    mut out_data_ready_rx: OutDataReadyRx,
    shm_buffer_mgr: Arc<ShmBufferManager>,
    hostmem_buffer_mgr: Arc<HostMemBufferManager>,
    storage_buffer_mgr: Arc<StorageBufferManager>,
    mut req_for_shm_rx: RequestForSpaceRx,
    mut cancel_rx: watch::Receiver<bool>,
) {
    let mut extra_move = 0;

    let mut next_shm_handling = HashMap::new();
    // Both initial resident copies and later readiness-driven copies belong in
    // this inventory, so a queued notification cannot cause a second copy.
    let mut evicted_history = HashSet::new();
    for (buf_id, expected_location) in shm_to_hybrid {
        check_cancellation!(cancel_rx);
        if expected_d2h.contains(&buf_id) {
            next_shm_handling.insert(buf_id, expected_location);
            continue;
        }
        let location = match shm_to_backend_transfer_inner(
            &buf_id,
            &shm_buffer_mgr,
            &hostmem_buffer_mgr,
            &storage_buffer_mgr,
            expected_location,
        )
        .await
        {
            Ok(loc) => loc,
            Err(HybridBufferError::NoBufferId(_)) => {
                next_shm_handling.insert(buf_id, expected_location);
                continue;
            }
            Err(e) => {
                panic!("Hybrid buffer operation failed: {:?}", e);
            }
        };
        check_location(&buf_id, expected_location, location);
        evicted_history.insert(buf_id);
    }
    // Includes both claimed and completed evictions, so a space request cannot
    // select a buffer that a parallel copy still owns.
    let mut pending_copies = JoinSet::new();
    let mut planned_transfer_dispatched = false;
    // Handle any remaining buffers that were not found
    loop {
        if !*cancel_rx.borrow() {
            migration_failure("SHM backend cancelled before next operation"); break;
        }
        let wait_for_buffers = !next_shm_handling.is_empty();
        let wait_for_space = !req_for_shm_rx.is_closed();
        if !wait_for_buffers && !wait_for_space { break; }
        if next_shm_handling.is_empty() && !planned_transfer_dispatched {
            planned_transfer_dispatched = true;
            tracing::trace!("All planned shm to backend copies dispatched");
        }
        match next_shm_worker_event(wait_for_buffers, wait_for_space,
            &mut out_data_ready_rx, &mut req_for_shm_rx, &mut cancel_rx).await {
            ShmWorkerEvent::Cancelled => {
                migration_failure("SHM to backend migration cancelled before completion");
                tracing::info!("Cancellation received; aborting shm to backend migration task");
                break;
            }
            ShmWorkerEvent::Buffer(res) => {
                match res {
                    Some((buf_id, expected_location, valid)) => {
                        if !valid { next_shm_handling.remove(&buf_id); continue; }
                        handle_unfinished_shm_entry(
                            buf_id,
                            expected_location,
                            &mut next_shm_handling,
                            &shm_buffer_mgr,
                            &hostmem_buffer_mgr,
                            &storage_buffer_mgr,
                            &mut evicted_history,
                            &mut pending_copies,
                        );
                    }
                    None => {
                        migration_failure(format!("D2H readiness channel closed with {} missing planned buffers", next_shm_handling.len()));
                        break;
                    },
                }
            }
            ShmWorkerEvent::Space(res) => {
                match res{
                    Some(req) => {
                    handle_buffer_request(
                        req,
                        &mut extra_move,
                        &mut next_shm_handling,
                        &shm_buffer_mgr,
                        &hostmem_buffer_mgr,
                        &storage_buffer_mgr,
                        &excluding_list,
                        &req_for_shm_rx,
                        &mut evicted_history,
                        &mut pending_copies,
                    ).await;
                    }
                    None => continue,
                }
            }

        }
    }
    // Even on cancellation, copies must finish before the next migration can
    // reuse their SHM blocks. Observe failures only after draining all copies.
    let mut copy_error = None;
    while let Some(result) = pending_copies.join_next().await {
        if let Err(error) = result {
            copy_error.get_or_insert(error);
        }
    }
    if let Some(error) = copy_error {
        panic!("SHM to backend copy task failed: {error}");
    }
    tracing::trace!(
        "Shm to backend migration completed with {} extra moves",
        extra_move
    );
}

#[allow(clippy::too_many_arguments)]
fn handle_unfinished_shm_entry(
    buf_id: BufferId,
    expected_location: BufferLocation,
    next_shm_handling: &mut HashMap<BufferId, BufferLocation>,
    shm_buffer_mgr: &Arc<ShmBufferManager>,
    hostmem_buffer_mgr: &Arc<HostMemBufferManager>,
    storage_buffer_mgr: &Arc<StorageBufferManager>,
    evicted_history: &mut HashSet<BufferId>,
    pending_copies: &mut JoinSet<AllocationCount>,
) {
    if let Some(expected_location) = next_shm_handling.remove(&buf_id) {
        if !evicted_history.insert(buf_id.clone()) {
            // already being transferred or have been transferred; skip
            return;
        }
        let shm_buffer_mgr = shm_buffer_mgr.clone();
        let hostmem_buffer_mgr = hostmem_buffer_mgr.clone();
        let storage_buffer_mgr = storage_buffer_mgr.clone();
        // Claim before spawning: the worker can receive a space request before
        // this task starts running on another runtime thread.
        let audit = MIGRATION_AUDIT.try_with(Arc::clone).ok();
        let guard = MigrationWorkerGuard::new();
        pending_copies.spawn(async move {
            let _guard = guard;
            let copy = async move {
            let location = panic_on_error!(
                shm_to_backend_transfer_inner(
                    &buf_id,
                    &shm_buffer_mgr,
                    &hostmem_buffer_mgr,
                    &storage_buffer_mgr,
                    expected_location
                )
                .await
            );
            check_location(&buf_id, expected_location, location);
            buf_id.get_allocation_count()
            };
            match audit {
                Some(audit) => MIGRATION_AUDIT.scope(audit, migration_scope(copy)).await,
                None => migration_scope(copy).await,
            }
        });
    } else if !evicted_history.contains(&buf_id) {
        migration_failure(format!("Unexpected backend-ready buffer {:?}", buf_id));
        tracing::warn!(
            "Received unexpected buffer ID to {:?}: {:?}",
            expected_location,
            buf_id
        );
    }
}

#[allow(clippy::too_many_arguments)]
async fn handle_buffer_request(
    req: ShmBufferRequest,
    extra_move: &mut u32,
    next_shm_handling: &mut HashMap<BufferId, BufferLocation>,
    shm_buffer_mgr: &ShmBufferManager,
    hostmem_buffer_mgr: &HostMemBufferManager,
    storage_buffer_mgr: &Arc<StorageBufferManager>,
    excluding_list: &HashSet<i32>,
    req_rx: &RequestForSpaceRx,
    evicted_history: &mut HashSet<BufferId>,
    pending_copies: &mut JoinSet<AllocationCount>,
) {
    let mut remaining_count = req.count();
    while remaining_count.0 > 0 {
        // Release space for error in plan
        let Some((buf_id, _)) = shm_buffer_mgr.find(|buf_id, _, in_transfer| {
            !excluding_list.contains(&buf_id.pid)
                && !in_transfer.load(std::sync::atomic::Ordering::Acquire)
                && !evicted_history.contains(buf_id)
        }) else {
            // All eligible buffers may already be claimed by parallel copies.
            // Wait for their releases instead of copying them again or leaving
            // the GPU requester waiting forever without a notification.
            if let Some(result) = pending_copies.join_next().await {
                let released = result.expect("SHM to backend copy task failed");
                remaining_count.0 = remaining_count.0.saturating_sub(released.0);
                continue;
            }
            if matches!(req, ShmBufferRequest::FromBackend(_)) {
                // incoming space is limited and should be back pressured to GPU soon
                req_rx.notify_backend(ShmRequestRxResp::BusyWait);
                return;
            } else {
                migration_failure("No eligible SHM buffer can satisfy a GPU reservation");
                tracing::warn!(
                    "No buffer can be released to satisfy shm space request {:?} for pid {:?}",
                    req,
                    excluding_list
                );
                return;
            }
        };
        if next_shm_handling.contains_key(&buf_id) {
            next_shm_handling.remove(&buf_id);
        } else {
            tracing::debug!(
                "Releasing buffer [pid: {}, size: {}] to satisfy shm space request for pid {:?}",
                buf_id.pid,
                pretty_size(buf_id.size),
                excluding_list
            );
            *extra_move += 1;
        }
        evicted_history.insert(buf_id.clone());

        // always try to move to hostmem first
        panic_on_error!(
            shm_to_backend_transfer_inner(
                &buf_id,
                shm_buffer_mgr,
                hostmem_buffer_mgr,
                storage_buffer_mgr,
                BufferLocation::HostMem
            )
            .await
        );
        remaining_count.0 = remaining_count
            .0
            .saturating_sub(buf_id.get_allocation_count().0);
    }
    match req {
        ShmBufferRequest::FromGPU(_) => {
            req_rx.notify_gpu(ShmRequestRxResp::Ready);
        }
        ShmBufferRequest::FromBackend(_) => {
            req_rx.notify_backend(ShmRequestRxResp::Ready);
        }
    }
}

async fn hostmem_to_storage_transfer(
    list: Vec<BufferId>,
    hostmem_mgr: Arc<HostMemBufferManager>,
    storage_mgr: Arc<StorageBufferManager>,
    cancel_rx: watch::Receiver<bool>,
) {
    for buffer_id in list {
        check_cancellation!(cancel_rx);

        let Some(buf) = hostmem_mgr.pop_buffer(&buffer_id) else {
            migration_failure(format!("Missing HostMem source data for {:?}", buffer_id));
            tracing::warn!(
                "Buffer ID {:?} not found in host memory buffer manager",
                buffer_id
            );
            continue;
        };
        let storage_mgr = storage_mgr.clone();
        let buf = panic_on_error!(
            migration_spawn_blocking(move || {
                let buf_vec = buf
                    .iter()
                    .map(|x| IoSlice::new(x.0.iter().as_slice()))
                    .collect::<Vec<_>>();
                panic_on_error!(storage_mgr.store_vectored(&buffer_id, &buf_vec));
                buf
            })
            .await
        );
        hostmem_mgr.put_back_mem(buf);
    }
}

async fn storage_to_hostmem_transfer(
    list: Vec<BufferId>,
    hostmem_mgr: Arc<HostMemBufferManager>,
    storage_mgr: Arc<StorageBufferManager>,
    cancel_rx: watch::Receiver<bool>,
) {
    for buffer_id in list {
        check_cancellation!(cancel_rx);
        let Some(mut buf) = hostmem_mgr.allocate_empty_buffer(buffer_id.size as usize) else {
            migration_failure(format!("HostMem allocation failed for {:?}", buffer_id));
            tracing::warn!(
                "No enough free buffer in host memory buffer manager to load buffer ID {:?}",
                buffer_id
            );
            continue;
        };
        assert_eq!(
            buf.iter().map(|x| x.0.len()).sum::<usize>(),
            buffer_id.size as usize
        );
        let storage_mgr = storage_mgr.clone();
        let buf_id = buffer_id.clone();
        let buf = panic_on_error!(
            migration_spawn_blocking(move || {
                let mut slices = buf
                    .iter_mut()
                    .map(|x| IoSliceMut::new(&mut x.0))
                    .collect::<Vec<_>>();
                panic_on_error!(storage_mgr.load_to_vectored(&buf_id, &mut slices));
                buf
            })
            .await
        );
        hostmem_mgr.return_associated_buffer(buffer_id, buf);
    }
}

// Note: converting to &mut [u8] from an immutable reference is actually unsafe,
// but we need this for partial ownership of the buffer.
// The same buffer chunks should no be accessed concurrently. Just no compiler guarantee.
#[allow(clippy::mut_from_ref)]
unsafe fn get_buffer_ref_mut<'a>(
    shm_buffer_mgr: &'a ShmBufferManager,
    blocks: &[ShmBlock],
) -> Vec<IoSliceMut<'a>> {
    let mut res = Vec::with_capacity(blocks.len());
    for block in blocks {
        let slice = unsafe {
            std::slice::from_raw_parts_mut(
                shm_buffer_mgr
                    .at_offset(block.offset.0, block.data_size as usize)
                    .unwrap(),
                block.data_size as usize,
            )
        };
        res.push(IoSliceMut::new(slice));
    }
    res
}

unsafe fn get_buffer_ref<'a>(
    shm_buffer_mgr: &'a ShmBufferManager,
    blocks: &[ShmBlock],
) -> Vec<IoSlice<'a>> {
    let mut res = Vec::with_capacity(blocks.len());
    for block in blocks {
        let slice = unsafe {
            std::slice::from_raw_parts(
                shm_buffer_mgr
                    .at_offset(block.offset.0, block.data_size as usize)
                    .unwrap(),
                block.data_size as usize,
            )
        };
        res.push(IoSlice::new(slice));
    }
    res
}

unsafe fn convert_to_static<T>(r: &T) -> &'static T {
    unsafe { &*(r as *const T) }
}

async fn shm_to_backend_transfer_inner(
    buffer_id: &BufferId,
    shm_buffer_mgr: &ShmBufferManager,
    hostmem_buffer_mgr: &HostMemBufferManager,
    storage_buffer_mgr: &Arc<StorageBufferManager>,
    mut target_loc: BufferLocation,
) -> Result<BufferLocation, HybridBufferError> {
    let event_destination = if target_loc == BufferLocation::HostMem { "hostmem" } else { "storage" };
    let blocks = shm_buffer_mgr
        .get_completed_buffer(buffer_id, "backend")
        .ok_or_else(|| HybridBufferError::NoBufferId(buffer_id.clone()))?;
    // Missing/incomplete source probes are not copy attempts. This begin is
    // recorded only after a completed source has been observed, before reading.
    let event_start = migration_event("start", buffer_id, "shm", event_destination, None, None, None, None);
    // Safety: the lifetime of the buffer will not exceed the end of the block
    let buf_ref = unsafe { get_buffer_ref(convert_to_static(shm_buffer_mgr), &blocks) };
    assert!(target_loc == BufferLocation::HostMem || target_loc == BufferLocation::Storage);

    if target_loc == BufferLocation::HostMem {
        match hostmem_buffer_mgr.store_vectored(buffer_id, &buf_ref) {
            Ok(_) => {
                // success, do nothing
            }
            Err(HybridBufferError::MemoryExhausted) => {
                target_loc = BufferLocation::Storage;
            }
            Err(e) => return Err(e),
        }
    }
    // if hostmem store failed due to memory exhaustion,
    // or the target location is already storage
    if target_loc == BufferLocation::Storage {
        let buf_id = buffer_id.clone();
        let storage_buffer_mgr = storage_buffer_mgr.clone();
        migration_spawn_blocking(move || storage_buffer_mgr.store_vectored(&buf_id, &buf_ref))
            .await??;
    }

    shm_buffer_mgr
        .release(buffer_id)
        .map_err(|_| buffer_id.clone())
        .expect("BufferId released twice");
    let actual_destination = if target_loc == BufferLocation::HostMem { "hostmem" } else { "storage" };
    migration_event("end", buffer_id, "shm", actual_destination, event_start, Some(buffer_id.size as u64), Some(true), None);
    Ok(target_loc)
}

fn check_location(buffer_id: &BufferId, expected: BufferLocation, actual: BufferLocation) {
    if expected != actual {
        match expected {
            BufferLocation::HostMem => {
                tracing::debug!(
                    "Buffer {:?} expected to be in host memory, but found in storage",
                    buffer_id
                );
            }
            BufferLocation::Storage => {
                tracing::warn!(
                    "Buffer {:?} expected to be in storage, but found in host memory",
                    buffer_id
                );
            }
            other => {
                tracing::error!(
                    "Unexpected buffer location: {:?} for {:?}",
                    other,
                    buffer_id
                );
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use std::{ffi::CString, num::NonZeroU32, time::Duration};

    use nixie_common::{MAX_ALLOCATION_SIZE, MIN_ALLOCATION_SIZE};

    use super::*;
    use crate::runtime::migration::channel::create_out_data_ready_channel;

    #[test]
    fn empty_task_detection_includes_gpu_and_every_backend_direction() {
        fn empty() -> DataMigrationTask<(), ()> {
            DataMigrationTask::new(Vec::new(), None, Vec::new(), Vec::new(), HashMap::new(), Vec::new(), Vec::new(), ())
        }
        fn spec(entries: Vec<MigrationSpecEntry>) -> MigrationSpec {
            MigrationSpec { device_map: HashMap::from([(GlobalDeviceId(0), entries)]) }
        }
        let mapping = Arc::new(DeviceOrdinalMapping::from_real_to_visible_map(HashMap::new()));
        let buffer = buffer_id(0);
        let entry = MigrationSpecEntry { size: buffer.size, handle_idx: buffer.block_id, ready_for_pcie_xfer: true };
        let mut task = empty();
        assert!(!task.has_work());
        task.into_gpu = Some((1, spec(Vec::new()), (), mapping.clone()));
        task.out_from_gpu.push((2, spec(Vec::new()), (), mapping.clone()));
        assert!(!task.has_work());
        task.into_gpu.as_mut().unwrap().1.device_map.get_mut(&GlobalDeviceId(0)).unwrap().push(entry.clone());
        assert!(task.has_work());
        task = empty();
        task.out_from_gpu.push((2, spec(vec![entry]), (), mapping));
        assert!(task.has_work());
        for direction in 0..5 {
            let mut task = empty();
            match direction {
                0 => task.storage_to_shm.push(buffer.clone()),
                1 => task.hostmem_to_shm.push(buffer.clone()),
                2 => { task.shm_to_backend.insert(buffer.clone(), BufferLocation::HostMem); },
                3 => task.storage_to_hostmem.push(buffer.clone()),
                _ => task.hostmem_to_storage.push(buffer.clone()),
            }
            assert!(task.has_work(), "nonempty backend direction {}", direction);
        }
    }


    #[test]
    fn checked_responses_validate_identity_bytes_and_never_accept_failure() {
        let id = buffer_id(0);
        let device = ProcessLocalDeviceId(0);
        let valid = MigrationResponse::Success { handle_idx: id.block_id, device, size: id.size as u64 };
        assert!(response_matches(&id, device, &valid));
        let short = MigrationResponse::Success { handle_idx: id.block_id, device, size: id.size as u64 - 1 };
        assert!(!response_matches(&id, device, &short));
        let failure = MigrationResponse::Failure { reason: "injected".into(), quiescent: false };
        assert!(!response_matches(&id, device, &failure));
        assert!(!response_is_quiescent_failure(&failure));
        assert!(response_is_quiescent_failure(&MigrationResponse::Failure { reason: "injected".into(), quiescent: true }));
    }

    #[tokio::test]
    async fn failed_response_requires_os_death_and_keeps_incomplete_bytes_pinned() {
        struct ChildGuard(std::process::Child);
        impl Drop for ChildGuard { fn drop(&mut self) { let _=self.0.kill();let _=self.0.wait(); } }
        let mut child=ChildGuard(std::process::Command::new("/bin/sleep").arg("30").spawn().unwrap());
        let env=TestBuffers::new();let mut id=buffer_id(0);id.pid=child.0.id() as i32;
        let manager=env.data.shm.clone();let worker_id=id.clone();
        let before=manager.free_blocks_count();let audit=Arc::new(MigrationAudit::default());
        let worker=MIGRATION_AUDIT.scope(audit.clone(),async move {
            migration_spawn(async move {
                let guard=manager.try_reserve(&worker_id).unwrap();
                let response=MigrationResponse::Failure {reason:"CPU injected transfer failure".into(),quiescent:false};
                let proof=failed_response_exit(&worker_id,&response,Duration::from_secs(2)).await.unwrap();
                assert_eq!(proof.pid,worker_id.pid);
                assert!(manager.get_completed_buffer(&worker_id,"test").is_none());
                drop(guard);manager.release(&worker_id).unwrap();
            })
        }).await;
        tokio::time::sleep(Duration::from_millis(60)).await;
        assert!(!worker.is_finished(),"live failed process must retain its SHM reservation");
        assert!(env.data.shm.get_buffer(&id).is_some());
        assert!(env.data.shm.get_completed_buffer(&id,"test").is_none());
        child.0.kill().unwrap();child.0.wait().unwrap();
        tokio::time::timeout(Duration::from_secs(2),worker).await.unwrap().unwrap();
        audit.drain().await;
        assert_eq!(env.data.shm.free_blocks_count(),before);
        assert!(audit.errors.lock().unwrap().is_empty(),"OS-dead cancellation is not a copy failure of a live owner");
    }

    #[tokio::test]
    async fn live_failure_timeout_and_wrong_identity_ack_cannot_be_exit_cancelled() {
        let mut id=buffer_id(0);id.pid=std::process::id() as i32;
        let failed=MigrationResponse::Failure {reason:"injected".into(),quiescent:false};
        assert!(failed_response_exit(&id,&failed,Duration::ZERO).await.is_none());
        id.pid=i32::MAX;
        for response in [
            MigrationResponse::Success {handle_idx:id.block_id,device:ProcessLocalDeviceId(0),size:1},
            MigrationResponse::AlreadyFreed {handle_idx:id.block_id,device:ProcessLocalDeviceId(0),size:1},
        ] {
            assert!(!response_matches(&id,ProcessLocalDeviceId(0),&response));
            assert!(failed_response_exit(&id,&response,Duration::ZERO).await.is_none(),
                "wrong identity/bytes cannot be excused by OS death");
        }
    }

    async fn check_dead_d2h_entries(duplicate: bool) {
        use futures::StreamExt;
        let env=TestBuffers::new();let mut first=buffer_id(0);first.pid=i32::MAX;
        let mut second=first.clone();second.block_id=PhysicalMemoryHandleId::new(1,NonZeroU32::new(2).unwrap());
        let ids=if duplicate {vec![first.clone(),first.clone()]} else {vec![first.clone(),second.clone()]};
        let (transport,mut server)=tarpc::transport::channel::unbounded();
        let client=SidecarClient::new(Default::default(),transport).spawn();
        let entries=ids.iter().map(|id|MigrationSpecEntry {
            size:id.size,handle_idx:id.block_id,ready_for_pcie_xfer:true,
        }).collect();
        let (space_tx,_space_rx)=create_request_for_space_channel();
        let coordinator=Arc::new(ShmCoordinator::new(env.data.shm.clone(),space_tx));
        let plan=ids.iter().map(|id|(id.clone(),BufferLocation::HostMem)).collect();
        let (out_tx,mut out_rx)=create_out_data_ready_channel(&[first.device_id],plan);
        let (token_tx,mut token_rx)=mpsc::unbounded_channel();
        let (_cancel_tx,cancel_rx)=watch::channel(true);
        let audit=Arc::new(MigrationAudit::default());
        MIGRATION_AUDIT.scope(audit.clone(),device_to_host_transfer(first.device_id,
            vec![(first.pid,ProcessLocalDeviceId(0),client,entries)],coordinator,
            token_tx,out_tx[&first.device_id].clone(),cancel_rx)).await;
        drop(out_tx);
        let mut tokens=Vec::new();while let Some(token)=token_rx.recv().await {tokens.push(token);}
        assert_eq!(tokens.len(),if duplicate {1} else {2});
        assert!(tokens.iter().all(|token|matches!(token.reason,GpuSpaceReason::ProcessExited)));
        assert_eq!(tokens.iter().map(|token|token.buffer.size as u64).sum::<u64>(),
            if duplicate {first.size as u64} else {(first.size+second.size) as u64});
        let mut cancelled=0;while let Some((id,_,valid))=out_rx.recv().await {
            assert!(!valid);assert!(env.data.shm.get_buffer(&id).is_none());cancelled+=1;
        }
        assert_eq!(cancelled,tokens.len());
        assert!(tokio::time::timeout(Duration::from_secs(1),server.next()).await.unwrap().is_none(),
            "dead owner must receive no CUDA RPC");
        assert_eq!(audit.errors.lock().unwrap().is_empty(),!duplicate);
    }

    #[tokio::test]
    async fn dead_d2h_plan_has_exact_no_copy_tokens_and_never_submits_rpc() { check_dead_d2h_entries(false).await; }

    #[tokio::test]
    async fn duplicate_dead_d2h_plan_cannot_double_credit_capacity() { check_dead_d2h_entries(true).await; }

    #[tokio::test]
    async fn one_dead_owner_cancel_does_not_cancel_another_owners_backend_copy() {
        let env=TestBuffers::new();let mut dead=buffer_id(0);dead.pid=i32::MAX;
        let mut live=dead.clone();live.pid=std::process::id() as i32;
        let plan=HashMap::from([(dead.clone(),BufferLocation::HostMem),(live.clone(),BufferLocation::HostMem)]);
        let (out_tx,out_rx)=create_out_data_ready_channel(&[dead.device_id],plan.clone());
        let guard=env.data.shm.try_reserve(&live).unwrap();
        for mut slice in unsafe {get_buffer_ref_mut(&env.data.shm,guard.blocks())} {slice.fill(0x6B);}
        guard.complete("gpu");
        out_tx[&dead.device_id].cancel(dead.clone());
        out_tx[&live.device_id].send(live.clone()).unwrap();drop(out_tx);
        let (space_tx,space_rx)=create_request_for_space_channel();drop(space_tx);
        let (_cancel_tx,cancel_rx)=watch::channel(true);let audit=Arc::new(MigrationAudit::default());
        tokio::time::timeout(Duration::from_secs(2),MIGRATION_AUDIT.scope(audit.clone(),
            shm_to_backend_transfer(HashSet::new(),plan,HashSet::from([dead.clone(),live.clone()]),
                out_rx,env.data.shm.clone(),env.data.hostmem.clone(),env.data.storage.clone(),space_rx,cancel_rx)
        )).await.unwrap();audit.drain().await;
        assert!(audit.errors.lock().unwrap().is_empty());
        assert!(!env.data.hostmem.contains(&dead));assert!(!env.data.storage.contains(&dead));
        let mut bytes=vec![0;live.size as usize];
        env.data.hostmem.load_to_vectored(&live,&mut[IoSliceMut::new(&mut bytes)]).unwrap();
        assert!(bytes.iter().all(|byte|*byte==0x6B));
    }

    #[tokio::test]
    async fn dead_h2d_owner_cannot_recycle_an_incomplete_backend_reservation() {
        use futures::StreamExt;
        let env=TestBuffers::new();let mut id=buffer_id(0);id.pid=i32::MAX;
        let guard=env.data.shm.try_reserve(&id).unwrap();let before=env.data.shm.free_blocks_count();
        let (transport,mut server)=tarpc::transport::channel::unbounded();
        let client=SidecarClient::new(Default::default(),transport).spawn();
        host_to_device_transfer_inner(id.clone(),ProcessLocalDeviceId(0),&client,&env.data.shm).await.unwrap();
        assert!(env.data.shm.get_buffer(&id).is_some());assert_eq!(env.data.shm.free_blocks_count(),before);
        assert!(env.data.shm.get_completed_buffer(&id,"test").is_none());
        // The producer still owns the bytes, can finish, and then cleanup may
        // reclaim a completed reservation without ever issuing an H2D RPC.
        guard.complete("hostmem");
        host_to_device_transfer_inner(id.clone(),ProcessLocalDeviceId(0),&client,&env.data.shm).await.unwrap();
        assert!(env.data.shm.get_buffer(&id).is_none());drop(client);
        assert!(tokio::time::timeout(Duration::from_secs(1),server.next()).await.unwrap().is_none());
    }

    #[tokio::test]
    async fn checked_missing_backend_data_fails_without_hanging_or_gpu() {
        let env = TestBuffers::new();
        let id = buffer_id(0);
        let task: DataMigrationTask<SidecarClient, DataManagerHandle> = DataMigrationTask::new(
            Vec::new(), None, Vec::new(), vec![id], HashMap::new(), Vec::new(), Vec::new(), env.data.clone());
        let result = tokio::time::timeout(Duration::from_secs(3), task.run_checked()).await
            .expect("missing backend data must cancel and drain instead of hanging");
        assert!(result.is_err());
    }

    #[tokio::test]
    async fn checked_late_cancel_receiver_observes_current_false_value() {
        let audit = Arc::new(MigrationAudit::default());
        let (sender, receiver) = watch::channel(true);
        *audit.cancellation.lock().unwrap() = Some(sender);
        MIGRATION_AUDIT.scope(audit, async move {
            migration_failure("injected first failure");
            let mut late = receiver.clone();
            tokio::time::timeout(Duration::from_millis(200), async move {
                with_cancel_rx_async!(late, std::future::pending::<()>());
                panic!("late receiver missed the cancellation value");
            }).await.expect("late receiver should not wait for another watch update");
        }).await;
    }

    #[tokio::test]
    async fn checked_drain_waits_for_uncancellable_blocking_copy_after_worker_failure() {
        use std::sync::atomic::{AtomicBool, Ordering};
        let audit = Arc::new(MigrationAudit::default());
        let finished = Arc::new(AtomicBool::new(false));
        let flag = finished.clone();
        MIGRATION_AUDIT.scope(audit.clone(), async move {
            let copy = migration_spawn_blocking(move || {
                std::thread::sleep(Duration::from_millis(40));
                flag.store(true, Ordering::SeqCst);
            });
            let worker = migration_spawn(async { panic!("injected worker failure"); });
            assert!(worker.await.is_err());
            drop(copy); // dropping a JoinHandle cannot cancel a blocking copy
        }).await;
        tokio::time::timeout(Duration::from_secs(2), audit.drain()).await.unwrap();
        assert!(finished.load(Ordering::SeqCst));
        assert!(!audit.errors.lock().unwrap().is_empty());
    }


    #[tokio::test]
    async fn checked_uncertain_dma_keeps_shm_guard_until_os_confirmed_exit() {
        struct ChildGuard(std::process::Child);
        impl Drop for ChildGuard {
            fn drop(&mut self) {
                let _ = self.0.kill();
                let _ = self.0.wait();
            }
        }
        let mut child = ChildGuard(std::process::Command::new("/bin/sleep")
            .arg("30").stdout(std::process::Stdio::null()).stderr(std::process::Stdio::null())
            .spawn().expect("spawn the CPU-only liveness test process"));
        let pid = child.0.id() as i32;
        let env = TestBuffers::new();
        let mut id = buffer_id(0);
        id.pid = pid;
        let free_before = env.data.shm.free_blocks_count().0;
        let manager = env.data.shm.clone();
        let worker_id = id.clone();
        let audit = Arc::new(MigrationAudit::default());
        let (cancel, cancelled) = watch::channel(true);
        *audit.cancellation.lock().unwrap() = Some(cancel);
        let (started, ready) = tokio::sync::oneshot::channel();
        let worker = MIGRATION_AUDIT.scope(audit.clone(), async move {
            migration_spawn(async move {
                let guard = manager.try_reserve(&worker_id).unwrap();
                let _ = started.send(());
                wait_for_uncertain_transfer_exit(pid, "injected unconfirmed DMA").await;
                drop(guard);
                manager.release(&worker_id).unwrap();
            })
        }).await;
        tokio::time::timeout(Duration::from_secs(1), ready).await.unwrap().unwrap();
        tokio::time::sleep(Duration::from_millis(50)).await;
        assert!(!*cancelled.borrow(), "injected failure must cancel other workers");
        assert!(!worker.is_finished(), "cancellation must not discard the pinned guard");
        assert!(env.data.shm.get_buffer(&id).is_some());
        assert!(env.data.shm.free_blocks_count().0 < free_before);
        assert!(env.data.shm.find(|seen, _, incomplete| seen == &id
            && incomplete.load(std::sync::atomic::Ordering::SeqCst)).is_some());
        child.0.kill().unwrap();
        child.0.wait().unwrap();
        tokio::time::timeout(Duration::from_secs(2), worker).await
            .expect("OS-confirmed exit must release the pinned worker").unwrap();
        tokio::time::timeout(Duration::from_secs(1), audit.drain()).await.unwrap();
        assert!(env.data.shm.get_buffer(&id).is_none());
        assert_eq!(env.data.shm.free_blocks_count().0, free_before);
    }


    #[tokio::test]
    async fn shm_worker_channel_closes_between_snapshot_and_wait_without_stalling() {
        let (_out, mut out_rx) = create_out_data_ready_channel(&[], HashMap::new());
        let (space_tx, mut space_rx) = create_request_for_space_channel();
        let (_cancel_tx, mut cancel_rx) = watch::channel(true);
        let wait_for_space = !space_rx.is_closed();
        assert!(wait_for_space);
        // Reproduce the real interleaving deterministically: the last producer
        // disappears after the completion snapshot and before select is polled.
        drop(space_tx);
        assert!(space_rx.is_closed());
        let event = tokio::time::timeout(Duration::from_millis(200),
            next_shm_worker_event(false, wait_for_space, &mut out_rx, &mut space_rx, &mut cancel_rx))
            .await.expect("closed request channel must wake the empty-plan worker");
        assert!(matches!(event, ShmWorkerEvent::Space(None)));
    }

    #[tokio::test]
    async fn shm_worker_empty_plan_finishes_after_last_reservation_producer_drops() {
        let env = TestBuffers::new();
        let (_out, out_rx) = create_out_data_ready_channel(&[], HashMap::new());
        let (space_tx, space_rx) = create_request_for_space_channel();
        let (_cancel_tx, cancel_rx) = watch::channel(true);
        let mut worker = Box::pin(shm_to_backend_transfer(HashSet::new(), HashMap::new(), HashSet::new(), out_rx,
            env.data.shm.clone(), env.data.hostmem.clone(), env.data.storage.clone(), space_rx, cancel_rx));
        assert!(futures::poll!(&mut worker).is_pending());
        drop(space_tx);
        tokio::time::timeout(Duration::from_millis(500), worker).await
            .expect("restore-only migration must not wait for a cancellation deadline");
    }

    struct TestBuffers {
        data: DataManagerHandle,
        _dir: tempfile::TempDir,
    }

    impl TestBuffers {
        fn new() -> Self {
            let dir = tempfile::tempdir().unwrap();
            let name = format!(
                "/nixie-copy-test-{}-{}",
                std::process::id(),
                dir.path().file_name().unwrap().to_str().unwrap()
            );
            let shm = Arc::new(ShmBufferManager::new(&name, 4 * MAX_ALLOCATION_SIZE).unwrap());
            // These tests need only the mapping, not a name accessible to a sidecar.
            let name = CString::new(name).unwrap();
            assert_eq!(unsafe { nix::libc::shm_unlink(name.as_ptr()) }, 0);
            Self {
                data: DataManagerHandle {
                    shm,
                    hostmem: Arc::new(HostMemBufferManager::new(4 * MIN_ALLOCATION_SIZE, 0, false)),
                    storage: Arc::new(
                        StorageBufferManager::new(&dir.path().join("spill")).unwrap(),
                    ),
                },
                _dir: dir,
            }
        }

        fn fill(&self, id: &BufferId, value: u8) {
            let guard = self.data.shm.try_reserve(id).unwrap();
            let mut slices = unsafe { get_buffer_ref_mut(&self.data.shm, guard.blocks()) };
            for slice in &mut slices {
                slice.fill(value);
            }
            guard.complete("cpu_test");
        }
    }

    fn buffer_id(device: i32) -> BufferId {
        BufferId {
            pid: 123,
            device_id: GlobalDeviceId(device),
            block_id: PhysicalMemoryHandleId::new(1, NonZeroU32::new(1).unwrap()),
            size: 4096,
        }
    }

    async fn assert_d2h_waits_for_readiness(completed_before_worker: bool) {
        let env = TestBuffers::new();
        let id = buffer_id(0);
        let plan = HashMap::from([(id.clone(), BufferLocation::HostMem)]);
        let (out_txs, out_rx) = create_out_data_ready_channel(&[id.device_id], plan.clone());
        let (space_tx, space_rx) = create_request_for_space_channel();
        let (_cancel_tx, cancel_rx) = watch::channel(true);
        let free_before = env.data.shm.free_blocks_count();
        let guard = env.data.shm.try_reserve(&id).unwrap();
        for mut slice in unsafe { get_buffer_ref_mut(&env.data.shm, guard.blocks()) } { slice.fill(0xA7); }
        let mut guard = Some(guard);
        if completed_before_worker { guard.take().unwrap().complete("gpu"); }
        let audit = Arc::new(MigrationAudit::default());
        MIGRATION_AUDIT.scope(audit.clone(), async {
            let mut worker = Box::pin(shm_to_backend_transfer(HashSet::new(), plan,
                HashSet::from([id.clone()]), out_rx, env.data.shm.clone(), env.data.hostmem.clone(),
                env.data.storage.clone(), space_rx, cancel_rx));
            assert!(futures::poll!(&mut worker).is_pending());
            assert!(!env.data.hostmem.contains(&id), "an SHM reservation is not a D2H readiness acknowledgement");
            assert!(env.data.shm.get_buffer(&id).is_some());
            if let Some(guard) = guard.take() { guard.complete("gpu"); }
            assert!(futures::poll!(&mut worker).is_pending());
            assert!(!env.data.hostmem.contains(&id), "planned D2H still waits for valid=true notification");
            out_txs[&id.device_id].send(id.clone()).unwrap();
            drop(out_txs); drop(space_tx);
            tokio::time::timeout(Duration::from_secs(2), worker).await.unwrap();
        }).await;
        assert!(audit.errors.lock().unwrap().is_empty());
        assert!(env.data.shm.get_buffer(&id).is_none());
        assert_eq!(env.data.shm.free_blocks_count(), free_before);
        let mut data = vec![0; id.size as usize];
        env.data.hostmem.load_to(&id, &mut data).unwrap();
        assert!(data.iter().all(|byte| *byte==0xA7));
    }

    #[tokio::test]
    async fn backend_never_reads_held_d2h_reservation_before_success_and_ready() {
        assert_d2h_waits_for_readiness(false).await;
    }

    #[tokio::test]
    async fn completed_d2h_before_worker_start_still_requires_its_ready_message() {
        assert_d2h_waits_for_readiness(true).await;
    }

    #[tokio::test]
    async fn failed_guard_drop_and_cancel_never_publish_readable_data() {
        let env = TestBuffers::new();
        let id = buffer_id(0);
        let guard = env.data.shm.try_reserve(&id).unwrap();
        for mut slice in unsafe { get_buffer_ref_mut(&env.data.shm, guard.blocks()) } { slice.fill(0x5C); }
        drop(guard); // simulates producer error/AlreadyFreed: never complete()
        assert!(env.data.shm.get_buffer(&id).is_some());
        assert!(env.data.shm.get_completed_buffer(&id, "backend").is_none());
        assert!(env.data.shm.find(|_,_,incomplete| !incomplete.load(std::sync::atomic::Ordering::Acquire)).is_none());
        let plan = HashMap::from([(id.clone(), BufferLocation::HostMem)]);
        let (out_txs, out_rx) = create_out_data_ready_channel(&[id.device_id], plan.clone());
        let (space_tx, space_rx) = create_request_for_space_channel();
        let (_cancel_tx, cancel_rx) = watch::channel(true);
        out_txs[&id.device_id].cancel(id.clone());
        drop(out_txs); drop(space_tx);
        tokio::time::timeout(Duration::from_secs(2), shm_to_backend_transfer(HashSet::new(), plan,
            HashSet::from([id.clone()]), out_rx, env.data.shm.clone(), env.data.hostmem.clone(),
            env.data.storage.clone(), space_rx, cancel_rx)).await.unwrap();
        assert!(!env.data.hostmem.contains(&id));
        assert!(!env.data.storage.contains(&id));
        assert!(env.data.shm.get_completed_buffer(&id, "backend").is_none());
        env.data.shm.release(&id).unwrap();
    }

    #[tokio::test]
    async fn late_ready_for_initial_resident_copy_does_not_duplicate_or_cancel() {
        let env = TestBuffers::new();
        let initial = buffer_id(0); let pending = buffer_id(1);
        env.fill(&initial, 0x41);
        let plan = HashMap::from([(initial.clone(),BufferLocation::HostMem),(pending.clone(),BufferLocation::HostMem)]);
        let (out_txs,out_rx) = create_out_data_ready_channel(&[initial.device_id,pending.device_id],plan.clone());
        let (space_tx,space_rx) = create_request_for_space_channel();
        let (_cancel_tx,cancel_rx) = watch::channel(true);
        out_txs[&initial.device_id].send(initial.clone()).unwrap();
        let audit = Arc::new(MigrationAudit::default());
        MIGRATION_AUDIT.scope(audit.clone(),async {
            let mut worker = Box::pin(shm_to_backend_transfer(HashSet::new(),plan,HashSet::from([pending.clone()]),
                out_rx,env.data.shm.clone(),env.data.hostmem.clone(),env.data.storage.clone(),space_rx,cancel_rx));
            assert!(futures::poll!(&mut worker).is_pending());
            assert!(env.data.hostmem.contains(&initial));
            assert!(audit.errors.lock().unwrap().is_empty(), "late notification of an initial successful copy is already accounted for");
            env.fill(&pending,0x42);
            out_txs[&pending.device_id].send(pending.clone()).unwrap();
            drop(out_txs);drop(space_tx);
            tokio::time::timeout(Duration::from_secs(2),worker).await.unwrap();
        }).await;
        assert!(audit.errors.lock().unwrap().is_empty());
        assert_eq!(env.data.hostmem.dump_buffers().len(),2);
        for (id,expected) in [(initial,0x41),(pending,0x42)] {
            let mut data=vec![0;id.size as usize];env.data.hostmem.load_to(&id,&mut data).unwrap();
            assert!(data.iter().all(|byte|*byte==expected));
        }
    }

    #[tokio::test]
    async fn backend_ready_notification_exposes_only_completed_shm() {
        for use_storage in [false,true] {
            let env=TestBuffers::new();let id=buffer_id(0);let payload=vec![0xC3;id.size as usize];
            let backend=if use_storage {
                env.data.storage.store_vectored(&id,&[IoSlice::new(&payload)]).unwrap();
                BackendManager::Storage(env.data.storage.clone())
            } else {
                env.data.hostmem.store(&id,&payload).unwrap();
                BackendManager::HostMem(env.data.hostmem.clone())
            };
            let (in_tx,mut in_receivers)=super::super::channel::create_in_data_ready_channel(&[id.device_id]);
            let (space_tx,_space_rx)=create_request_for_space_channel();
            let coordinator=Arc::new(ShmCoordinator::new(env.data.shm.clone(),space_tx));
            let (_cancel_tx,cancel_rx)=watch::channel(true);
            backend_to_shm_transfer(vec![id.clone()],in_tx,coordinator,backend,cancel_rx).await;
            let (received,_)=in_receivers.get_mut(&id.device_id).unwrap().recv().await.unwrap();
            assert_eq!(received,id);
            let blocks=env.data.shm.get_completed_buffer(&id,"gpu").expect("readiness must follow completed publication");
            let slices=unsafe {get_buffer_ref(&env.data.shm,&blocks)};
            assert!(slices.iter().flat_map(|slice|slice.iter()).all(|byte|*byte==0xC3));
        }
    }

    #[tokio::test]
    async fn parallel_copies_are_claimed_before_space_reclamation() {
        let env = TestBuffers::new();
        let ids = [buffer_id(0), buffer_id(1)];
        let mut planned = ids
            .iter()
            .cloned()
            .map(|id| (id, BufferLocation::HostMem))
            .collect();
        let mut claimed = HashSet::new();
        let mut copies = JoinSet::new();
        let free_before = env.data.shm.free_blocks_count();
        for (idx, id) in ids.iter().enumerate() {
            env.fill(id, idx as u8 + 1);
            handle_unfinished_shm_entry(
                id.clone(),
                BufferLocation::HostMem,
                &mut planned,
                &env.data.shm,
                &env.data.hostmem,
                &env.data.storage,
                &mut claimed,
                &mut copies,
            );
        }
        // On this current-thread runtime neither copy has run yet. Both must
        // already be claimed, while remaining independently scheduled tasks.
        assert_eq!(copies.len(), 2);
        assert!(ids.iter().all(|id| claimed.contains(id)));
        assert!(ids.iter().all(|id| env.data.shm.get_buffer(id).is_some()));
        let (_tx, rx) = create_request_for_space_channel();
        let mut extra_move = 0;
        tokio::time::timeout(
            Duration::from_secs(5),
            handle_buffer_request(
                ShmBufferRequest::FromGPU(AllocationCount(2)),
                &mut extra_move,
                &mut planned,
                &env.data.shm,
                &env.data.hostmem,
                &env.data.storage,
                &HashSet::new(),
                &rx,
                &mut claimed,
                &mut copies,
            ),
        )
        .await
        .unwrap();
        assert_eq!(extra_move, 0);
        assert!(copies.is_empty());
        assert_eq!(env.data.shm.free_blocks_count(), free_before);
        assert_eq!(env.data.hostmem.free_blocks_count(), AllocationCount(2));
        for (idx, id) in ids.iter().enumerate() {
            let mut bytes = vec![0; id.size as usize];
            env.data.hostmem.load_to(id, &mut bytes).unwrap();
            assert!(bytes.iter().all(|&byte| byte == idx as u8 + 1));
        }
    }

    async fn check_worker_waits_for_copies(cancel: bool) {
        let env = TestBuffers::new();
        let ids = [buffer_id(0), buffer_id(1)];
        let plan: HashMap<_, _> = ids
            .iter()
            .cloned()
            .map(|id| (id, BufferLocation::Storage))
            .collect();
        let (out_txs, out_rx) =
            create_out_data_ready_channel(&[GlobalDeviceId(0), GlobalDeviceId(1)], plan.clone());
        let (space_tx, space_rx) = create_request_for_space_channel();
        // Match production: true permits migration; false requests cancellation.
        let (cancel_tx, cancel_rx) = watch::channel(true);
        let mut worker = Box::pin(shm_to_backend_transfer(
            HashSet::new(),
            plan,
            ids.iter().cloned().collect(),
            out_rx,
            env.data.shm.clone(),
            env.data.hostmem.clone(),
            env.data.storage.clone(),
            space_rx,
            cancel_rx,
        ));
        // The GPU buffers have not arrived, so the initial scan must queue them.
        assert!(futures::poll!(&mut worker).is_pending());
        for (idx, id) in ids.iter().enumerate() {
            env.fill(id, idx as u8 + 1);
            out_txs[&id.device_id].send(id.clone()).unwrap();
        }
        // Queue both copies without giving their tasks a chance to run yet.
        assert!(futures::poll!(&mut worker).is_pending());
        if cancel {
            cancel_tx.send(false).unwrap();
        } else {
            drop(space_tx);
        }
        // Completion and cancellation must both wait for the queued disk copies.
        assert!(futures::poll!(&mut worker).is_pending());
        tokio::time::timeout(Duration::from_secs(5), worker)
            .await
            .unwrap();
        for (idx, id) in ids.iter().enumerate() {
            assert!(env.data.shm.get_buffer(id).is_none());
            let mut bytes = vec![0; id.size as usize];
            env.data
                .storage
                .load_to_vectored(id, &mut [IoSliceMut::new(&mut bytes)])
                .unwrap();
            assert!(bytes.iter().all(|&byte| byte == idx as u8 + 1));
        }
    }

    #[tokio::test]
    async fn shm_worker_waits_for_parallel_disk_copies() {
        check_worker_waits_for_copies(false).await;
    }

    #[tokio::test]
    async fn shm_worker_drains_parallel_copies_on_cancellation() {
        check_worker_waits_for_copies(true).await;
    }
}
