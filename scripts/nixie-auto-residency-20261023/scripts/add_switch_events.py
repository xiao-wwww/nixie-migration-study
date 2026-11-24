"""Opt-in monotonic CPU scheduling events; no scheduling-policy changes."""
from pathlib import Path
repo=Path('/home/biubiu/Nixie')
def change(name,old,new):
    p=repo/name;t=p.read_text()
    if t.count(old)!=1:raise RuntimeError(f'{name}: context count {t.count(old)}')
    p.write_text(t.replace(old,new))

p=repo/'src/common/src/general.rs'
p.write_text(p.read_text()+'''

pub fn monotonic_timestamp_ns() -> Option<u64> {
    let mut clock = nix::libc::timespec { tv_sec: 0, tv_nsec: 0 };
    let result = unsafe { nix::libc::clock_gettime(nix::libc::CLOCK_MONOTONIC, &mut clock) };
    (result == 0).then_some(clock.tv_sec as u64 * 1_000_000_000 + clock.tv_nsec as u64)
}

pub fn event_trace_enabled() -> bool {
    static ENABLED: std::sync::OnceLock<bool> = std::sync::OnceLock::new();
    *ENABLED.get_or_init(|| std::env::var("NIXIE_EVENT_TRACE").as_deref() == Ok("1"))
}
''')
p=repo/'src/sidecar/src/utils.rs'
p.write_text(p.read_text()+'''

pub(crate) fn trace_launch_event(event: &str, kind: &str, started: Option<u64>) -> Option<u64> {
    if !nixie_common::general::event_trace_enabled() { return None; }
    let now = nixie_common::general::monotonic_timestamp_ns()?;
    let wall = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).ok()?.as_nanos();
    let duration = started.map(|start| now.saturating_sub(start).to_string()).unwrap_or("null".to_string());
    eprintln!("{{\\\"event_type\\\":\\\"{}\\\",\\\"source\\\":\\\"sidecar\\\",\\\"kind\\\":\\\"{}\\\",\\\"pid\\\":{},\\\"device\\\":null,\\\"timestamp_ns\\\":{},\\\"monotonic_ns\\\":{},\\\"duration_ns\\\":{}}}", event, kind, std::process::id(), wall, now, duration);
    Some(now)
}
''')
change('src/sidecar/src/schedule/mod.rs',
'''        if sched_ctx.program_state == ProgramState::Paused {
            debug_eprintln!(''',
'''        let trace_kind = if sched_ctx.program_state == ProgramState::Paused && nixie_common::general::event_trace_enabled() {
            Some(format!("{:?}", launch_type))
        } else { None };
        let blocked_at = trace_kind.as_ref().and_then(|kind| crate::utils::trace_launch_event("launch_block", kind, None));
        if sched_ctx.program_state == ProgramState::Paused {
            debug_eprintln!(''')
change('src/sidecar/src/schedule/mod.rs',
'''        match launch_type {
            LaunchType::Kernel => sched_ctx.stats.record_launch_kernel(),''',
'''        if let (Some(start), Some(kind)) = (blocked_at, trace_kind.as_ref()) {
            crate::utils::trace_launch_event("launch_resume", kind, Some(start));
        }
        match launch_type {
            LaunchType::Kernel => sched_ctx.stats.record_launch_kernel(),''')

p=repo/'src/daemon/src/runtime/schedule/scheduler.rs';t=p.read_text()
marker='''impl Scheduler {
'''
helper='''fn schedule_event(event: &str, pid: i32, started: Option<u64>) -> Option<u64> {
    if !nixie_common::general::event_trace_enabled() { return None; }
    let now = nixie_common::general::monotonic_timestamp_ns()?;
    tracing::debug!("NIXIE_EVENT {}", serde_json::json!({
        "event_type": event, "pid": pid, "device": null, "bytes": null,
        "source": "scheduler", "destination": null, "allocation_id": null,
        "timestamp_ns": std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).ok()?.as_nanos(),
        "monotonic_ns": now, "duration_ns": started.map(|start| now.saturating_sub(start)),
        "experiment_mode": if nixie_common::experimental_residency_budget().is_some() { "RESIDENCY_BUDGET_PROTOTYPE" } else { "STANDARD_POLICY_INSTRUMENTED" }
    }));
    Some(now)
}

impl Scheduler {
'''
assert t.count(marker)==1;t=t.replace(marker,helper)
old='''    ) -> Result<(), ScheduleError> {
        let control = self.list.write().await;
        let config = load_config();'''
new='''    ) -> Result<(), ScheduleError> {
        let switch_started = schedule_event("schedule_switch_start", incoming_pid, None);
        let control = self.list.write().await;
        let config = load_config();'''
assert t.count(old)==1;t=t.replace(old,new)
old='''                        tokio::spawn(async move {
                            cur_client
                                .schedule(tarpc::context::current(), SchedulingArgs::Disable)
                                .await
                        })'''
new='''                        tokio::spawn(async move {
                            let started = schedule_event("schedule_disable_start", active_pid, None);
                            let result = cur_client.schedule(tarpc::context::current(), SchedulingArgs::Disable).await;
                            schedule_event("schedule_disable_end", active_pid, started);
                            result
                        })'''
assert t.count(old)==1;t=t.replace(old,new)
old='''        tracing::trace!("Scheduling in process {}", incoming_pid);
        control'''
new='''        tracing::trace!("Scheduling in process {}", incoming_pid);
        let enable_started = schedule_event("schedule_enable_start", incoming_pid, None);
        control'''
assert t.count(old)==1;t=t.replace(old,new)
old='''            .map_err(|e| ScheduleError::RpcError("schedule in", incoming_pid, e))?;
        client.make_active();'''
new='''            .map_err(|e| ScheduleError::RpcError("schedule in", incoming_pid, e))?;
        schedule_event("schedule_enable_end", incoming_pid, enable_started);
        client.make_active();'''
assert t.count(old)==1;t=t.replace(old,new)
old='''        self.sched_queue.cooldown(Some(cooldown));
        Ok(())'''
new='''        self.sched_queue.cooldown(Some(cooldown));
        schedule_event("schedule_switch_end", incoming_pid, switch_started);
        Ok(())'''
assert t.count(old)==1;t=t.replace(old,new)
old='''            task.run().await;
            if let Some(budget) = nixie_common::experimental_residency_budget() {'''
new='''            let migration_started = schedule_event("migration_task_start", incoming_pid, None);
            task.run().await;
            schedule_event("migration_task_end", incoming_pid, migration_started);
            if let Some(budget) = nixie_common::experimental_residency_budget() {'''
assert t.count(old)==1;t=t.replace(old,new)
p.write_text(t)
print('OPT_IN_SWITCH_EVENTS_ADDED')
