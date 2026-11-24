from pathlib import Path
repo=Path('/home/biubiu/Nixie')

p=repo/'src/common/src/general.rs'
p.write_text(p.read_text()+'''

/// Conservative Linux liveness check: zombies have already released GPU data.
pub fn process_is_alive(pid: i32) -> bool {
    match std::fs::read_to_string(format!("/proc/{}/stat", pid)) {
        Ok(stat) => stat.rsplit_once(')').is_none_or(|(_, rest)| {
            !matches!(rest.split_whitespace().next(), Some("Z" | "X"))
        }),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => false,
        Err(_) => true,
    }
}

#[cfg(test)]
mod process_liveness_tests {
    #[test]
    fn current_process_lives_and_nonexistent_pid_does_not() {
        assert!(super::process_is_alive(std::process::id() as i32));
        assert!(!super::process_is_alive(i32::MAX));
    }
}
''')
p=repo/'src/daemon/src/runtime/migration/execution.rs';t=p.read_text()
old='''                Err(error) => {
                    migration_event("end", &src_buffer_id, "gpu", "shm", event_start, None, Some(false), Some(&error.to_string()));
                    tracing::warn!("Failed to complete D2H migration RPC to source process");
                }'''
new='''                Err(error) => {
                    // Connection closure during normal CUDA/runtime exit is a
                    // cancellation only after the OS confirms process death.
                    let deadline = std::time::Instant::now() + std::time::Duration::from_millis(1200);
                    while nixie_common::general::process_is_alive(out_from_gpu_pid)
                        && std::time::Instant::now() < deadline {
                        tokio::time::sleep(std::time::Duration::from_millis(10)).await;
                    }
                    if !nixie_common::general::process_is_alive(out_from_gpu_pid) {
                        migration_event("cancelled", &src_buffer_id, "gpu", "shm", event_start,
                            None, None, Some("ProcessExited: no copy performed"));
                        let _ = gpu_mem_token_tx.send(MigrationResponse::AlreadyFreed {
                            handle_idx: src_buffer_id.block_id,
                            device, size: src_buffer_id.size as u64,
                        });
                        out_data_ready_tx.cancel(src_buffer_id.clone());
                        drop(guard);
                        let _ = shm_coor.shm_buffer_manager().release(&src_buffer_id);
                        continue;
                    }
                    migration_event("end", &src_buffer_id, "gpu", "shm", event_start, None, Some(false), Some(&error.to_string()));
                    tracing::warn!("Failed to complete D2H migration RPC to live source process");
                }'''
assert t.count(old)==1;t=t.replace(old,new);p.write_text(t)

p=repo/'src/daemon/src/runtime/schedule/scheduler.rs';t=p.read_text()
t=t.replace('.filter(|(_, handle)| !handle.inst_tx().is_closed())',
'''.filter(|(pid, handle)| !handle.inst_tx().is_closed() && nixie_common::general::process_is_alive(**pid))''')
t=t.replace('''!handle.inst_tx().is_closed()
                    && !inventory''',
'''!handle.inst_tx().is_closed() && nixie_common::general::process_is_alive(*pid)
                    && !inventory''')
old='''            let managed_headroom = if let Some(budget) = nixie_common::experimental_residency_budget() {'''
new='''            let mut others = others;
            if nixie_common::experimental_residency_budget().is_some() {
                others.retain(|(pid, _, _, _)| nixie_common::general::process_is_alive(*pid));
            }
            let managed_headroom = if let Some(budget) = nixie_common::experimental_residency_budget() {'''
assert t.count(old)==1;t=t.replace(old,new);p.write_text(t)
print('CONFIRMED_EXIT_CANCELLATION_ADDED')
