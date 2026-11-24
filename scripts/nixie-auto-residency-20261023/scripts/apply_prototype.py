"""Apply the opt-in admission experiment, preserving an exact pre-change diff."""
from pathlib import Path
import subprocess

repo=Path('/home/biubiu/Nixie')
out=Path('/home/biubiu/nixie-experiments/auto-residency-20261023/env')
out.mkdir(parents=True,exist_ok=True)
subprocess.run(['git','diff','--no-ext-diff','HEAD'],cwd=repo,stdout=(out/'before.patch').open('w'),check=True)

def change(name,old,new):
    p=repo/name
    text=p.read_text()
    if text.count(old)!=1:raise RuntimeError(f'{name}: expected unique context, got {text.count(old)}')
    p.write_text(text.replace(old,new))

p=repo/'src/common/src/constant.rs'
if 'experimental_residency_budget' in p.read_text():raise RuntimeError('Prototype already present')
p.write_text(p.read_text()+'''
/// Experimental per-GPU, cross-process VMM residency budget. This is separate
/// from each process's logical allocation cap. Absent means original behavior.
pub fn experimental_residency_budget() -> Option<u64> {
    static BUDGET: std::sync::OnceLock<Option<u64>> = std::sync::OnceLock::new();
    *BUDGET.get_or_init(|| std::env::var("NIXIE_RESIDENCY_BUDGET_MIB").ok().map(|raw| {
        parse_residency_budget(&raw).expect("NIXIE_RESIDENCY_BUDGET_MIB must be an even integer from 64 through 4096")
    }))
}

fn parse_residency_budget(raw: &str) -> Result<u64, ()> {
    let mib = raw.parse::<u64>().map_err(|_| ())?;
    if !(64..=4096).contains(&mib) || mib % 2 != 0 { return Err(()); }
    Ok(mib * 1024 * 1024)
}

/// Physical free space retains its original 256 MiB safety margin. The tiny
/// experimental managed budget does not lose this margin a second time.
pub fn residency_eviction_bytes(requested: u64, physical_free: u64, managed_headroom: u64) -> u64 {
    let safe_free = physical_free.saturating_sub(2 * MAX_ALLOCATION_SIZE as u64);
    requested.saturating_sub(safe_free.min(managed_headroom))
}

#[cfg(test)]
mod residency_tests {
    use super::*;
    const M: u64 = 1024 * 1024;
    #[test]
    fn budget_input_is_bounded_and_aligned() {
        assert_eq!(parse_residency_budget("256"), Ok(256*M));
        for raw in ["", "0", "63", "65", "4098", "256m", "-1"] {
            assert_eq!(parse_residency_budget(raw), Err(()));
        }
    }
    #[test]
    fn admission_preserves_physical_margin_and_uses_budget_headroom() {
        assert_eq!(residency_eviction_bytes(32*M, 4096*M, 56*M), 0);
        assert_eq!(residency_eviction_bytes(80*M, 4096*M, 56*M), 24*M);
        assert_eq!(residency_eviction_bytes(16*M, 4096*M, 0), 16*M);
        assert_eq!(residency_eviction_bytes(16*M, 264*M, 100*M), 8*M);
        assert_eq!(residency_eviction_bytes(16*M, 200*M, 100*M), 16*M);
    }
}
''')

change('src/sidecar/src/intercept.rs',
'''    init_memory_for_device(device_id);

    // round up the size to the nearest multiple of MIN_ALLOCATION_SIZE
    let rounded_up_size = (size + MIN_ALLOCATION_SIZE - 1) & !(MIN_ALLOCATION_SIZE - 1);
''',
'''    // Admission must happen before taking the allocation-table IPC mutex:
    // the daemon needs that table to measure residency and plan safe eviction.
    let rounded_up_size = (size + MIN_ALLOCATION_SIZE - 1) & !(MIN_ALLOCATION_SIZE - 1);
    if let Some(budget) = nixie_common::experimental_residency_budget() {
        let logical = CURRENT_ALLOCATION_SIZE[device_id as usize]
            .load(std::sync::atomic::Ordering::Relaxed);
        if logical.saturating_add(rounded_up_size as u64) > budget {
            return cudaError_enum::CUDA_ERROR_OUT_OF_MEMORY;
        }
        SCHED_CTL.pause_then_require_memory(
            LaunchType::Malloc,
            Box::new(nixie_common::MemoryRequest {
                mem_req: std::array::from_fn(|index| if index == device_id as usize {
                    (ProcessLocalDeviceId(device_id), vec![rounded_up_size as u64])
                } else { (ProcessLocalDeviceId(0), Vec::new()) }),
            }),
        );
    }
    init_memory_for_device(device_id);
''')
change('src/sidecar/src/intercept.rs',
'''        require_reserved_memory(CUDA_CONTROL_PLANE_RESERVATION_SIZE, device_id);
    }
    res
}

#[allow(non_snake_case)]
#[unsafe(no_mangle)]
pub extern "C" fn cudaFree''',
'''        if nixie_common::experimental_residency_budget().is_none() {
            require_reserved_memory(CUDA_CONTROL_PLANE_RESERVATION_SIZE, device_id);
        }
    }
    res
}

#[allow(non_snake_case)]
#[unsafe(no_mangle)]
pub extern "C" fn cudaFree''')
change('src/sidecar/src/memory/mod.rs',
'''if res == cudaError_enum::CUDA_ERROR_OUT_OF_MEMORY && !has_requested_reservation {''',
'''if res == cudaError_enum::CUDA_ERROR_OUT_OF_MEMORY && !has_requested_reservation
                && nixie_common::experimental_residency_budget().is_none() {''')

# Status metadata must not block ProcessControl while waiting for the scheduler:
# scheduler itself may be waiting for this actor's ListProcessResidual response.
change('src/daemon/src/runtime/proc_ctl.rs',
'''                let (state, priority) = match call_fut.await {
                    Some(x) => (x.state, x.priority),
                    None => (None, None),
                };
                param.ret(ProcessMetadata {
                    pid: self.peer_pid,
                    state,
                    priority,
                    allocations,
                });''',
'''                let pid = self.peer_pid;
                tokio::spawn(async move {
                    let (state, priority) = match call_fut.await {
                        Some(x) => (x.state, x.priority),
                        None => (None, None),
                    };
                    param.ret(ProcessMetadata { pid, state, priority, allocations });
                });''')

path='src/daemon/src/runtime/migration/migration_plan.rs'
change(path,
'''    let profiling_timestamp_start = std::time::Instant::now();
    let mut out_of_gpu_list = Vec::new();''',
'''    realtime_migrate_task_with_headroom(into_gpu, out_from_gpu, data_manager, with_free_memory, None)
}

/// The explicit headroom is for the opt-in managed-residency experiment only.
pub(crate) fn realtime_migrate_task_with_headroom<Client, Handle>(
    into_gpu: (i32, DeviceRequestArgs, Client, Arc<DeviceOrdinalMapping>),
    mut out_from_gpu: Vec<(i32, ProcessResidualData, Client, Arc<DeviceOrdinalMapping>)>,
    data_manager: Handle,
    with_free_memory: bool,
    managed_headroom: Option<HashMap<GlobalDeviceId, u64>>,
) -> Option<DataMigrationTask<Client, Handle>>
where Client: Clone, Handle: AbstractDataHandle,
{
    let profiling_timestamp_start = std::time::Instant::now();
    let mut out_of_gpu_list = Vec::new();''')
change(path,
'''                    let required_size = sum_size.saturating_sub(free_space);
                    (*id, required_size)''',
'''                    let free_space = managed_headroom.as_ref()
                        .map_or(free_space, |map| free_space.min(map.get(id).copied().unwrap_or(0)));
                    let required_size = sum_size.saturating_sub(free_space);
                    (*id, required_size)''')
change(path,
'''            DeviceRequestArgs::Allocation(allocation) => allocation.clone(),''',
'''            DeviceRequestArgs::Allocation(allocation) => if let Some(headroom) = &managed_headroom {
                allocation.iter().map(|(device, requested)| (*device,
                    nixie_common::residency_eviction_bytes(*requested,
                        gpu_free_space.get(device).copied().unwrap_or(0),
                        headroom.get(device).copied().unwrap_or(0)))).collect()
            } else { allocation.clone() },''')

path='src/daemon/src/runtime/schedule/scheduler.rs'
change(path,
'''                realtime_migrate_task,
''',
'''                realtime_migrate_task, realtime_migrate_task_with_headroom,
''')
change(path,
'''        } else if std::env::var("NIXIE_DIAGNOSTIC_EVICTION").as_deref() == Ok("1") {''',
'''        } else if std::env::var("NIXIE_DIAGNOSTIC_EVICTION").as_deref() == Ok("1")
            || nixie_common::experimental_residency_budget().is_some() {''')
change(path,
'''        if std::env::var("NIXIE_DIAGNOSTIC_EVICTION").as_deref() == Ok("1") {
            // Worker/RPC failures''',
'''        if std::env::var("NIXIE_DIAGNOSTIC_EVICTION").as_deref() == Ok("1")
            || nixie_common::experimental_residency_budget().is_some() {
            // Worker/RPC failures''')
change(path,
'''        if incoming_pid != active_pid || mem_req.is_some() {
            // get info''',
'''        if incoming_pid != active_pid || mem_req.is_some()
            || nixie_common::experimental_residency_budget().is_some() {
            // get info''')
change(path,
'''            let Some(task) = realtime_migrate_task(
                (
                    incoming_pid,
                    incoming_request,
                    new_handle.client(),
                    new_handle.dev_mapping(),
                ),
                others,
                data_manager,
                true,
            ) else {''',
'''            let managed_headroom = if let Some(budget) = nixie_common::experimental_residency_budget() {
                // Include the incoming process's already-resident handles as well
                // as every donor. Sidecar admission sends before taking its table.
                let inventory = collect_all_residuals(
                    control.iter().map(|(pid, handle)| (*pid, handle)).collect::<Vec<_>>().as_slice(),
                    true, (0..MAX_GPUS).map(|index| GlobalDeviceId(index as i32)).collect(),
                ).await;
                if inventory.len() != control.len() {
                    return Err(ScheduleError::Unavailable("incomplete residency inventory; admission refused".to_string()));
                }
                let mut resident = HashMap::<GlobalDeviceId, u64>::new();
                for (_, data, _, _) in &inventory {
                    for (device, entries) in &data.allocations {
                        *resident.entry(*device).or_default() += entries.iter().map(|e| e.size as u64).sum::<u64>();
                    }
                }
                let headroom = (0..MAX_GPUS).map(|index| {
                    let device = GlobalDeviceId(index as i32);
                    (device, budget.saturating_sub(resident.get(&device).copied().unwrap_or(0)))
                }).collect();
                tracing::debug!("RESIDENCY_ADMISSION pid={} budget_bytes={} resident_bytes={:?} headroom={:?} request={:?}",
                    incoming_pid, budget, resident, headroom, incoming_request);
                Some(headroom)
            } else { None };
            let Some(task) = realtime_migrate_task_with_headroom(
                (incoming_pid, incoming_request, new_handle.client(), new_handle.dev_mapping()),
                others, data_manager, true, managed_headroom,
            ) else {''')

# Distinguish real automatic prototype events from manual diagnostic controls.
change('src/daemon/src/runtime/migration/execution.rs',
'''{ "DIAGNOSTIC_FORCED_ENABLED" } else { "standard" },''',
'''{ "DIAGNOSTIC_FORCED_ENABLED" }
            else if nixie_common::experimental_residency_budget().is_some() { "RESIDENCY_BUDGET_PROTOTYPE" }
            else { "standard" },''')
subprocess.run(['git','diff','--check'],cwd=repo,check=True)
print('PROTOTYPE_SOURCE_APPLIED')
