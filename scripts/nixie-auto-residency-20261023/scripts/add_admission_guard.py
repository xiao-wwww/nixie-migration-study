from pathlib import Path
repo=Path('/home/biubiu/Nixie')
p=repo/'src/daemon/src/runtime/schedule/scheduler.rs'
t=p.read_text()
old='''            let managed_headroom = if let Some(budget) = nixie_common::experimental_residency_budget() {'''
new='''            let pending_allocation = match &incoming_request {
                DeviceRequestArgs::Allocation(request) => request.clone(),
                DeviceRequestArgs::ResidualData(_) => HashMap::new(),
            };
            let managed_headroom = if let Some(budget) = nixie_common::experimental_residency_budget() {'''
assert t.count(old)==1;t=t.replace(old,new)
old='''            task.run().await
        }
        Ok(swap_out)'''
new='''            task.run().await;
            if let Some(budget) = nixie_common::experimental_residency_budget() {
                // This check is at the serialized admission boundary, after
                // migration and before Enable/new allocation. Status snapshots
                // from several actors are not an atomic residency measurement.
                let inventory = collect_all_residuals(
                    control.iter().filter(|(_, handle)| !handle.inst_tx().is_closed())
                        .map(|(pid, handle)| (*pid, handle)).collect::<Vec<_>>().as_slice(),
                    true, (0..MAX_GPUS).map(|i| GlobalDeviceId(i as i32)).collect(),
                ).await;
                if control.iter().any(|(pid, handle)| !handle.inst_tx().is_closed()
                    && !inventory.iter().any(|(seen, _, _, _)| seen == pid)) {
                    return Err(ScheduleError::Unavailable("post-migration residency inventory incomplete".to_string()));
                }
                let mut resident = HashMap::<GlobalDeviceId, u64>::new();
                for (_, data, _, _) in &inventory {
                    for (device, entries) in &data.allocations {
                        *resident.entry(*device).or_default() += entries.iter().map(|e| e.size as u64).sum::<u64>();
                    }
                }
                for index in 0..MAX_GPUS {
                    let device = GlobalDeviceId(index as i32);
                    let actual = resident.get(&device).copied().unwrap_or(0);
                    let pending = pending_allocation.get(&device).copied().unwrap_or(0);
                    if actual.saturating_add(pending) > budget {
                        tracing::error!("RESIDENCY_ADMISSION refused Enable pid={} actual={} pending={} budget={}", incoming_pid, actual, pending, budget);
                        return Err(ScheduleError::Unavailable("residency budget not met after migration".to_string()));
                    }
                    if actual > 0 || pending > 0 {
                        let mut clock = nix::libc::timespec { tv_sec: 0, tv_nsec: 0 };
                        unsafe { nix::libc::clock_gettime(nix::libc::CLOCK_MONOTONIC, &mut clock); }
                        tracing::debug!("NIXIE_EVENT {}", serde_json::json!({
                            "event_type": "residency_admitted", "pid": incoming_pid, "device": device.0,
                            "bytes": actual, "pending_bytes": pending, "budget_bytes": budget,
                            "success": true, "source": null, "destination": "gpu", "duration_ns": null,
                            "allocation_id": null, "monotonic_ns": clock.tv_sec as u64 * 1_000_000_000 + clock.tv_nsec as u64,
                            "timestamp_ns": std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos(),
                            "experiment_mode": "RESIDENCY_BUDGET_PROTOTYPE"
                        }));
                    }
                }
            }
        }
        Ok(swap_out)'''
assert t.count(old)==1;t=t.replace(old,new)
# A process may exit while scheduler holds the process-map lock. Closed actor
# channels are not viable victims and must not inflate a later admission.
t=t.replace('''control.iter().map(|(pid, handle)| (*pid, handle)).collect::<Vec<_>>().as_slice(),''',
'''control.iter().filter(|(_, handle)| !handle.inst_tx().is_closed()).map(|(pid, handle)| (*pid, handle)).collect::<Vec<_>>().as_slice(),''')
t=t.replace('''if inventory.len() != control.len() {''',
'''if control.iter().any(|(pid, handle)| !handle.inst_tx().is_closed()
                    && !inventory.iter().any(|(seen, _, _, _)| seen == pid)) {''')
p.write_text(t)
p=repo/'src/daemon/src/runtime/migration/channel.rs'
p.write_text(p.read_text()+'''

#[cfg(test)]
mod cancellation_tests {
    use super::*;
    #[tokio::test]
    async fn cancelled_source_is_never_backend_ready_data() {
        let device = GlobalDeviceId(0);
        let id = BufferId { pid: 123, device_id: device,
            block_id: nixie_common::shm::PhysicalMemoryHandleId::new(1, std::num::NonZeroU32::new(1).unwrap()),
            size: 2 * 1024 * 1024 };
        let (senders, mut receiver) = create_out_data_ready_channel(&[device],
            HashMap::from([(id.clone(), BufferLocation::HostMem)]));
        senders[&device].cancel(id.clone());
        let (received, _, valid) = receiver.recv().await.unwrap();
        assert_eq!(received, id);
        assert!(!valid);
        drop(senders);
        assert!(receiver.recv().await.is_none());
    }
}
''')
print('SERIALIZED_ADMISSION_GUARD_AND_CANCEL_TEST_ADDED')
