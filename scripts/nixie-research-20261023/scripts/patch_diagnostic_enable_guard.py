from pathlib import Path
p = Path('/home/biubiu/Nixie/src/daemon/src/runtime/schedule/scheduler.rs')
text = p.read_text()
marker = '        let client = self.sched_queue.get_client_mut_or_insert(incoming_pid);\n'
addition = '''        if std::env::var("NIXIE_DIAGNOSTIC_EVICTION").as_deref() == Ok("1") {
            // Worker/RPC failures do not propagate from DataMigrationTask::run.
            // Never Enable an evicted diagnostic client while any handle is
            // still off GPU, including a failed or partial explicit restore.
            let handle = control.get(&incoming_pid)
                .ok_or(ScheduleError::InvalidClient(incoming_pid))?;
            let (parameter, future) = CallParameter::new(ProcessResidualRequest {
                pid: incoming_pid, on_gpu: false,
                gpu_list: (0..MAX_GPUS).map(|index| GlobalDeviceId(index as i32)).collect(),
            });
            handle.inst_tx().send(ProcCtlReq::ListProcessResidual(parameter))
                .map_err(|_| ScheduleError::Unavailable("diagnostic pre-enable residual channel closed".to_string()))?;
            let residual = future.await
                .map_err(|_| ScheduleError::Unavailable("diagnostic pre-enable residual response missing".to_string()))?;
            if residual.allocations.values().any(|entries| !entries.is_empty()) {
                tracing::error!("DIAGNOSTIC_FORCED refused Enable for pid={} because off-GPU residual handles remain", incoming_pid);
                return Err(ScheduleError::Unavailable("diagnostic restore incomplete; refusing Enable".to_string()));
            }
        }

'''
assert text.count(marker) == 1
p.write_text(text.replace(marker, addition + marker))
print('diagnostic fresh residual check now blocks Enable after incomplete restore')
