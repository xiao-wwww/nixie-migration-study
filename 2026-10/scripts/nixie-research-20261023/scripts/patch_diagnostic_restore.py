from pathlib import Path
p = Path('/home/biubiu/Nixie/src/daemon/src/runtime/schedule/scheduler.rs')
text = p.read_text()
begin = text.index('    /// Explicit opt-in diagnostic, not a natural-pressure scheduling policy.')
end = text.index('    async fn handle_prefetch_request(', begin)
text = text[:begin] + '''    /// Explicit opt-in diagnostic, not a natural-pressure scheduling policy.
    /// The orchestrator must hold this inactive client on the host until restore.
    async fn handle_diagnostic_transfer(
        &self,
        args: PrefetchArgs,
    ) -> Result<PrefetchResponse, ScheduleError> {
        const MAX_DIAGNOSTIC_BYTES: u64 = 256 * 1024 * 1024;
        let reject = |message: &str| {
            tracing::warn!("DIAGNOSTIC_FORCED transfer rejected: {}", message);
            ScheduleError::InvalidPrefetchRequest(message.to_string())
        };
        if args.list.len() != 1 {
            return Err(reject("diagnostic transfer requires exactly one operation"));
        }
        let req = &args.list[0];
        let (device, eviction) = match (req.from, req.to) {
            (BufferLocation::Gpu(device), BufferLocation::Shm) => (device, true),
            (BufferLocation::Shm, BufferLocation::Gpu(device)) => (device, false),
            _ => return Err(reject("diagnostic requires GPU->SHM or SHM->GPU")),
        };
        if req.size == 0 || req.size > MAX_DIAGNOSTIC_BYTES {
            return Err(reject("diagnostic requires 0 < requested bytes <= 256 MiB"));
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
            on_gpu: eviction,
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
            if entry.on_gpu != eviction || selected_bytes + entry.size as u64 > MAX_DIAGNOSTIC_BYTES { continue; }
            let buffer = BufferId { pid: req.pid, device_id: device, block_id: entry.handle_idx, size: entry.size };
            if !eviction && self.data_manager.shm.get_buffer(&buffer).is_none() { continue; }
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
        let headroom = 2 * nixie_common::MAX_ALLOCATION_SIZE as u64;
        if eviction {
            let free_bytes = self.data_manager.shm.free_blocks_count().0 as u64
                * nixie_common::MIN_ALLOCATION_SIZE as u64;
            if free_bytes <= selected_bytes + headroom {
                return Err(reject("SHM requires selected payload plus more than 256 MiB free headroom"));
            }
        } else {
            let nvml_device = crate::staticly::get_nvml().device_by_index(device.0 as u32)
                .map_err(|_| reject("cannot query physical GPU free memory"))?;
            let free_bytes = nvml_device.memory_info()
                .map_err(|_| reject("cannot query physical GPU free memory"))?.free;
            if free_bytes <= selected_bytes + headroom {
                return Err(reject("GPU restore requires selected payload plus more than 256 MiB free headroom"));
            }
        }
        let transfer = (req.pid, MigrationSpec { device_map: HashMap::from([(device, selected)]) },
            handle.client(), handle.dev_mapping());
        let (out, incoming) = if eviction { (vec![transfer], None) } else { (Vec::new(), Some(transfer)) };
        let task = DataMigrationTask::new(out, incoming,
            Vec::new(), Vec::new(), HashMap::new(), Vec::new(), Vec::new(), self.data_manager.clone());
        tracing::debug!("DIAGNOSTIC_FORCED transfer: pid={} device={} from={:?} to={:?} requested_bytes={} selected_bytes={} plan={}",
            req.pid, device.0, req.from, req.to, req.size, selected_bytes, task.json_summary());
        task.run().await;
        tracing::debug!("DIAGNOSTIC_FORCED transfer workers returned for pid={}; verify per-buffer events and correctness", req.pid);
        Ok(PrefetchResponse)
    }

''' + text[end:]
text = text.replace('self.handle_diagnostic_eviction(prefetch_args).await', 'self.handle_diagnostic_transfer(prefetch_args).await')
marker = '''        let (gpu_req, other_req) = prefetch_args
'''
text = text.replace(marker, '''        if std::env::var("NIXIE_DIAGNOSTIC_EVICTION").as_deref() == Ok("1")
            && prefetch_args.list.len() == 1
            && matches!(prefetch_args.list[0].from, BufferLocation::Shm)
            && matches!(prefetch_args.list[0].to, BufferLocation::Gpu(_))
        {
            return self.handle_diagnostic_transfer(prefetch_args).await;
        }

''' + marker)
old = '''            .await?;
        }

        let client = self.sched_queue.get_client_mut_or_insert(incoming_pid);
'''
new = '''            .await?;
        } else if std::env::var("NIXIE_DIAGNOSTIC_EVICTION").as_deref() == Ok("1") {
            // Prefetch clears LastActive. In diagnostic mode, guard against
            // enabling an idle evicted client with residual unmapped handles.
            // The normal planner uses actual physical free space for restore.
            swap_out = Self::perform_migration(
                incoming_pid, -1, None, mem_req, &control, self.data_manager.clone(),
            ).await?;
        }

        let client = self.sched_queue.get_client_mut_or_insert(incoming_pid);
'''
assert text.count(old) == 1
text = text.replace(old, new)
p.write_text(text)
print('bounded diagnostic restore plus before-enable diagnostic safety guard applied')
