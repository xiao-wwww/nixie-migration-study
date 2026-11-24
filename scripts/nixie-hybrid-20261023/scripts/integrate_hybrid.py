"""Integrate the opt-in single-GPU active-group experiment into the daemon."""
from pathlib import Path
repo=Path('/home/biubiu/Nixie')

def change(name,old,new):
    p=repo/name;t=p.read_text()
    if t.count(old)!=1:raise RuntimeError((name,t.count(old),old[:100]))
    p.write_text(t.replace(old,new))

mod=repo/'src/daemon/src/runtime/schedule/mod.rs'
assert 'mod hybrid;' not in mod.read_text()
mod.write_text(mod.read_text()+'\nmod hybrid;\n')
name='src/daemon/src/runtime/schedule/scheduler.rs'
change(name,'collections::HashMap,','collections::{HashMap, HashSet},')
change(name,'pub struct Scheduler {','''pub struct Scheduler {
    hybrid: Option<super::hybrid::ActiveGroup>,
    hybrid_max_active: usize,
    hybrid_pending_allocations: HashMap<i32, u64>,''')
change(name,'''        Self {
            list,
            rpc_data_rx,''','''        let hybrid_max_active = match std::env::var("NIXIE_HYBRID_MAX_ACTIVE") {
            Ok(value) => {
                let parsed=value.parse::<usize>().expect("Hybrid slot count must be 1 or 2");
                assert!((1..=2).contains(&parsed),"Hybrid slot count must be 1 or 2");parsed
            },
            Err(_) => 0,
        };
        let hybrid = if hybrid_max_active != 0 {
            assert!(!load_config().automatic_prefetch, "Hybrid prototype requires automatic prefetch disabled");
            assert_eq!(std::env::var("NIXIE_RESEARCH_SCHEDULER").as_deref(), Ok("fifo"), "Hybrid prototype requires matched FIFO control");
            Some(super::hybrid::ActiveGroup::new(hybrid_max_active,
                nixie_common::experimental_residency_budget().expect("Hybrid requires explicit managed residency budget"))
                .expect("invalid Hybrid configuration"))
        } else { None };
        Self {
            hybrid, hybrid_max_active, hybrid_pending_allocations: HashMap::new(),
            list,
            rpc_data_rx,''')
change(name,'''    async fn poll_queue(&mut self, last_polled: &mut Instant) {
        if let''','''    async fn poll_queue(&mut self, last_polled: &mut Instant) {
        if self.hybrid.is_some() {
            let members = self.hybrid.as_ref().unwrap().members();
            for pid in members {
                if !nixie_common::general::process_is_alive(pid) {
                    let _ = self.hybrid.as_mut().unwrap().release_member(pid);
                    self.hybrid_pending_allocations.remove(&pid);
                    self.sched_queue.remove_client(pid);
                    self.hybrid_trace("hybrid_active_set", "confirmed_exit", serde_json::json!({"exited_pid":pid}));
                }
            }
            self.hybrid_refresh_representative();
        }
        if let''')
change(name,'''                GenericRequest::Idle(req) => match req.request_type {
                    IdleRequestType::Idle => self.handle_activity_idle(req),
                    IdleRequestType::Yield => self.handle_activity_yield(req.pid),
                },''','''                GenericRequest::Idle(req) => {
                    if self.hybrid.is_some() {
                        let reason = if req.request_type == IdleRequestType::Idle { "idle" } else { "yield" };
                        if let Err(error) = self.hybrid_pause_member(req.pid, reason).await {
                            self.hybrid.as_mut().unwrap().fail_closed(error.to_string());
                            tracing::error!("Hybrid pause failed: {}", error);
                        }
                    } else {
                        match req.request_type {
                            IdleRequestType::Idle => self.handle_activity_idle(req),
                            IdleRequestType::Yield => self.handle_activity_yield(req.pid),
                        }
                    }
                },''')
change(name,'''    ) -> Result<(), ScheduleError> {
        let switch_started''','''    ) -> Result<(), ScheduleError> {
        if self.hybrid.is_some() {
            let result=self.handle_hybrid_request(incoming_pid, mem_req).await;
            if let Err(error)=&result {
                self.hybrid.as_mut().unwrap().fail_closed(error.to_string());
                self.hybrid_trace("hybrid_failure","request_failed",serde_json::json!({"pid":incoming_pid,"error":error.to_string()}));
            }
            return result;
        }
        let switch_started''')
change(name,'''                self.data_manager.clone(),
            )
            .await?;''','''                self.data_manager.clone(), None,
            )
            .await?;''')
change(name,'''                incoming_pid, -1, None, mem_req, &control, self.data_manager.clone(),
            ).await?;''','''                incoming_pid, -1, None, mem_req, &control, self.data_manager.clone(), None,
            ).await?;''')
change(name,'''            .map_err(|e| ScheduleError::RpcError("schedule in", incoming_pid, e))?;''','''            .map_err(|e| ScheduleError::RpcError("schedule in", incoming_pid, e))?
            .map_err(ScheduleError::Unavailable)?;''')
change(name,'''        disable_fut: Option<tokio::task::JoinHandle<Result<(), tarpc::client::RpcError>>>,''','''        disable_fut: Option<tokio::task::JoinHandle<Result<Result<(), String>, tarpc::client::RpcError>>>,''')
change(name,'''        data_manager: DataManagerHandle,
    ) -> Result<Option<u64>, ScheduleError> {''','''        data_manager: DataManagerHandle,
        hybrid_quiesced: Option<(u64, &HashSet<i32>)>,
    ) -> Result<Option<u64>, ScheduleError> {''')
change(name,'''                fut.await
                    .unwrap()
                    .map_err(|e| ScheduleError::RpcError("schedule out", active_pid, e))?;''','''                fut.await
                    .map_err(|error| ScheduleError::Unavailable(format!("Disable task failed: {}",error)))?
                    .map_err(|e| ScheduleError::RpcError("schedule out", active_pid, e))?
                    .map_err(ScheduleError::Unavailable)?;''')
change(name,'''            let migration_started = schedule_event("migration_task_start", incoming_pid, None);''','''            if let Some((epoch, quiesced)) = hybrid_quiesced {
                let targets=task.get_out_from_gpu().iter().map(|(pid,_,_,_)|*pid).collect::<Vec<_>>();
                if targets.iter().any(|pid| !quiesced.contains(pid)) {
                    return Err(ScheduleError::Unavailable("Hybrid migration source was not explicitly quiesced".into()));
                }
                tracing::debug!("NIXIE_EVENT {}",serde_json::json!({
                    "event_type":"hybrid_evict_quiesced","epoch":epoch,"active_pids":[],
                    "target_pids":targets,"all_quiesced":true,
                    "monotonic_ns":nixie_common::general::monotonic_timestamp_ns(),
                    "experiment_mode":"HYBRID_ACTIVE_SET_PROTOTYPE",
                }));
            }
            let migration_started = schedule_event("migration_task_start", incoming_pid, None);''')
change(name,'''        tracing::debug!("Received prefetch request: {:?}", prefetch_args);''','''        if self.hybrid.is_some() {
            return Err(ScheduleError::InvalidPrefetchRequest("Manual and automatic prefetch are disabled in the active-group prototype".into()));
        }
        tracing::debug!("Received prefetch request: {:?}", prefetch_args);''')

p=repo/name;t=p.read_text();marker='''    async fn perform_migration(
'''
assert t.count(marker)==1
t=t.replace(marker,Path(__file__).with_name('hybrid_methods.rs.txt').read_text()+'\n'+marker)
p.write_text(t)

# One diagnostic Disable also consumes the new inner response.
p=repo/name;t=p.read_text()
needle='''.map_err(|e| ScheduleError::RpcError("diagnostic disable", req.pid, e))?;'''
if needle in t:
    p.write_text(t.replace(needle,needle[:-1]+'\n            .map_err(ScheduleError::Unavailable)?;'))
else:
    print('DIAGNOSTIC_DISABLE_NEEDS_SIGNATURE_REVIEW')

p=repo/'src/daemon/src/runtime/schedule/policy.rs'
p.write_text(p.read_text()+'''

impl ScheduleQueue {
    pub fn hybrid_pending_normal_pids(&self) -> Vec<i32> {
        self.sched_req.iter().filter(|request| !request.is_yield).map(|request|request.pid).collect()
    }
    pub fn hybrid_remove_normal_requests(&mut self, pid:i32) {
        self.sched_req.retain(|request|request.pid!=pid || request.is_yield);
        if let Some(client)=self.clients.get_mut(&pid) { client.set_is_in_schedule_queue(false); }
    }
}
''')
print('HYBRID_DAEMON_INTEGRATED')
