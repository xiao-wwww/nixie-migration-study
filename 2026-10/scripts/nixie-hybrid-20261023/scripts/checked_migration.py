"""Add per-migration checked failure propagation; no scheduler edits."""
from pathlib import Path
repo=Path('/home/biubiu/Nixie')
p=repo/'src/daemon/src/runtime/migration/execution.rs'
t=p.read_text()
assert 'pub async fn run_checked' not in t
def change(old,new,count=1):
    global t
    if t.count(old)!=count:raise RuntimeError((t.count(old),count,old[:110]))
    t=t.replace(old,new)
change('    sync::Arc,','    sync::{Arc, Mutex},\n    future::Future,\n    panic::AssertUnwindSafe,')
change('use itertools::Itertools;','use itertools::Itertools;\nuse futures::FutureExt;')
insert=r'''
#[derive(Default)]
struct MigrationAudit {
    errors: Mutex<Vec<String>>,
    cancellation: Mutex<Option<watch::Sender<bool>>>,
}

tokio::task_local! { static MIGRATION_AUDIT: Arc<MigrationAudit>; }

fn migration_failure(error: impl Into<String>) {
    let error = error.into();
    let _ = MIGRATION_AUDIT.try_with(|audit| {
        let mut errors = audit.errors.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        let first = errors.is_empty();
        if errors.len() < 32 { errors.push(error); }
        drop(errors);
        if first {
            if let Some(cancel) = audit.cancellation.lock().unwrap_or_else(|poisoned| poisoned.into_inner()).as_ref() {
                let _ = cancel.send(false);
            }
        }
    });
}

/// Tokio task locals are not inherited by spawned workers. Carry this one
/// explicitly, and close the cancellation gate immediately on any worker panic.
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
    // Capture before spawning: the child has no inherited task-local context.
    let audit = MIGRATION_AUDIT.try_with(Arc::clone).ok();
    tokio::spawn(async move {
        match audit {
            Some(audit) => MIGRATION_AUDIT.scope(audit, migration_scope(future)).await,
            None => migration_scope(future).await,
        }
    })
}

fn response_matches(buffer: &BufferId, device: ProcessLocalDeviceId, response: &MigrationResponse) -> bool {
    match response {
        MigrationResponse::Success { handle_idx, device: actual, size }
        | MigrationResponse::AlreadyFreed { handle_idx, device: actual, size } =>
            *handle_idx == buffer.block_id && *actual == device && *size == buffer.size as u64,
    }
}

'''
change('// Opt-in observation only.',insert+'// Opt-in observation only.')
change('''    pub async fn run(mut self) {''','''    pub async fn run(self) {
        if let Err(error) = self.run_checked().await {
            tracing::error!("Migration task failed: {}", error);
        }
    }

    /// A successful result means all workers drained and no observed operation
    /// failed. It does not turn cancelled/AlreadyFreed buffers into real copies.
    pub async fn run_checked(self) -> Result<(), String> {
        let audit = Arc::new(MigrationAudit::default());
        MIGRATION_AUDIT.scope(audit.clone(), migration_scope(self.run_inner())).await;
        let errors = audit.errors.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        if errors.is_empty() { Ok(()) } else { Err(errors.join("; ")) }
    }

    async fn run_inner(mut self) {''')
change('''        let (cancel_tx, cancel_rx) = watch::channel(true);''','''        let (cancel_tx, cancel_rx) = watch::channel(true);
        let _ = MIGRATION_AUDIT.try_with(|audit| {
            *audit.cancellation.lock().unwrap_or_else(|poisoned| poisoned.into_inner()) = Some(cancel_tx.clone());
        });''')
# Replace only worker creation; leave the helper's actual tokio spawn unchanged.
start=t.index('    async fn run_inner')
t=t[:start]+t[start:].replace('tokio::spawn(', 'migration_spawn(')
change('''                tracing::error!("Migration worker failed: {}", error);''','''                migration_failure(format!("Migration worker failed: {}", error));
                tracing::error!("Migration worker failed: {}", error);''')
change('''            let _ = h2d_handle.await;''','''            if let Err(error) = h2d_handle.await {
                migration_failure(format!("H2D worker failed: {}", error));
                tracing::error!("H2D worker failed: {}", error);
            }''')
change('''                tracing::info!("Cancellation received; aborting migration task");''','''                migration_failure("migration cancelled before all operations completed");
                tracing::info!("Cancellation received; aborting migration task");''')
change('''        if $cancel_rx.has_changed().is_ok_and(|v| v) {
            return;''','''        if $cancel_rx.has_changed().is_ok_and(|v| v) {
            migration_failure("migration cancelled before all operations completed");
            return;''')
change('''                Ok(resp) => {
                    if matches!''','''                Ok(resp) => {
                    if !response_matches(&src_buffer_id, device, &resp) {
                        migration_failure(format!("D2H response identity/size mismatch for {:?}", src_buffer_id));
                        out_data_ready_tx.cancel(src_buffer_id.clone());
                        drop(guard);
                        let _ = shm_coor.shm_buffer_manager().release(&src_buffer_id);
                        continue;
                    }
                    if matches!''')
change('''                    tracing::warn!("Failed to complete D2H migration RPC to live source process");''','''                    migration_failure(format!("D2H RPC failed for live source {}: {}", out_from_gpu_pid, error));
                    tracing::warn!("Failed to complete D2H migration RPC to live source process");
                    out_data_ready_tx.cancel(src_buffer_id.clone());
                    drop(guard);
                    let _ = shm_coor.shm_buffer_manager().release(&src_buffer_id);
                    continue;''')
change('''            tracing::warn!("Buffer ID {:?} not found in shm buffer manager", buf_id);''','''            migration_failure(format!("Missing SHM buffer for H2D: {:?}", buf_id));
            tracing::warn!("Buffer ID {:?} not found in shm buffer manager", buf_id);''')
change('''                    tracing::warn!("Received unexpected buffer ID to H2D: {:?}", buffer_id);''','''                    migration_failure(format!("Unexpected H2D readiness for {:?}", buffer_id));
                    tracing::warn!("Received unexpected buffer ID to H2D: {:?}", buffer_id);''')
change('''                if dst_processed != dst_count || pending_processed != pending_count {
                    tracing::warn!(''','''                if dst_processed != dst_count || pending_processed != pending_count {
                    if nixie_common::general::process_is_alive(dst_pid) {
                        migration_failure(format!("H2D incomplete for live destination {}", dst_pid));
                    }
                    tracing::warn!(''')
change('''        .ok_or(buffer_id.clone())?;''','''        .ok_or_else(|| {
            migration_failure(format!("Missing H2D source data for {:?}", buffer_id));
            buffer_id.clone()
        })?;''')
change('''        Ok(response) => {
            let (bytes, success, error) = match response {''','''        Ok(response) => {
            if !response_matches(&buffer_id, dst_device, &response) {
                migration_failure(format!("H2D response identity/size mismatch for {:?}", buffer_id));
                return Err(buffer_id);
            }
            if matches!(response, MigrationResponse::AlreadyFreed { .. }) {
                migration_event("cancelled", &buffer_id, "shm", "gpu", event_start,
                    None, None, Some("AlreadyFreed: no copy performed"));
                shm_buffer_mgr.release(&buffer_id).map_err(|_| buffer_id.clone())?;
                return Ok(());
            }
            let (bytes, success, error) = match response {''')
change('''            tracing::warn!("Failed to complete H2D migration RPC to destination process");''','''            let deadline = std::time::Instant::now() + std::time::Duration::from_millis(1200);
            while nixie_common::general::process_is_alive(buffer_id.pid) && std::time::Instant::now() < deadline {
                tokio::time::sleep(std::time::Duration::from_millis(10)).await;
            }
            if !nixie_common::general::process_is_alive(buffer_id.pid) {
                migration_event("cancelled", &buffer_id, "shm", "gpu", event_start,
                    None, None, Some("ProcessExited: no copy confirmed"));
                let _ = shm_buffer_mgr.release(&buffer_id);
                return Ok(());
            }
            migration_failure(format!("H2D RPC failed for live destination {}: {}", buffer_id.pid, error));
            tracing::warn!("Failed to complete H2D migration RPC to destination process");
            return Err(buffer_id);''')
change('''                tracing::info!("Cancellation received; aborting shm to backend migration task");''','''                migration_failure("SHM to backend migration cancelled before completion");
                tracing::info!("Cancellation received; aborting shm to backend migration task");''')
change('''                    None => continue,
                }
            }
            res = req_for_shm_rx.listen()''','''                    None => {
                        migration_failure(format!("D2H readiness channel closed with {} missing planned buffers", next_shm_handling.len()));
                        break;
                    },
                }
            }
            res = req_for_shm_rx.listen()''')
# JoinSet inherits no task locals, so capture while scheduling each copy.
change('''        pending_copies.spawn(async move {
            let location''','''        let audit = MIGRATION_AUDIT.try_with(Arc::clone).ok();
        pending_copies.spawn(async move {
            let copy = async move {
            let location''')
change('''            buf_id.get_allocation_count()
        });''','''            buf_id.get_allocation_count()
            };
            match audit {
                Some(audit) => MIGRATION_AUDIT.scope(audit, migration_scope(copy)).await,
                None => migration_scope(copy).await,
            }
        });''')
change('''        tracing::warn!(
            "Received unexpected buffer ID to {:?}: {:?}",''','''        migration_failure(format!("Unexpected backend-ready buffer {:?}", buf_id));
        tracing::warn!(
            "Received unexpected buffer ID to {:?}: {:?}",''')
change('''                tracing::warn!(
                    "No buffer can be released to satisfy shm space request {:?} for pid {:?}",''','''                migration_failure("No eligible SHM buffer can satisfy a GPU reservation");
                tracing::warn!(
                    "No buffer can be released to satisfy shm space request {:?} for pid {:?}",''')
change('''        let Some(buf) = hostmem_mgr.pop_buffer(&buffer_id) else {
            tracing::warn!(''','''        let Some(buf) = hostmem_mgr.pop_buffer(&buffer_id) else {
            migration_failure(format!("Missing HostMem source data for {:?}", buffer_id));
            tracing::warn!(''')
change('''        let Some(mut buf) = hostmem_mgr.allocate_empty_buffer(buffer_id.size as usize) else {
            tracing::warn!(''','''        let Some(mut buf) = hostmem_mgr.allocate_empty_buffer(buffer_id.size as usize) else {
            migration_failure(format!("HostMem allocation failed for {:?}", buffer_id));
            tracing::warn!(''')
# Channel failure means required readiness was never delivered. No success is
# inferred from simply finishing the producer worker.
change('''            tracing::warn!("Failed to send on channel: {}", stringify!($res));''','''            migration_failure(format!("Migration readiness channel send failed: {}", stringify!($res)));
            tracing::warn!("Failed to send on channel: {}", stringify!($res));''')
p.write_text(t)
print('CHECKED_MIGRATION_DAEMON_APPLIED')
