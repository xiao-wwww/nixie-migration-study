"""Apply the explicitly scoped diagnostic extension, preserving unrelated edits."""
from pathlib import Path

root = Path('/home/biubiu/Nixie')

def replace(path, old, new):
    text = path.read_text()
    if text.count(old) != 1:
        raise RuntimeError(f'{path}: expected one match, found {text.count(old)}')
    path.write_text(text.replace(old, new))

p = root / 'src/daemon/src/runtime/schedule/scheduler.rs'
replace(p, '            BufferId, BufferLocation, DataManagerHandle,\n',
        '            BufferId, BufferLocation, DataManagerHandle,\n            execution::{DataMigrationTask, MigrationSpec, MigrationSpecEntry},\n')
replace(p, '                    // TODO: handle error of `res`\n',
        '                    if let Err(error) = &res {\n                        tracing::warn!("Prefetch request rejected: {}", error);\n                    }\n')
old = '''        if prefetch_args
            .list
            .iter()
            .any(|r| matches!(r.from, BufferLocation::Gpu(_)))
        {
            return Err(ScheduleError::InvalidPrefetchRequest(
                "Cannot prefetch from GPU buffers".to_string(),
            ));
        }
'''
new = '''        if prefetch_args
            .list
            .iter()
            .any(|r| matches!(r.from, BufferLocation::Gpu(_)))
        {
            if std::env::var("NIXIE_DIAGNOSTIC_EVICTION").as_deref() != Ok("1") {
                return Err(ScheduleError::InvalidPrefetchRequest(
                    "Cannot prefetch from GPU buffers".to_string(),
                ));
            }
            return self.handle_diagnostic_eviction(prefetch_args).await;
        }
'''
replace(p, old, new)
marker = '    async fn handle_prefetch_request(\n'
method = '''    /// Explicit opt-in diagnostic, not a natural-pressure scheduling policy.
    /// The orchestrator must hold this inactive client on the host until restore.
    async fn handle_diagnostic_eviction(
        &self,
        args: PrefetchArgs,
    ) -> Result<PrefetchResponse, ScheduleError> {
        const MAX_DIAGNOSTIC_BYTES: u64 = 256 * 1024 * 1024;
        let reject = |message: &str| {
            tracing::warn!("DIAGNOSTIC_FORCED eviction rejected: {}", message);
            ScheduleError::InvalidPrefetchRequest(message.to_string())
        };
        if args.list.len() != 1 {
            return Err(reject("diagnostic eviction requires exactly one operation"));
        }
        let req = &args.list[0];
        let BufferLocation::Gpu(device) = req.from else {
            return Err(reject("diagnostic source must be GPU"));
        };
        if req.to != BufferLocation::Shm || req.size == 0 || req.size > MAX_DIAGNOSTIC_BYTES {
            return Err(reject("diagnostic requires GPU->SHM with 0 < requested bytes <= 256 MiB"));
        }
        if matches!(self.active_client, ActiveClientState::Active { pid, .. } if pid == req.pid) {
            return Err(reject("target is active"));
        }
        let control = self.list.write().await;
        let handle = control.get(&req.pid).ok_or_else(|| reject("target is not registered"))?;
        if handle.dev_mapping().real_to_visible(device).is_none() {
            return Err(reject("target does not expose requested GPU"));
        }
        // A Disable acknowledgement follows sidecar device synchronization.
        // Do this before collecting handles; never re-enable here.
        handle.client().schedule(tarpc::context::current(), SchedulingArgs::Disable)
            .await.map_err(|_| reject("target Disable/synchronize RPC failed"))?;
        let (parameter, future) = CallParameter::new(ProcessResidualRequest {
            pid: req.pid,
            on_gpu: true,
            gpu_list: vec![device],
        });
        handle.inst_tx().send(ProcCtlReq::ListProcessResidual(parameter))
            .map_err(|_| reject("target residual request channel closed"))?;
        let residual = future.await.map_err(|_| reject("target residual response missing"))?;
        let mut candidates = residual.allocations.get(&device).cloned().unwrap_or_default();
        candidates.sort_by_key(|entry| entry.handle_idx.idx);
        let mut selected = Vec::new();
        let mut selected_bytes = 0u64;
        for entry in candidates {
            if selected_bytes >= req.size { break; }
            if !entry.on_gpu || selected_bytes + entry.size as u64 > MAX_DIAGNOSTIC_BYTES { continue; }
            selected_bytes += entry.size as u64;
            selected.push(MigrationSpecEntry {
                size: entry.size,
                handle_idx: entry.handle_idx,
                ready_for_pcie_xfer: true,
            });
        }
        if selected_bytes < req.size {
            return Err(reject("insufficient eligible whole handles within diagnostic byte cap"));
        }
        let free_bytes = self.data_manager.shm.free_blocks_count().0 as u64
            * nixie_common::MIN_ALLOCATION_SIZE as u64;
        let headroom = 2 * nixie_common::MAX_ALLOCATION_SIZE as u64;
        if free_bytes <= selected_bytes + headroom {
            return Err(reject("SHM requires selected payload plus more than 256 MiB free headroom"));
        }
        let task = DataMigrationTask::new(
            vec![(req.pid, MigrationSpec { device_map: HashMap::from([(device, selected)]) },
                handle.client(), handle.dev_mapping())],
            None, Vec::new(), Vec::new(), HashMap::new(), Vec::new(), Vec::new(),
            self.data_manager.clone(),
        );
        tracing::debug!("DIAGNOSTIC_FORCED eviction: pid={} device={} requested_bytes={} selected_bytes={} plan={}",
            req.pid, device.0, req.size, selected_bytes, task.json_summary());
        task.run().await;
        tracing::debug!("DIAGNOSTIC_FORCED eviction workers returned for pid={}; verify per-buffer events and correctness", req.pid);
        Ok(PrefetchResponse)
    }

'''
replace(p, marker, method + marker)

p = root / 'src/daemon/src/runtime/migration/execution.rs'
marker = 'macro_rules! warn_on_send_error {\n'
helper = '''// Opt-in observation only. CLOCK_MONOTONIC shares the Linux clock domain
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
        "experiment_mode": if std::env::var("NIXIE_DIAGNOSTIC_EVICTION").as_deref() == Ok("1")
            { "DIAGNOSTIC_FORCED_ENABLED" } else { "standard" },
    });
    tracing::debug!("NIXIE_EVENT {}", event);
    monotonic
}

'''
replace(p, marker, helper + marker)
replace(p, '        let _ = futures::future::join_all(task_handles).await;\n',
'''        let worker_results = futures::future::join_all(task_handles).await;
        for result in worker_results {
            if let Err(error) = result {
                tracing::error!("Migration worker failed: {}", error);
            }
        }
''')
old = '''            // Send migration request to the source process
            if let Ok(resp) = rpc_client.migrate(tarpc::context::current(), args).await {
                // Rx may close early if the client is requiring space for allocation
                let _ = gpu_mem_token_tx.send(resp);
                // Rx may close early if no shm to backend transfer is needed
                let _ = out_data_ready_tx.send(src_buffer_id);
            } else {
                tracing::warn!("Failed to complete D2H migration RPC to source process");
            }
'''
new = '''            // Send migration request to the source process
            let event_start = migration_event("start", &src_buffer_id, "gpu", "shm", None, None, None, None);
            match rpc_client.migrate(tarpc::context::current(), args).await {
                Ok(resp) => {
                    let (bytes, success, error) = match resp {
                        MigrationResponse::Success { size, .. } => (Some(size), Some(true), None),
                        MigrationResponse::AlreadyFreed { .. } => (None, Some(false), Some("AlreadyFreed")),
                    };
                    migration_event("end", &src_buffer_id, "gpu", "shm", event_start, bytes, success, error);
                    // Preserve existing token and readiness behavior.
                    let _ = gpu_mem_token_tx.send(resp);
                    let _ = out_data_ready_tx.send(src_buffer_id);
                }
                Err(error) => {
                    migration_event("end", &src_buffer_id, "gpu", "shm", event_start, None, Some(false), Some(&error.to_string()));
                    tracing::warn!("Failed to complete D2H migration RPC to source process");
                }
            }
'''
replace(p, old, new)
old = '''    if rpc_client
        .migrate(tarpc::context::current(), args)
        .await
        .is_ok()
    {
        shm_buffer_mgr
            .release(&buffer_id)
            .expect("Failed to release buffer after migration");
    } else {
        tracing::warn!("Failed to complete H2D migration RPC to destination process");
    }
'''
new = '''    let event_start = migration_event("start", &buffer_id, "shm", "gpu", None, None, None, None);
    match rpc_client.migrate(tarpc::context::current(), args).await {
        Ok(response) => {
            let (bytes, success, error) = match response {
                MigrationResponse::Success { size, .. } => (Some(size), Some(true), None),
                MigrationResponse::AlreadyFreed { .. } => (None, Some(false), Some("AlreadyFreed")),
            };
            migration_event("end", &buffer_id, "shm", "gpu", event_start, bytes, success, error);
            shm_buffer_mgr.release(&buffer_id).expect("Failed to release buffer after migration");
        }
        Err(error) => {
            migration_event("end", &buffer_id, "shm", "gpu", event_start, None, Some(false), Some(&error.to_string()));
            tracing::warn!("Failed to complete H2D migration RPC to destination process");
        }
    }
'''
replace(p, old, new)
replace(p, '''    for buffer_id in host_mem_to_shm {
        check_cancellation!(cancel_rx);

''', '''    for buffer_id in host_mem_to_shm {
        check_cancellation!(cancel_rx);
        let event_source = match &backend_mgr { BackendManager::HostMem(_) => "hostmem", BackendManager::Storage(_) => "storage" };
        let event_start = migration_event("start", &buffer_id, event_source, "shm", None, None, None, None);

''')
replace(p, '        moved_cnt += 1;\n', '''        migration_event("end", &buffer_id, event_source, "shm", event_start, Some(buffer_id.size as u64), Some(true), None);
        moved_cnt += 1;
''')
replace(p, '''    let blocks = shm_buffer_mgr
        .get_buffer(buffer_id)
        .ok_or_else(|| HybridBufferError::NoBufferId(buffer_id.clone()))?;
''', '''    let event_destination = if target_loc == BufferLocation::HostMem { "hostmem" } else { "storage" };
    let event_start = migration_event("start", buffer_id, "shm", event_destination, None, None, None, None);
    let blocks = shm_buffer_mgr
        .get_buffer(buffer_id)
        .ok_or_else(|| HybridBufferError::NoBufferId(buffer_id.clone()))?;
''')
replace(p, '''    Ok(target_loc)
}

fn check_location''', '''    let actual_destination = if target_loc == BufferLocation::HostMem { "hostmem" } else { "storage" };
    migration_event("end", buffer_id, "shm", actual_destination, event_start, Some(buffer_id.size as u64), Some(true), None);
    Ok(target_loc)
}

fn check_location''')
print('diagnostic scheduler and structured migration instrumentation applied')
