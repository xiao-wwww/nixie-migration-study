use std::{
    collections::{HashMap, HashSet},
    sync::Arc,
    time::{Duration, Instant},
};

use itertools::Itertools;
use tokio::sync::RwLock;

use hashlink::LinkedHashMap;
use nixie_common::{
    ActivityUpdate, ActivityUpdateContent, GlobalDeviceId, MAX_GPUS, MemoryRequest, SchedulingArgs,
    general::CallParameter, rpc::SidecarClient,
};
use tokio::sync::mpsc;

use crate::{
    config::load_config,
    control::{PrefetchArgs, PrefetchResponse, ProcessResidualData, ProcessResidualRequest},
    error::ScheduleError,
    runtime::{
        daemon_server::DeviceOrdinalMapping,
        migration::{
            BufferId, BufferLocation, DataManagerHandle,
            DataMigrationTask, MigrationSpec, MigrationSpecEntry,
            migration_plan::{
                DeviceRequestArgs, MigrationRequirement, gpu_prefetch_task, local_prefetch_task,
                realtime_migrate_task, realtime_migrate_task_with_headroom,
            },
        },
        schedule::{
            PriorityLevel, ScheduleRpcMessage,
            control::{GetStateResponse, ScheduleControlReq},
            policy::{IdleRequest, IdleRequestType},
            statistics::PreemptionReason,
        },
    },
};

use crate::runtime::{ProcCtlReq, daemon_server::DaemonServerHandle};

use super::{
    policy::{GenericRequest, ScheduleQueue},
    statistics::StopReason,
};

#[derive(Debug, Clone, Copy)]
pub(super) enum ActiveClientState {
    None,
    Active { pid: i32, since: Instant },
    LastActive { pid: i32, last_active: Instant },
}

mod bounded;
mod cohort;

pub struct Scheduler {
    bounded_state: bounded::BoundedState,
    cohort_state: cohort::CohortState,
    hybrid: Option<super::hybrid::ActiveGroup>,
    hybrid_max_active: usize,
    hybrid_pending_allocations: HashMap<i32, u64>,
    list: Arc<RwLock<LinkedHashMap<i32, DaemonServerHandle>>>,
    rpc_data_rx: mpsc::UnboundedReceiver<(i32, ScheduleRpcMessage)>,
    control_msg_rx: mpsc::UnboundedReceiver<ScheduleControlReq>,
    active_client: ActiveClientState,
    sched_queue: ScheduleQueue,
    data_manager: DataManagerHandle,
}

fn schedule_event(event: &str, pid: i32, started: Option<u64>) -> Option<u64> {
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

fn schedule_exit_event(event: &str, pid: i32, error: &str, started: Option<u64>) -> Option<u64> {
    if !nixie_common::general::event_trace_enabled() { return None; }
    let now = nixie_common::general::monotonic_timestamp_ns()?;
    tracing::debug!("NIXIE_EVENT {}", serde_json::json!({
        "event_type": event, "source": "scheduler", "pid": pid,
        "monotonic_ns": now, "wait_started_ns": started, "original_error": error,
        "synchronized": false, "migration_authorized": false,
        "os_confirmed_dead": event == "hybrid_schedule_cancelled_os_dead"
    }));
    Some(now)
}

async fn wait_for_os_confirmed_exit(pid: i32, timeout: Duration) -> bool {
    let deadline = Instant::now() + timeout;
    loop {
        if !nixie_common::general::process_is_alive(pid) { return true; }
        if Instant::now() >= deadline { return false; }
        tokio::time::sleep(Duration::from_millis(10)).await;
    }
}

// Client disappearance alone is not proof of OS death. Recheck after every
// awaited admission boundary; a dead candidate must never reach Enable.
fn hybrid_candidate_check(pid: i32, client_present: Option<bool>) -> Result<Option<u64>, ScheduleError> {
    if !nixie_common::general::process_is_alive(pid) {
        return nixie_common::general::monotonic_timestamp_ns().map(Some)
            .ok_or_else(|| ScheduleError::Unavailable("Cannot timestamp OS-dead Hybrid candidate".into()));
    }
    if client_present == Some(false) { return Err(ScheduleError::InvalidClient(pid)); }
    Ok(None)
}

fn retire_dead_hybrid_candidate(
    group: &mut super::hybrid::ActiveGroup,
    pending: &mut HashMap<i32, u64>,
    pid: i32,
) -> Result<(), ScheduleError> {
    // Preserve an existing failed/stopping group; death is not a recovery path.
    group.release_member(pid).map_err(|error| ScheduleError::Unavailable(error.to_string()))?;
    pending.remove(&pid);
    Ok(())
}

#[cfg(test)]
mod shutdown_cancellation_tests {
    use super::*;

    #[tokio::test]
    async fn a_live_process_is_not_retired_when_the_wait_expires() {
        assert!(!wait_for_os_confirmed_exit(std::process::id() as i32, Duration::from_millis(20)).await);
    }

    #[tokio::test]
    async fn only_os_confirmed_nonexistence_allows_cancellation() {
        assert!(wait_for_os_confirmed_exit(i32::MAX, Duration::from_millis(20)).await);
    }

    #[test]
    fn live_missing_client_is_not_os_dead_cancellation() {
        let pid = std::process::id() as i32;
        assert!(matches!(hybrid_candidate_check(pid, Some(false)), Err(ScheduleError::InvalidClient(found)) if found == pid));
        assert_eq!(hybrid_candidate_check(pid, Some(true)).unwrap(), None);
        assert_eq!(hybrid_candidate_check(pid, None).unwrap(), None);
    }

    #[test]
    fn dead_candidate_is_observed_even_with_a_stale_client() {
        assert!(hybrid_candidate_check(i32::MAX, Some(true)).unwrap().is_some());
        assert!(hybrid_candidate_check(i32::MAX, Some(false)).unwrap().is_some());
        assert!(hybrid_candidate_check(i32::MAX, None).unwrap().is_some());
    }

    #[test]
    fn dead_candidate_retirement_preserves_other_members_and_reservations() {
        let mut group = super::super::hybrid::ActiveGroup::new(2, 4096).unwrap();
        for pid in [101, 202] {
            let permit = group.prepare_admission(pid, 0, 0, 0).unwrap();
            group.commit_enabled(permit, 1).unwrap();
        }
        let mut pending = HashMap::from([(101, 256), (202, 512)]);
        retire_dead_hybrid_candidate(&mut group, &mut pending, 101).unwrap();
        assert_eq!(group.members(), vec![202]);
        assert_eq!(pending, HashMap::from([(202, 512)]));
        assert!(group.assert_migration_safe(&[101]).is_err());
    }

    #[test]
    fn dead_candidate_retirement_does_not_recover_a_failed_group() {
        let mut group = super::super::hybrid::ActiveGroup::new(2, 4096).unwrap();
        let mut pending = HashMap::from([(101, 256)]);
        group.fail_closed("original live failure");
        assert!(retire_dead_hybrid_candidate(&mut group, &mut pending, 101).is_err());
        assert_eq!(pending.get(&101), Some(&256));
        assert!(group.prepare_admission(202, 0, 0, 0).is_err());
    }

    #[test]
    fn dead_candidate_retirement_does_not_bypass_an_unfinished_stop() {
        let mut group = super::super::hybrid::ActiveGroup::new(2, 4096).unwrap();
        let mut pending = HashMap::from([(101, 256)]);
        let token = group.begin_stop(&[101]).unwrap();
        assert!(retire_dead_hybrid_candidate(&mut group, &mut pending, 101).is_err());
        assert_eq!(pending.get(&101), Some(&256));
        assert!(group.prepare_admission(202, 0, 0, 0).is_err());
        group.finish_stop(&token, &[101]).unwrap();
    }
}

impl Scheduler {
    pub fn new(
        list: Arc<RwLock<LinkedHashMap<i32, DaemonServerHandle>>>,
        rpc_data_rx: mpsc::UnboundedReceiver<(i32, ScheduleRpcMessage)>,
        control_msg_rx: mpsc::UnboundedReceiver<ScheduleControlReq>,
        data_manager: DataManagerHandle,
    ) -> Self {
        let hybrid_max_active = match std::env::var("NIXIE_HYBRID_MAX_ACTIVE") {
            Ok(value) => match value.as_str() {
                "1" => 1, "2" => 2,
                _ => panic!("Hybrid slot count must be exactly 1 or 2"),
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
            bounded_state: bounded::BoundedState::default(),
            cohort_state: cohort::CohortState::default(),
            list,
            rpc_data_rx,
            control_msg_rx,
            active_client: ActiveClientState::None,
            sched_queue: ScheduleQueue::new(data_manager.clone()),
            data_manager,
        }
    }

    pub async fn run(mut self) {
        tracing::info!("Starting scheduler...");
        let mut last_polled = Instant::now();
        loop {
            let sleep_duration = Duration::from_millis(100).saturating_sub(last_polled.elapsed());
            tokio::select! {
                Some((pid, data)) = self.rpc_data_rx.recv() => {
                    self.received_data(pid, data).await;
                    while let Ok((pid, data)) = self.rpc_data_rx.try_recv() {
                        self.received_data(pid, data).await;
                    }
                    self.poll_queue(&mut last_polled).await;
                }
                Some(req) = self.control_msg_rx.recv() =>{
                    self.handle_ctrl(req, &mut last_polled).await;
                }
                _ = tokio::time::sleep(sleep_duration) => {
                    self.poll_queue(&mut last_polled).await;
                }
            }
        }
    }

    async fn handle_ctrl(&mut self, req: ScheduleControlReq, last_polled: &mut Instant) {
        match req {
            ScheduleControlReq::GetState(param) => {
                let (pid, ret_tx) = param.into_parts();
                let res = self
                    .sched_queue
                    .get_client(pid)
                    .map(|stat| (stat.priority(), stat.state_ref().as_client_state()));
                let (state, priority) = match res {
                    Some((priority, state)) => (Some(state), Some(priority)),
                    None => (None, None),
                };
                if ret_tx.ret(GetStateResponse { state, priority }).is_err() {
                    tracing::warn!("Failed to send GetStateResponse");
                }
            }
            ScheduleControlReq::ExperimentTransfer(param) => {
                let (request,response)=param.into_parts();
                if nixie_common::cohort::enabled() {
                    self.cohort_fail("legacy bounded transfer attempted during E5");
                    let _=response.ret(Err("legacy bounded entry forbidden during E5".into()));return;
                }
                let result=self.handle_bounded_transfer(request).await;
                let _=response.ret(result);
                *last_polled=Instant::now();
            }
            ScheduleControlReq::ExperimentCohort(param) => {
                let (request,response)=param.into_parts();
                let result=self.handle_cohort(request).await;let _=response.ret(result);*last_polled=Instant::now();
            }
            ScheduleControlReq::CohortInventory(param) => {
                let (session,response)=param.into_parts();let result=self.cohort_inventory(session).await;let _=response.ret(result);
            }
            ScheduleControlReq::Prefetch(param) => {
                if nixie_common::cohort::enabled() {
                    self.cohort_fail("ordinary prefetch attempted during E5");
                    drop(param);return;
                }
                // Only after prefetch request is processed will result be sent back
                self.sched_queue.push_prefetch(param);
                self.poll_queue(last_polled).await;
            }
            ScheduleControlReq::SetPriority(param) => {
                let (args, ret_tx) = param.into_parts();
                if nixie_common::cohort::enabled() {
                    self.cohort_fail("ordinary priority mutation attempted during E5");
                    let _=ret_tx.ret(crate::control::SetPriorityResponse::FailurePriorityNotFixed);return;
                }
                let res = self.sched_queue.set_priority(args.pid, args.level);
                if ret_tx.ret(res).is_err() {
                    tracing::warn!("Failed to send SetPriorityResponse");
                }
                self.poll_queue(last_polled).await;
            }
            ScheduleControlReq::GetHistory(param) => {
                let (args, ret_tx) = param.into_parts();
                let res = self.sched_queue.get_history(args.pid);
                if ret_tx.ret(res).is_err() {
                    tracing::warn!("Failed to send GetHistoryResult");
                }
            }
        }
    }

    async fn received_prioritized_data(
        &mut self,
        pid: i32,
        data: ActivityUpdate,
        last_polled: &mut Instant,
    ) {
        if nixie_common::cohort::enabled() {self.cohort_activity(pid,data).await;return;}
        self.sched_queue.prioritized_push(pid, data);
        self.poll_queue(last_polled).await;
    }

    async fn received_data(&mut self, pid: i32, data: ScheduleRpcMessage) {
        match data {
            ScheduleRpcMessage::ActivityUpdate(data) => {
                tracing::trace!("Received data from process {}: {:?}", pid, data);
                if nixie_common::cohort::enabled() {self.cohort_activity(pid,data).await;return;}
                if !self.bounded_filter_activity(pid,&data) {
                    self.sched_queue.schedule_push(pid, data);
                }
            }
            ScheduleRpcMessage::GpuMemoryFreeUpdate(data) => {
                if nixie_common::cohort::enabled() {
                    self.cohort_fail("unexpected ordinary off-GPU free notification during E5");return;
                }
                let dev_mapping = {
                    let control = self.list.read().await;
                    let Some(handle) = control.get(&pid).map(|h| h.dev_mapping()) else {
                        return;
                    };
                    handle
                };
                let buf_ids = data
                    .freed_memory
                    .into_iter()
                    .filter_map(|(proc_dev_id, mem_handle_id, size)| {
                        Some(BufferId {
                            pid,
                            device_id: dev_mapping.visible_to_real(proc_dev_id)?,
                            block_id: mem_handle_id,
                            size: size as u32,
                        })
                    })
                    .collect::<Vec<_>>();
                self.data_manager.shm.batch_release(&buf_ids);
                self.data_manager.hostmem.batch_release(&buf_ids);
                self.data_manager.storage.batch_release(&buf_ids);
            }
        }
    }

    async fn poll_queue(&mut self, last_polled: &mut Instant) {
        if nixie_common::cohort::enabled() {self.cohort_poll().await;*last_polled=Instant::now();return;}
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
        if let ActiveClientState::Active { pid, .. } = self.active_client {
            let control = self.list.write().await;
            if control.get(&pid).is_none() {
                // the active process has exited
                self.active_client = ActiveClientState::None;
                self.sched_queue.remove_client(pid);
                tracing::debug!("Process {} exited", pid);
            }
        }
        if self.hybrid.as_ref().is_some_and(|group|group.len()<self.hybrid_max_active)
            && self.hybrid_pending_allocations.is_empty() {
            if let Ok((resident,off))=self.hybrid_inventory().await {
                let group=self.hybrid.as_ref().unwrap();
                let warm=self.sched_queue.hybrid_pending_normal_pids().into_iter()
                    .filter(|pid| !group.contains(*pid) && off.get(pid)==Some(&0)
                        && group.prepare_admission(*pid,resident,0,0).is_ok()).collect();
                self.sched_queue.hybrid_set_cofit_candidates(warm);
            } else {self.sched_queue.hybrid_set_cofit_candidates(HashSet::new());}
        } else {self.sched_queue.hybrid_set_cofit_candidates(HashSet::new());}
        self.sched_queue.update_active(self.active_client);
        // if we meet pending or yield, we continue trying to poll the queue
        while let Some(req) = self.sched_queue.schedule_pop(self.active_client) {
            match req {
                GenericRequest::Idle(req) => {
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
                },
                GenericRequest::Schedule(req) => {
                    let res = match req.args.content {
                        ActivityUpdateContent::RequestScheduling => {
                            self.handle_sched_request(req.pid, None).await
                        }
                        ActivityUpdateContent::YieldThenRequestSchedulingAndMem {
                            memory_request,
                        } => {
                            // convert local device ids to global device ids
                            self.handle_sched_request(req.pid, Some(memory_request))
                                .await
                        }
                        ActivityUpdateContent::Idle => unreachable!(),
                    };
                    if let Err(e) = res {
                        tracing::error!(
                            "Scheduler handling activity update from {}: {:?}",
                            req.pid,
                            e
                        );
                    }
                    break;
                }
                GenericRequest::Prefetch(req) => {
                    let should_reset_last_active = match self.active_client {
                        ActiveClientState::LastActive { pid, .. } => {
                            req.parameter.param.list.iter().any(|r| r.pid == pid)
                        }
                        _ => false,
                    };
                    if should_reset_last_active {
                        self.active_client = ActiveClientState::None;
                        tracing::trace!("Clearing active client due to prefetch request");
                    }
                    let (param, ret_tx) = req.parameter.into_parts();
                    let rx_used = param.rx_used;
                    let res = self.handle_prefetch_request(param).await;
                    if let Err(error) = &res {
                        tracing::warn!("Prefetch request rejected: {}", error);
                    }
                    if rx_used && ret_tx.ret(res.unwrap_or(PrefetchResponse)).is_err() {
                        tracing::warn!("Failed to send PrefetchResponse");
                    }
                    break;
                }
            }
        }
        *last_polled = Instant::now();
    }

    async fn handle_sched_request(
        &mut self,
        incoming_pid: i32,
        mem_req: Option<Box<MemoryRequest>>,
    ) -> Result<(), ScheduleError> {
        if self.hybrid.is_some() {
            let result=self.handle_hybrid_request(incoming_pid, mem_req).await;
            if let Err(error)=&result {
                self.hybrid.as_mut().unwrap().fail_closed(error.to_string());
                self.hybrid_trace("hybrid_failure","request_failed",serde_json::json!({"pid":incoming_pid,"error":error.to_string()}));
            }
            return result;
        }
        let switch_started = schedule_event("schedule_switch_start", incoming_pid, None);
        let control = self.list.write().await;
        let config = load_config();
        let mut swap_out = None;
        if let Some(mem_req) = &mem_req {
            tracing::debug!(
                "Process {} requests memory: {}",
                incoming_pid,
                nixie_common::general::pretty_size(
                    mem_req
                        .mem_req
                        .iter()
                        .map(|v| v.1.iter().sum::<u64>())
                        .sum::<u64>()
                )
            );
        } else {
            tracing::debug!("Process {} requests scheduling", incoming_pid);
        }

        if let Some((active_pid, previous_proc_is_running)) = match self.active_client {
            ActiveClientState::None => None,
            ActiveClientState::Active { pid, .. } => {
                if pid != incoming_pid {
                    let incoming_level = self
                        .sched_queue
                        .get_client(incoming_pid)
                        // incoming client not exists, by default with the highest
                        .map_or_else(PriorityLevel::max, |c| c.priority().level());

                    if let Some(client) = self.sched_queue.get_client_mut(pid) {
                        let preemption_reason = {
                            if incoming_level > client.priority().level() {
                                PreemptionReason::HigherPriority
                            } else {
                                PreemptionReason::RoundRobin
                            }
                        };
                        client.make_idle(StopReason::PreemptedBy(incoming_pid, preemption_reason));
                    }
                }
                Some((pid, true))
            }
            ActiveClientState::LastActive { pid, .. } => {
                if pid != incoming_pid
                    && let Some(client) = self.sched_queue.get_client_mut(pid)
                {
                    client.make_idle(StopReason::LazyIdle);
                }
                Some((pid, false))
            }
        } {
            if control.get(&active_pid).is_none() {
                // the previous active process has exited
                self.active_client = ActiveClientState::None;
                self.sched_queue.remove_client(active_pid);
            }
            let disable_current_fut = if incoming_pid != active_pid && previous_proc_is_running {
                // active pid can exit before scheduler knows in `else` branch
                if let Some(cur_handle) = control.get(&active_pid) {
                    tracing::trace!("Scheduling out process {}", active_pid);
                    Some({
                        let cur_client = cur_handle.client();
                        tokio::spawn(async move {
                            let started = schedule_event("schedule_disable_start", active_pid, None);
                            let result = cur_client.schedule(tarpc::context::current(), SchedulingArgs::Disable).await;
                            schedule_event("schedule_disable_end", active_pid, started);
                            result
                        })
                    })
                } else {
                    None
                }
            } else {
                None
            };
            swap_out = Self::perform_migration(
                incoming_pid,
                active_pid,
                disable_current_fut,
                mem_req,
                &control,
                self.data_manager.clone(), None,
            )
            .await?;
        } else if std::env::var("NIXIE_DIAGNOSTIC_EVICTION").as_deref() == Ok("1")
            || nixie_common::experimental_residency_budget().is_some() {
            // Prefetch clears LastActive. In diagnostic mode, guard against
            // enabling an idle evicted client with residual unmapped handles.
            // The normal planner uses actual physical free space for restore.
            swap_out = Self::perform_migration(
                incoming_pid, -1, None, mem_req, &control, self.data_manager.clone(), None,
            ).await?;
        }

        if std::env::var("NIXIE_DIAGNOSTIC_EVICTION").as_deref() == Ok("1")
            || nixie_common::experimental_residency_budget().is_some() {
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
                .ok_or_else(|| ScheduleError::Unavailable("diagnostic pre-enable residual response missing".to_string()))?;
            if residual.allocations.values().any(|entries| !entries.is_empty()) {
                tracing::error!("DIAGNOSTIC_FORCED refused Enable for pid={} because off-GPU residual handles remain", incoming_pid);
                return Err(ScheduleError::Unavailable("diagnostic restore incomplete; refusing Enable".to_string()));
            }
        }

        let client = self.sched_queue.get_client_mut_or_insert(incoming_pid);

        self.active_client = ActiveClientState::Active {
            pid: incoming_pid,
            since: Instant::now(),
        };
        tracing::trace!("Scheduling in process {}", incoming_pid);
        let enable_started = schedule_event("schedule_enable_start", incoming_pid, None);
        control
            .get(&incoming_pid)
            .unwrap()
            .client()
            .schedule(
                tarpc::context::current(),
                // Only prefetch when the active process is different from the new one
                SchedulingArgs::Enable,
            )
            .await
            .map_err(|e| ScheduleError::RpcError("schedule in", incoming_pid, e))?
            .map_err(ScheduleError::Unavailable)?;
        schedule_event("schedule_enable_end", incoming_pid, enable_started);
        client.make_active();
        let cooldown = ScheduleQueue::compute_cooldown(
            swap_out.map(|x| x / (1024 * 1024)).unwrap_or_default(),
            config.schedule_cooldown,
            client.priority(),
        );
        // prevent thrashing
        let cooldown = self.sched_queue.research_cooldown(cooldown);
        self.sched_queue.cooldown(Some(cooldown));
        schedule_event("schedule_switch_end", incoming_pid, switch_started);
        Ok(())
    }

    /// Explicit opt-in diagnostic, not a natural-pressure scheduling policy.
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
            .await.map_err(|_| reject("target Disable/synchronize RPC failed"))?
            .map_err(|_| reject("target CUDA synchronization failed"))?;
        let (parameter, future) = CallParameter::new(ProcessResidualRequest {
            pid: req.pid,
            on_gpu: eviction,
            gpu_list: vec![device],
        });
        handle.inst_tx().send(ProcCtlReq::ListProcessResidual(parameter))
            .map_err(|_| reject("target residual request channel closed"))?;
        let residual = future.await.ok_or_else(|| reject("target residual response missing"))?;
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

    async fn handle_prefetch_request(
        &self,
        prefetch_args: PrefetchArgs,
    ) -> Result<PrefetchResponse, ScheduleError> {
        if self.hybrid.is_some() {
            return Err(ScheduleError::InvalidPrefetchRequest("Manual and automatic prefetch are disabled in the active-group prototype".into()));
        }
        tracing::debug!("Received prefetch request: {:?}", prefetch_args);
        let (active_pid, active_idle_pid) = match self.active_client {
            ActiveClientState::Active { pid, .. } => (Some(pid), None),
            ActiveClientState::LastActive { pid, .. } => (None, Some(pid)),
            ActiveClientState::None => (None, None),
        };

        if let Some(pid) = active_pid
            && prefetch_args.list.iter().any(|req| req.pid == pid)
        {
            return Err(ScheduleError::InvalidPrefetchRequest(format!(
                "Cannot prefetch for the active process {}",
                pid
            )));
        }
        if prefetch_args
            .list
            .iter()
            .any(|r| matches!(r.from, BufferLocation::Gpu(_)))
        {
            if std::env::var("NIXIE_DIAGNOSTIC_EVICTION").as_deref() != Ok("1") {
                return Err(ScheduleError::InvalidPrefetchRequest(
                    "Cannot prefetch from GPU buffers".to_string(),
                ));
            }
            return self.handle_diagnostic_transfer(prefetch_args).await;
        }

        if std::env::var("NIXIE_DIAGNOSTIC_EVICTION").as_deref() == Ok("1")
            && prefetch_args.list.len() == 1
            && matches!(prefetch_args.list[0].from, BufferLocation::Shm)
            && matches!(prefetch_args.list[0].to, BufferLocation::Gpu(_))
        {
            return self.handle_diagnostic_transfer(prefetch_args).await;
        }

        let (gpu_req, other_req) = prefetch_args
            .list
            .iter()
            .partition::<Vec<_>, _>(|r| matches!(r.to, BufferLocation::Gpu(_)));

        // handle GPU prefetch requests first if any
        if !gpu_req.is_empty() {
            let control = self.list.write().await;
            let in_pid = gpu_req[0].pid;
            if !gpu_req.iter().all(|r| r.pid == in_pid) {
                let error_msg = "All GPU prefetch requests must belong to the same process";
                tracing::warn!("{}", error_msg);
                return Err(ScheduleError::InvalidPrefetchRequest(error_msg.to_string()));
            }
            // first collect residual
            let (para, fut) = CallParameter::new(ProcessResidualRequest {
                pid: in_pid,
                on_gpu: false,
                gpu_list: (0..MAX_GPUS).map(|i| GlobalDeviceId(i as i32)).collect(),
            });
            let Some(new_handle) = control.get(&in_pid) else {
                return Err(ScheduleError::InvalidClient(in_pid));
            };
            let _ = new_handle
                .inst_tx()
                .send(ProcCtlReq::ListProcessResidual(para));
            let res_cadidate = fut
                .await
                .expect("Failed to get incoming process residual data");

            // match residuals and requests
            let res = {
                let mut res = HashMap::new();
                for req in gpu_req {
                    let BufferLocation::Gpu(dev_id) = req.to else {
                        unreachable!();
                    };
                    if let Some(data) = res_cadidate.allocations.get(&dev_id) {
                        let mut accu_size = 0;
                        let mut entries = Vec::new();
                        for entry in data.iter() {
                            if accu_size >= req.size {
                                break;
                            }
                            accu_size += entry.size as u64;
                            entries.push(entry.clone());
                        }
                        res.insert(dev_id, entries);
                    }
                }
                ProcessResidualData {
                    pid: in_pid,
                    allocations: res,
                }
            };

            let devs = res.allocations.keys().cloned().collect();
            let mut others = collect_all_residuals(
                control
                    .iter()
                    .filter_map(|(pid, handle)| {
                        if !(*pid == in_pid || active_pid.is_some_and(|active| active == *pid)) {
                            Some((*pid, handle))
                        } else {
                            None
                        }
                    })
                    .collect::<Vec<_>>()
                    .as_slice(),
                true,
                devs,
            )
            .await;

            // put active idle process to the end of others
            if let Some(idle_pid) = active_idle_pid
                && let Some(idle_idx) = others.iter().position(|(pid, _, _, _)| *pid == idle_pid)
            {
                let idle_entry = others.remove(idle_idx);
                others.push(idle_entry);
            }

            // then create GPU prefetch task
            let Some(gpu_task) = gpu_prefetch_task(
                active_pid,
                (in_pid, res, new_handle.client(), new_handle.dev_mapping()),
                others,
                self.data_manager.clone(),
            ) else {
                let error_msg = "Cannot create GPU prefetch task";
                tracing::warn!("{}", error_msg);
                return Err(ScheduleError::InvalidPrefetchRequest(error_msg.to_string()));
            };
            gpu_task.run().await;
        }

        if !other_req.is_empty() {
            let Some(task) = local_prefetch_task::<SidecarClient, DataManagerHandle>(
                other_req
                    .into_iter()
                    .map(|e| {
                        (
                            e.pid,
                            MigrationRequirement {
                                from: e.from,
                                to: e.to,
                                size: e.size,
                                allow_incomplete: true,
                            },
                        )
                    })
                    .sorted_by(|a, b| a.0.cmp(&b.0))
                    .fold(Vec::new(), |mut acc, item| {
                        if let Some(last) = acc.last_mut()
                            && last.0 == item.0
                        {
                            last.1.push(item.1);
                            return acc;
                        }
                        acc.push((item.0, vec![item.1]));
                        acc
                    }),
                self.data_manager.clone(),
            ) else {
                let error_msg = "Cannot create prefetch task";
                tracing::warn!("{}", error_msg);
                return Err(ScheduleError::InvalidPrefetchRequest(error_msg.to_string()));
            };
            task.run().await;
        }
        Ok(PrefetchResponse)
    }

    fn hybrid_trace(&self, event: &str, reason: &str, extra: serde_json::Value) {
        let Some(group)=self.hybrid.as_ref() else {return};
        let mut record=serde_json::json!({
            "event_type":event,"reason":reason,"epoch":group.epoch(),
            "active_pids":group.members(),"budget_bytes":group.budget_bytes(),
            "max_active":self.hybrid_max_active,
            "monotonic_ns":nixie_common::general::monotonic_timestamp_ns(),
            "timestamp_ns":std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).ok().map(|d|d.as_nanos()),
            "experiment_mode":"HYBRID_ACTIVE_SET_PROTOTYPE",
        });
        if let (Some(object),Some(more))=(record.as_object_mut(),extra.as_object()) {
            object.extend(more.clone());
        }
        tracing::debug!("NIXIE_EVENT {}",record);
    }

    fn hybrid_refresh_representative(&mut self) {
        let Some(group)=self.hybrid.as_ref() else {return};
        let members=group.members();
        if let ActiveClientState::Active {pid,..}=self.active_client {
            if members.contains(&pid) {return;}
        }
        self.active_client=members.first().map_or(ActiveClientState::None,|pid|
            ActiveClientState::Active{pid:*pid,since:Instant::now()});
    }

    async fn hybrid_schedule_rpc(pid:i32,client:&SidecarClient,args:SchedulingArgs)->Result<(),ScheduleError> {
        let disabling=matches!(args,SchedulingArgs::Disable);
        if disabling && !nixie_common::general::process_is_alive(pid) {return Ok(());}
        let result=match client.schedule(tarpc::context::current(),args).await {
            Ok(inner)=>inner.map_err(ScheduleError::Unavailable).and_then(|ack| {
                let expected=std::env::var("NIXIE_HYBRID_MAX_ACTIVE").ok().and_then(|value|value.parse::<u32>().ok());
                if ack.protocol_version!=1 || ack.hybrid_max_active!=expected || !ack.single_host_thread
                    || (disabling && (!ack.synchronized || ack.in_flight!=0)) {
                    return Err(ScheduleError::Unavailable(format!("Hybrid sidecar capability/synchronization acknowledgement mismatch: {:?}",ack)));
                }
                Ok(())
            }),
            Err(error)=>Err(ScheduleError::RpcError("Hybrid schedule",pid,error)),
        };
        if result.is_err() && disabling {
            // Failure is never a CUDA quiescence acknowledgement. Only OS
            // death can cancel the target; the caller excludes it from DMA
            // authority. Record both observations without requiring any
            // application-specific "complete" marker or CUDA error code.
            let error = result.as_ref().unwrap_err().to_string();
            let started = schedule_exit_event("hybrid_schedule_wait_for_exit", pid, &error, None);
            if wait_for_os_confirmed_exit(pid, Duration::from_millis(1200)).await {
                schedule_exit_event("hybrid_schedule_cancelled_os_dead", pid, &error, started);
                return Ok(());
            }
            schedule_exit_event("hybrid_schedule_exit_timeout", pid, &error, started);
        }
        result
    }

    async fn hybrid_pause_member(&mut self,pid:i32,reason:&str)->Result<(),ScheduleError> {
        if self.bounded_state.protected_observer()==Some(pid) {
            self.bounded_scope_failure("ordinary pause attempted on bounded local/control observer");
            return Err(ScheduleError::Unavailable("bounded local/control observer cannot be paused".into()));
        }
        let client={self.list.read().await.get(&pid).map(|handle|handle.client())};
        if let Some(client)=client {
            Self::hybrid_schedule_rpc(pid,&client,SchedulingArgs::Disable).await?;
        } else if nixie_common::general::process_is_alive(pid) {
            return Err(ScheduleError::InvalidClient(pid));
        }
        self.hybrid.as_mut().unwrap().release_member(pid)
            .map_err(|error|ScheduleError::Unavailable(error.to_string()))?;
        self.hybrid_pending_allocations.remove(&pid);
        if let Some(client)=self.sched_queue.get_client_mut(pid) {
            client.make_resident_idle(if reason=="idle" {StopReason::Idle} else {StopReason::YieldAndPending});
        }
        self.hybrid_refresh_representative();
        if self.hybrid.as_ref().unwrap().is_empty() {self.sched_queue.cooldown(None);}
        self.hybrid_trace("hybrid_active_set",reason,serde_json::json!({"paused_pid":pid,"explicit_disable_confirmed":true,"os_confirmed_dead":!nixie_common::general::process_is_alive(pid)}));
        Ok(())
    }

    async fn hybrid_inventory(&self)->Result<(u64,HashMap<i32,u64>),ScheduleError> {
        let shared=self.list.clone();let control=shared.read().await;
        let live=control.iter().filter(|(pid,_)|nixie_common::general::process_is_alive(**pid))
            .map(|(pid,handle)|(*pid,handle)).collect::<Vec<_>>();
        if live.iter().any(|(_,handle)|handle.inst_tx().is_closed()) {
            return Err(ScheduleError::Unavailable("Hybrid live process actor is closed".into()));
        }
        for (_,handle) in &live {
            let mapping=handle.dev_mapping();
            let devices=(0..MAX_GPUS).filter_map(|index|mapping.visible_to_real(nixie_common::ProcessLocalDeviceId(index as i32))).collect::<Vec<_>>();
            if devices.len()!=1 || devices[0]!=GlobalDeviceId(0) {
                return Err(ScheduleError::Unavailable("Hybrid pilot only supports one visible GPU, physical device zero".into()));
            }
        }
        let gpu_list=vec![GlobalDeviceId(0)];
        let on=collect_all_residuals(&live,true,gpu_list.clone()).await;
        let off=collect_all_residuals(&live,false,gpu_list).await;
        for (pid,_) in &live {
            if nixie_common::general::process_is_alive(*pid)
                && (!on.iter().any(|(seen,_,_,_)|seen==pid) || !off.iter().any(|(seen,_,_,_)|seen==pid)) {
                return Err(ScheduleError::Unavailable("Hybrid inventory incomplete".into()));
            }
        }
        let total=on.iter().flat_map(|(_,data,_,_)|data.allocations.values())
            .flatten().try_fold(0u64,|sum,entry|sum.checked_add(entry.size as u64))
            .ok_or_else(||ScheduleError::Unavailable("Hybrid inventory overflow".into()))?;
        let residual=off.iter().map(|(pid,data,_,_)|(*pid,data.allocations.values().flatten().map(|e|e.size as u64).sum())).collect();
        Ok((total,residual))
    }

    async fn hybrid_stop_all(&mut self,incoming:i32)->Result<HashSet<i32>,ScheduleError> {
        if self.bounded_state.has_held() {
            self.bounded_scope_failure("ordinary group stop attempted during bounded held session");
            return Err(ScheduleError::Unavailable("bounded held session forbids unrelated group stop".into()));
        }
        let clients={self.list.read().await.iter().map(|(pid,handle)|(*pid,handle.client())).collect::<HashMap<_,_>>()};
        let live=clients.keys().copied().filter(|pid|nixie_common::general::process_is_alive(*pid)).collect::<Vec<_>>();
        let token=self.hybrid.as_mut().unwrap().begin_stop(&live)
            .map_err(|error|ScheduleError::Unavailable(error.to_string()))?;
        self.hybrid_trace("hybrid_stop_start","capacity_or_residency",serde_json::json!({"target_pids":token.targets}));
        let mut acknowledged=Vec::new();let mut dead=Vec::new();
        for pid in &token.targets {
            let result=if !nixie_common::general::process_is_alive(*pid) {Ok(())}
                else if let Some(client)=clients.get(pid) {Self::hybrid_schedule_rpc(*pid,client,SchedulingArgs::Disable).await}
                else {Err(ScheduleError::InvalidClient(*pid))};
            if let Err(error)=result {
                self.hybrid.as_mut().unwrap().fail_closed(error.to_string());
                self.hybrid_trace("hybrid_stop_failed","disable_not_confirmed",serde_json::json!({"pid":pid,"error":error.to_string()}));
                return Err(error);
            }
            acknowledged.push(*pid);
            if !nixie_common::general::process_is_alive(*pid) {dead.push(*pid);}
            self.hybrid_pending_allocations.remove(pid);
            if let Some(client)=self.sched_queue.get_client_mut(*pid) {
                client.make_resident_idle(StopReason::PreemptedBy(incoming,PreemptionReason::RoundRobin));
            }
        }
        self.hybrid.as_mut().unwrap().finish_stop(&token,&acknowledged)
            .map_err(|error|ScheduleError::Unavailable(error.to_string()))?;
        self.hybrid_refresh_representative();
        // Keep the legacy stopped-target inventory for trace compatibility,
        // but only a live, successfully synchronized PID may authorize DMA.
        // An OS-dead cancellation never licenses reading its old allocations.
        let quiesced = acknowledged.iter().copied().filter(|pid| !dead.contains(pid)).collect::<HashSet<_>>();
        self.hybrid_trace("hybrid_active_set","all_live_stopped",serde_json::json!({
            "target_pids":token.targets,"acknowledged_pids":acknowledged,"os_confirmed_dead_pids":dead,
            "quiesced_pids":quiesced,"all_quiesced":true}));
        Ok(quiesced)
    }

    fn hybrid_cancel_dead_candidate(&mut self, pid:i32, stage:&str, client_present:Option<bool>) -> Result<bool,ScheduleError> {
        let Some(observed) = hybrid_candidate_check(pid, client_present)? else { return Ok(false); };
        // This boundary runs only before new admission, after any migration
        // run_checked has drained its workers. It grants no copy authority.
        retire_dead_hybrid_candidate(self.hybrid.as_mut().unwrap(), &mut self.hybrid_pending_allocations, pid)?;
        self.sched_queue.remove_client(pid);
        self.hybrid_refresh_representative();
        if self.hybrid.as_ref().unwrap().is_empty() { self.sched_queue.cooldown(None); }
        self.hybrid_trace("hybrid_admission_cancelled_os_dead", stage, serde_json::json!({
            "pid":pid,"os_confirmed_dead":true,"os_death_observed_ns":observed,
            "enable_submitted":false,"migration_authorized":false,"copy_success":false,
            "data_ready":false
        }));
        Ok(true)
    }

    async fn hybrid_enable(&mut self,pid:i32,resident:u64,pending:u64)->Result<(),ScheduleError> {
        if self.hybrid_cancel_dead_candidate(pid,"before_admission",None)? { return Ok(()); }
        let client=self.list.read().await.get(&pid).map(|handle|handle.client());
        if self.hybrid_cancel_dead_candidate(pid,"after_client_lookup",Some(client.is_some()))? { return Ok(()); }
        let client=client.ok_or(ScheduleError::InvalidClient(pid))?;
        let permit=self.hybrid.as_ref().unwrap().prepare_admission(pid,resident,pending,0)
            .map_err(|error|ScheduleError::Unavailable(error.to_string()))?;
        // Probe the protocol while this incoming client is still paused.
        // A legacy/misconfigured client must never receive a first Hybrid Enable.
        Self::hybrid_schedule_rpc(pid,&client,SchedulingArgs::Disable).await?;
        if self.hybrid_cancel_dead_candidate(pid,"after_disable",Some(true))? { return Ok(()); }
        let mut candidates=self.hybrid.as_ref().unwrap().members();if !candidates.contains(&pid) {candidates.push(pid);}
        self.hybrid_trace("hybrid_admission","before_enable",serde_json::json!({
            "pid":pid,"candidate_pids":candidates,"managed_resident_bytes":resident,
            "pending_bytes":pending,"restore_bytes":0,"inventory_complete":true}));
        if let Err(error)=Self::hybrid_schedule_rpc(pid,&client,SchedulingArgs::Enable).await {
            // An uncertain transport can mean Enable ran. Track conservatively,
            // then close that gate and poison the group; never migrate afterwards.
            let _=self.hybrid.as_mut().unwrap().commit_enabled(permit,nixie_common::general::monotonic_timestamp_ns().unwrap_or(0));
            let _=Self::hybrid_schedule_rpc(pid,&client,SchedulingArgs::Disable).await;
            self.hybrid.as_mut().unwrap().fail_closed(error.to_string());return Err(error);
        }
        if let Err(error)=self.hybrid.as_mut().unwrap().commit_enabled(permit,nixie_common::general::monotonic_timestamp_ns().unwrap_or(0)) {
            let _=Self::hybrid_schedule_rpc(pid,&client,SchedulingArgs::Disable).await;
            self.hybrid.as_mut().unwrap().fail_closed(error.to_string());
            return Err(ScheduleError::Unavailable(error.to_string()));
        }
        self.sched_queue.hybrid_remove_normal_requests(pid);
        self.sched_queue.get_client_mut_or_insert(pid).make_active();
        self.active_client=ActiveClientState::Active{pid,since:Instant::now()};
        let cooldown = self.sched_queue.research_cooldown(super::research::ResearchPolicy::QUANTUM);
        self.sched_queue.cooldown(Some(cooldown));
        self.hybrid_trace("hybrid_active_set","enable",serde_json::json!({"enabled_pid":pid}));
        Ok(())
    }

    async fn handle_hybrid_request(&mut self,incoming:i32,mem_req:Option<Box<MemoryRequest>>)->Result<(),ScheduleError> {
        let started=schedule_event("schedule_switch_start",incoming,None);
        if !nixie_common::general::process_is_alive(incoming) {
            self.sched_queue.remove_client(incoming);
            schedule_event("schedule_switch_end",incoming,started);return Ok(());
        }
        let requested=mem_req.as_ref().map(|request|request.mem_req.iter().flat_map(|(_,sizes)|sizes).sum::<u64>()).unwrap_or(0);
        let (resident,off)=self.hybrid_inventory().await?;
        let group=self.hybrid.as_ref().unwrap();
        if mem_req.is_none() && group.contains(incoming) {
            self.hybrid_trace("hybrid_request_already_enabled","stale_normal_request",serde_json::json!({"pid":incoming}));
            schedule_event("schedule_switch_end",incoming,started);return Ok(());
        }
        let retain=mem_req.is_none() && self.hybrid_pending_allocations.is_empty()
            && off.get(&incoming).copied().unwrap_or(0)==0
            && group.prepare_admission(incoming,resident,0,0).is_ok();
        if retain {
            self.hybrid_enable(incoming,resident,0).await?;
        } else {
            let quiesced=self.hybrid_stop_all(incoming).await?;
            self.hybrid.as_ref().unwrap().assert_migration_safe(&quiesced.iter().copied().collect::<Vec<_>>())
                .map_err(|error|ScheduleError::Unavailable(error.to_string()))?;
            let needs_restore=mem_req.is_some()
                && self.hybrid_inventory().await?.1.get(&incoming).copied().unwrap_or(0)>0;
            let shared=self.list.clone();let control=shared.write().await;
            if needs_restore {
                Self::perform_migration(incoming,-1,None,None,&control,self.data_manager.clone(),
                    Some((self.hybrid.as_ref().unwrap().epoch(),&quiesced))).await?;
            }
            Self::perform_migration(incoming,-1,None,mem_req,&control,self.data_manager.clone(),
                Some((self.hybrid.as_ref().unwrap().epoch(),&quiesced))).await?;
            drop(control);
            let (actual,residual)=self.hybrid_inventory().await?;
            if residual.get(&incoming).copied().unwrap_or(0)!=0 {
                self.hybrid.as_mut().unwrap().fail_closed("incoming off-GPU handles remain");
                return Err(ScheduleError::Unavailable("Hybrid restore incomplete; refusing Enable".into()));
            }
            if requested>0 {self.hybrid_pending_allocations.insert(incoming,requested);}
            let pending=self.hybrid_pending_allocations.values().try_fold(0u64,|sum,size|sum.checked_add(*size))
                .ok_or_else(||ScheduleError::Unavailable("Hybrid pending reservation overflow".into()))?;
            self.hybrid_enable(incoming,actual,pending).await?;
        }
        schedule_event("schedule_switch_end",incoming,started);
        Ok(())
    }


    async fn perform_migration(
        incoming_pid: i32,
        active_pid: i32,
        disable_fut: Option<tokio::task::JoinHandle<Result<Result<nixie_common::rpc::ScheduleAck, String>, tarpc::client::RpcError>>>, // future of dev sync completion
        mem_req: Option<Box<MemoryRequest>>,
        control: &LinkedHashMap<i32, DaemonServerHandle>,
        data_manager: DataManagerHandle,
        hybrid_quiesced: Option<(u64, &HashSet<i32>)>,
    ) -> Result<Option<u64>, ScheduleError> {
        let mut swap_out = None;
        // disable current process if needed; and migrate VRAM
        if incoming_pid != active_pid || mem_req.is_some()
            || nixie_common::experimental_residency_budget().is_some() {
            // get info about incoming process
            let Some(new_handle) = control.get(&incoming_pid) else {
                return Err(ScheduleError::InvalidClient(incoming_pid));
            };
            let (incoming_request, devs) = if let Some(mem_req) = mem_req {
                let requirement = {
                    let mut req_map = HashMap::new();
                    let dev_mapping = new_handle.dev_mapping();
                    for (local_dev, entries) in mem_req.mem_req.into_iter() {
                        let size = entries.iter().sum::<u64>();
                        if size > 0 {
                            let real_dev = dev_mapping
                                .visible_to_real(local_dev)
                                .ok_or_else(|| ScheduleError::Unavailable(format!(
                                    "Device mapping not found for local device id {:?} of process {}",
                                    local_dev, incoming_pid
                                )))?;
                            req_map.insert(real_dev, size);
                        }
                    }
                    req_map
                };
                let devs = requirement.keys().cloned().collect();
                (DeviceRequestArgs::Allocation(requirement), devs)
            } else {
                let (para, fut) = CallParameter::new(ProcessResidualRequest {
                    pid: incoming_pid,
                    on_gpu: false,
                    gpu_list: (0..MAX_GPUS).map(|i| GlobalDeviceId(i as i32)).collect(),
                });
                let _ = new_handle
                    .inst_tx()
                    .send(ProcCtlReq::ListProcessResidual(para));
                let res = fut
                    .await
                    .expect("Failed to get incoming process residual data");
                let devs = res.allocations.keys().cloned().collect();
                (DeviceRequestArgs::ResidualData(res), devs)
            };

            // make sure the current process is device-synchronized
            if let Some(fut) = disable_fut {
                fut.await
                    .map_err(|error| ScheduleError::Unavailable(format!("Disable task failed: {}",error)))?
                    .map_err(|e| ScheduleError::RpcError("schedule out", active_pid, e))?
                    .map_err(ScheduleError::Unavailable)?;
            }

            let others = collect_all_residuals(
                control
                    .iter()
                    .filter_map(|(pid, handle)| {
                        if *pid != incoming_pid {
                            Some((*pid, handle))
                        } else {
                            None
                        }
                    })
                    .collect::<Vec<_>>()
                    .as_slice(),
                true,
                devs,
            )
            .await;

            let pending_allocation = match &incoming_request {
                DeviceRequestArgs::Allocation(request) => request.clone(),
                DeviceRequestArgs::ResidualData(_) => HashMap::new(),
            };
            let mut others = others;
            if nixie_common::experimental_residency_budget().is_some() {
                others.retain(|(pid, _, _, _)| nixie_common::general::process_is_alive(*pid));
            }
            let managed_headroom = if let Some(budget) = nixie_common::experimental_residency_budget() {
                // Include the incoming process's already-resident handles as well
                // as every donor. Sidecar admission sends before taking its table.
                let inventory = collect_all_residuals(
                    control.iter().filter(|(pid, handle)| !handle.inst_tx().is_closed() && nixie_common::general::process_is_alive(**pid)).map(|(pid, handle)| (*pid, handle)).collect::<Vec<_>>().as_slice(),
                    true, (0..MAX_GPUS).map(|index| GlobalDeviceId(index as i32)).collect(),
                ).await;
                if control.iter().any(|(pid, handle)| !handle.inst_tx().is_closed() && nixie_common::general::process_is_alive(*pid)
                    && !inventory.iter().any(|(seen, _, _, _)| seen == pid)) {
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
            ) else {
                return Err(ScheduleError::Unavailable(
                    "Cannot create migration task".to_string(),
                ));
            };
            // for statistics
            swap_out = task.get_out_from_gpu().first().map(|(_, spec, _, _)| {
                spec.device_map
                    .values()
                    .map(|entries| entries.iter().map(|entry| entry.size as u64).sum::<u64>())
                    .sum::<u64>()
            });
            if let Some((epoch, quiesced)) = hybrid_quiesced {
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
            let migration_started = schedule_event("migration_task_start", incoming_pid, None);
            let outcome = if hybrid_quiesced.is_some() {
                task.run_checked().await
            } else {
                task.run().await;
                Ok(())
            };
            schedule_event("migration_task_end", incoming_pid, migration_started);
            outcome.map_err(ScheduleError::Unavailable)?;
            if let Some(budget) = nixie_common::experimental_residency_budget() {
                // This check is at the serialized admission boundary, after
                // migration and before Enable/new allocation. Status snapshots
                // from several actors are not an atomic residency measurement.
                let inventory = collect_all_residuals(
                    control.iter().filter(|(pid, handle)| !handle.inst_tx().is_closed() && nixie_common::general::process_is_alive(**pid))
                        .map(|(pid, handle)| (*pid, handle)).collect::<Vec<_>>().as_slice(),
                    true, (0..MAX_GPUS).map(|i| GlobalDeviceId(i as i32)).collect(),
                ).await;
                if control.iter().any(|(pid, handle)| !handle.inst_tx().is_closed() && nixie_common::general::process_is_alive(*pid)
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
        Ok(swap_out)
    }

    fn handle_activity_idle(&mut self, req: IdleRequest) {
        // TODO: LastActive
        let elapsed = req.time.elapsed();
        if elapsed > Duration::from_millis(1) {
            tracing::warn!(
                "Process {} sent idle request after {}ms, which is too long ago",
                req.pid,
                elapsed.as_millis()
            );
        }
        if let ActiveClientState::Active {
            pid: active_pid, ..
        } = self.active_client
            && let Some(client) = self.sched_queue.get_client_mut(req.pid)
            && active_pid == req.pid
        {
            client.make_resident_idle(StopReason::Idle);
            self.active_client = ActiveClientState::LastActive {
                pid: req.pid,
                last_active: Instant::now(),
            };
            tracing::debug!("Process {} becomes idle", req.pid);
            self.sched_queue.cooldown(None);
            return;
        }
        tracing::error!("Process {} becomes idle but is not active client", req.pid);
    }

    fn handle_activity_yield(&mut self, pid: i32) {
        if let ActiveClientState::Active {
            pid: active_pid, ..
        } = self.active_client
            && let Some(client) = self.sched_queue.get_client_mut(pid)
            && active_pid == pid
        {
            client.make_resident_idle(StopReason::YieldAndPending);
            self.active_client = ActiveClientState::LastActive {
                pid,
                last_active: Instant::now(),
            };
            self.sched_queue.cooldown(None);
        }
        // it's ok that the incoming pid is not active, we just ignore it
    }
}

async fn collect_all_residuals(
    list: &[(i32, &DaemonServerHandle)],
    on_gpu: bool,
    gpu_list: Vec<GlobalDeviceId>,
) -> Vec<(
    i32,
    ProcessResidualData,
    SidecarClient,
    Arc<DeviceOrdinalMapping>,
)> {
    let fut_list = list
        .iter()
        .map(|(pid, handle)| {
            let (para, fut) = CallParameter::new(ProcessResidualRequest {
                pid: *pid,
                on_gpu,
                gpu_list: gpu_list.clone(),
            });
            let _ = handle.inst_tx().send(ProcCtlReq::ListProcessResidual(para));
            tokio::time::timeout(
                Duration::from_millis(1200),
                futures::FutureExt::map(fut, move |res| {
                    res.map(|data| {
                        let mapping = handle.dev_mapping().clone();
                        (*pid, data, handle.client().clone(), mapping)
                    })
                }),
            )
        })
        .collect::<Vec<_>>();
    let fut_pids = list.iter().map(|(pid, _)| *pid).collect::<Vec<_>>();
    let results = futures::future::join_all(fut_list).await;
    let res = results
        .into_iter()
        .filter_map(|x| x.ok().flatten())
        .collect::<Vec<_>>();
    if res.len() < fut_pids.len() {
        tracing::warn!(
            "Failed to collect all residuals: expected {:?}, got {:?}",
            fut_pids,
            res.iter().map(|(pid, _, _, _)| *pid).collect::<Vec<_>>()
        );
    }
    res
}
