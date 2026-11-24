//! Default-off whole-process transfer for a sealed two-process microbenchmark.
//! Independent allocations/default stream/single submission owner are explicit scope.
use super::*;
use crate::control::{ExperimentAction as Action, ExperimentPauseMode as Mode,
    ExperimentTransferArgs as Args, ExperimentTransferResponse as Response,
    ExperimentIdentity as Identity, ExperimentHandle as Handle};
use nixie_common::rpc::{BoundedScheduleArgs,BoundedScheduleAction as GateAction,
    BoundedScheduleAck,BOUNDED_SCOPE,bounded_token_valid};
use serde::Serialize;

#[derive(Default)]
pub(super) struct BoundedState {
    held: Option<Args>,
    last_sequence: u64,
    failure: Option<String>,
}
impl BoundedState {
    pub(super) fn has_held(&self)->bool {self.held.is_some()}
    pub(super) fn protected_observer(&self)->Option<i32> {
        self.held.as_ref().filter(|r|r.pause_mode!=Mode::Global).map(|r|r.observer.pid)
    }
}
#[derive(Clone,Serialize)]
struct Inventory { identity:Identity, on_gpu:Vec<Handle>, off_gpu:Vec<Handle> }

fn identity_matches(want:&Identity)->Result<(),String> {
    if want.pid<=0 || want.starttime_ticks==0 || !nixie_common::general::process_is_alive(want.pid) {
        return Err("bounded identity is not a live process".into());
    }
    let text=std::fs::read_to_string(format!("/proc/{}/stat",want.pid)).map_err(|e|e.to_string())?;
    let suffix=text.rsplit_once(')').ok_or("invalid proc stat")?.1;
    let actual=suffix.split_whitespace().nth(19).ok_or("missing proc starttime")?
        .parse::<u64>().map_err(|e|e.to_string())?;
    if actual!=want.starttime_ticks {return Err("bounded PID generation mismatch".into());}
    Ok(())
}
fn sorted(mut values:Vec<Handle>)->Vec<Handle> {values.sort();values}
fn validate_shape(args:&Args)->Result<(),String> {
    if !bounded_token_valid(&args.session_id) || !bounded_token_valid(&args.operation_id)
        || args.operation_id!=format!("{}-{}",args.session_id,args.sequence) || args.sequence==0
        || args.device!=0 || args.sealed_scope!=BOUNDED_SCOPE || args.victim.pid==args.observer.pid {
        return Err("invalid bounded command identity/scope/device/sequence".into());
    }
    const M:u64=1024*1024;
    if ![16*M,256*M,1024*M].contains(&args.expected_bytes) {return Err("bounded payload must be 16/256/1024 MiB".into());}
    for handles in [&args.expected_handles,&args.observer_handles] {
        if handles.is_empty() || handles.len()>64 {return Err("bounded handle list is empty or too long".into());}
        let mut unique=std::collections::BTreeSet::new();
        for h in handles {
            if h.idx==0 || h.generation==0 || h.bytes==0 || h.bytes>nixie_common::MAX_ALLOCATION_SIZE as u64
                || !unique.insert((h.idx,h.generation)) {return Err("invalid/duplicate bounded handle".into());}
        }
    }
    if args.expected_handles.iter().map(|h|h.bytes).sum::<u64>()!=args.expected_bytes
        || args.observer_handles.iter().map(|h|h.bytes).sum::<u64>()>64*M {
        return Err("bounded whole-victim or observer size mismatch".into());
    }
    Ok(())
}
fn same_session(evicted:&Args,restoring:&Args)->bool {
    evicted.session_id==restoring.session_id && evicted.pause_mode==restoring.pause_mode
        && evicted.victim==restoring.victim && evicted.observer==restoring.observer
        && evicted.expected_bytes==restoring.expected_bytes && evicted.device==restoring.device
        && sorted(evicted.expected_handles.clone())==sorted(restoring.expected_handles.clone())
        && sorted(evicted.observer_handles.clone())==sorted(restoring.observer_handles.clone())
}

impl Scheduler {
    fn bounded_event(&self,args:&Args,phase:&str,extra:serde_json::Value) {
        tracing::debug!("NIXIE_EVENT {}",serde_json::json!({
            "event_type":"bounded_transfer","schema":1,"phase":phase,
            "session_id":args.session_id,"operation_id":args.operation_id,"sequence":args.sequence,
            "action":args.action,"pause_mode":args.pause_mode,"victim_pid":args.victim.pid,
            "observer_pid":args.observer.pid,"device":args.device,
            "epoch":self.hybrid.as_ref().map(|g|g.epoch()),
            "monotonic_ns":nixie_common::general::monotonic_timestamp_ns(),"extra":extra,
        }));
    }

    pub(super) fn bounded_scope_failure(&mut self,reason:&str) {
        if let Some(args)=self.bounded_state.held.clone() {
            self.bounded_event(&args,"failure",serde_json::json!({"error":reason,"held":true,"scope_violation":true}));
            self.bounded_state.failure=Some(reason.into());
        }
    }

    pub(super) fn bounded_filter_activity(&mut self,pid:i32,data:&ActivityUpdate)->bool {
        let Some(args)=self.bounded_state.held.clone() else {return false;};
        if pid==args.victim.pid {
            let unsupported=matches!(data.content,ActivityUpdateContent::YieldThenRequestSchedulingAndMem{..});
            self.bounded_event(&args,"held_activity",serde_json::json!({"pid":pid,"message_id":data.message_id,
                "scope_violation":unsupported,"request_deferred":!unsupported}));
            if unsupported {self.bounded_scope_failure("held victim requested new allocation");}
            // Enable after a validated restore releases existing sidecar wait tickets.
            return true;
        }
        let violation=pid!=args.observer.pid || !matches!(data.content,ActivityUpdateContent::RequestScheduling);
        if violation {
            self.bounded_event(&args,"held_activity",serde_json::json!({"pid":pid,"scope_violation":true}));
            self.bounded_scope_failure("bounded observer/third client changed frozen activity");
            return true;
        }
        false
    }

    async fn bounded_rpc(&self,args:&Args,pid:i32,action:GateAction)->Result<BoundedScheduleAck,String> {
        let client=self.list.read().await.get(&pid).map(|h|h.client()).ok_or("bounded client absent")?;
        let epoch=self.hybrid.as_ref().ok_or("Hybrid absent")?.epoch();
        let mut ctx=tarpc::context::current();ctx.deadline=Instant::now()+Duration::from_secs(8);
        let ack=client.bounded_schedule(ctx,BoundedScheduleArgs{session_id:args.session_id.clone(),
            operation_id:args.operation_id.clone(),epoch,action}).await.map_err(|e|e.to_string())??;
        if ack.protocol_version!=1 || ack.session_id!=args.session_id || ack.operation_id!=args.operation_id
            || ack.epoch!=epoch || ack.pid!=pid || ack.device!=0 || ack.action!=action
            || !ack.single_host_thread || ack.sealed_scope!=BOUNDED_SCOPE
            || (action==GateAction::Disable && (!ack.sync_success || ack.active_leases!=0 || ack.sequence.is_none()
                || ack.default_stream_pending.is_none())) {return Err("bounded acknowledgement mismatch".into());}
        Ok(ack)
    }

    async fn bounded_inventory(&self,id:&Identity)->Result<Inventory,String> {
        identity_matches(id)?;
        let (sender,mapping)={let list=self.list.read().await;let h=list.get(&id.pid).ok_or("bounded inventory client absent")?;
            (h.inst_tx().clone(),h.dev_mapping())};
        if mapping.real_to_visible(GlobalDeviceId(0)).is_none() {return Err("bounded device not exposed".into());}
        let mut sides=Vec::new();
        for on_gpu in [true,false] {
            let (param,future)=CallParameter::new(ProcessResidualRequest{pid:id.pid,on_gpu,
                gpu_list:(0..MAX_GPUS).map(|i|GlobalDeviceId(i as i32)).collect()});
            sender.send(ProcCtlReq::ListProcessResidual(param)).map_err(|_|"bounded inventory channel closed")?;
            let values=tokio::time::timeout(Duration::from_millis(1200),future).await
                .map_err(|_|"bounded inventory timeout")?.ok_or("bounded inventory response absent")?;
            if values.pid!=id.pid {return Err("bounded inventory PID mismatch".into());}
            let mut entries=Vec::new();
            for (device,handles) in values.allocations {
                if device!=GlobalDeviceId(0) && !handles.is_empty() {return Err("bounded inventory spans devices".into());}
                for h in handles {
                    if h.on_gpu!=on_gpu {return Err("bounded inventory residency mismatch".into());}
                    entries.push(Handle{idx:h.handle_idx.idx.get(),generation:h.handle_idx.alloc_generation,bytes:h.size as u64});
                }
            }
            sides.push(sorted(entries));
        }
        identity_matches(id)?;
        Ok(Inventory{identity:id.clone(),on_gpu:sides.remove(0),off_gpu:sides.remove(0)})
    }

    async fn bounded_snapshot(&self,args:&Args,stage:&str,victim_on_gpu:bool)->Result<(Inventory,Inventory),String> {
        let victim=self.bounded_inventory(&args.victim).await?;
        let observer=self.bounded_inventory(&args.observer).await?;
        self.bounded_event(args,"inventory",serde_json::json!({"stage":stage,"observed_victim":victim,
            "observed_observer":observer,"victim_expected_on_gpu":victim_on_gpu}));
        let expected=sorted(args.expected_handles.clone());
        if (if victim_on_gpu {&victim.on_gpu} else {&victim.off_gpu})!=&expected
            || !(if victim_on_gpu {&victim.off_gpu} else {&victim.on_gpu}).is_empty()
            || observer.on_gpu!=sorted(args.observer_handles.clone()) || !observer.off_gpu.is_empty() {
            return Err(format!("bounded exact whole-process inventory mismatch at {stage}"));
        }
        Ok((victim,observer))
    }

    async fn bounded_enable(&mut self,args:&Args,pid:i32,phase:&str)->Result<(),String> {
        identity_matches(if pid==args.victim.pid {&args.victim} else {&args.observer})?;
        let (resident,_)=self.hybrid_inventory().await.map_err(|e|e.to_string())?;
        let pending=self.hybrid_pending_allocations.values().try_fold(0u64,|s,b|s.checked_add(*b)).ok_or("pending overflow")?;
        let permit=self.hybrid.as_ref().unwrap().prepare_admission(pid,resident,pending,0).map_err(|e|e.to_string())?;
        let enabled=self.bounded_rpc(args,pid,GateAction::Enable).await;
        if let Err(error)=enabled {
            let _=self.bounded_rpc(args,pid,GateAction::Disable).await;
            self.hybrid.as_mut().unwrap().fail_closed(error.clone());return Err(error);
        }
        if let Err(error)=self.hybrid.as_mut().unwrap().commit_enabled(permit,
            nixie_common::general::monotonic_timestamp_ns().unwrap_or(0)) {
            let _=self.bounded_rpc(args,pid,GateAction::Disable).await;
            self.hybrid.as_mut().unwrap().fail_closed(error.to_string());return Err(error.to_string());
        }
        self.sched_queue.bounded_forget_requests(pid);
        self.sched_queue.get_client_mut_or_insert(pid).make_active();
        self.hybrid_refresh_representative();
        self.bounded_event(args,phase,serde_json::json!({"pid":pid,"ack":enabled.unwrap(),"active_pids":self.hybrid.as_ref().unwrap().members()}));
        Ok(())
    }

    pub(super) async fn handle_bounded_transfer(&mut self,args:Args)->Result<Response,String> {
        // Reject before altering any normal path if the feature is not explicitly enabled.
        if std::env::var("NIXIE_BOUNDED_EVICTION").as_deref()!=Ok("1") {return Err("bounded experiment disabled".into());}
        self.bounded_event(&args,"request",serde_json::json!({"request":args}));
        let result=self.execute_bounded_transfer(&args).await;
        if let Err(error)=&result {
            self.bounded_event(&args,"failure",serde_json::json!({"error":error,"held":self.bounded_state.has_held()}));
            self.bounded_state.failure=Some(error.clone());
            // Never manufacture a completed transfer, reopen B, or authorize later copies.
            if self.bounded_state.has_held() {self.hybrid.as_mut().unwrap().fail_closed(error.clone());}
        }
        result
    }

    async fn execute_bounded_transfer(&mut self,args:&Args)->Result<Response,String> {
        validate_shape(args)?;
        if std::env::var("NIXIE_BOUNDED_SESSION").ok().as_deref()!=Some(&args.session_id)
            || !nixie_common::general::event_trace_enabled() || self.hybrid_max_active!=2
            || std::env::var("NIXIE_RESEARCH_SCHEDULER").as_deref()!=Ok("fifo") {
            return Err("bounded requires matching session, Hybrid=2, FIFO, and tracing".into());
        }
        if self.bounded_state.failure.is_some() {return Err("bounded session is permanently failed".into());}
        if args.sequence!=self.bounded_state.last_sequence.checked_add(1).ok_or("sequence exhausted")? {
            return Err("bounded operation sequence is stale or skipped".into());
        }
        match args.action {
            Action::Evict if self.bounded_state.has_held()=>return Err("bounded victim already held".into()),
            Action::Restore if !self.bounded_state.held.as_ref().is_some_and(|h|same_session(h,args))=>
                return Err("bounded restore does not match the held session".into()),
            _=>{}
        }
        identity_matches(&args.victim)?;identity_matches(&args.observer)?;
        let registered=self.list.read().await.keys().copied().collect::<HashSet<_>>();
        if registered!=HashSet::from([args.victim.pid,args.observer.pid]) {return Err("bounded requires exactly the sealed A/B clients".into());}
        let observer_probe=self.bounded_rpc(args,args.observer.pid,GateAction::Probe).await?;
        let victim_probe=self.bounded_rpc(args,args.victim.pid,GateAction::Probe).await?;
        if !observer_probe.was_running || !self.hybrid.as_ref().unwrap().contains(args.observer.pid) {
            return Err("bounded observer must already hold an execution permit".into());
        }
        let victim_permitted=self.hybrid.as_ref().unwrap().contains(args.victim.pid);
        if (args.action==Action::Evict && (!victim_probe.was_running || !victim_permitted))
            || (args.action==Action::Restore && (victim_probe.was_running || victim_permitted)) {
            return Err("bounded victim must be active before evict and held before restore".into());
        }
        let before_on=args.action==Action::Evict || args.pause_mode==Mode::Control;
        self.bounded_snapshot(args,"before_stop",before_on).await?;
        if args.pause_mode!=Mode::Control {
            if self.data_manager.shm.capacity() as u64<=args.expected_bytes+2*nixie_common::MAX_ALLOCATION_SIZE as u64 {
                return Err("bounded SHM must exceed payload plus per-PID 256MiB reserve".into());
            }
            if args.action==Action::Evict && self.data_manager.shm.free_blocks_count().0 as u64
                *(nixie_common::MIN_ALLOCATION_SIZE as u64)<args.expected_bytes {return Err("bounded SHM free capacity insufficient".into());}
            if args.action==Action::Restore {
                let free=crate::staticly::get_nvml().device_by_index(0).map_err(|e|e.to_string())?
                    .memory_info().map_err(|e|e.to_string())?.free;
                if free<=args.expected_bytes+1024*1024*1024 {return Err("bounded restore needs payload plus >1GiB physical free".into());}
                let (resident,_)=self.hybrid_inventory().await.map_err(|e|e.to_string())?;
                let pending=self.hybrid_pending_allocations.values().sum::<u64>();
                self.hybrid.as_ref().unwrap().prepare_admission(args.victim.pid,resident,pending,args.expected_bytes).map_err(|e|e.to_string())?;
            }
        }
        self.bounded_event(args,"validated",serde_json::json!({"observer_probe":observer_probe,"victim_probe":victim_probe,"scope":BOUNDED_SCOPE}));
        let targets=if args.pause_mode==Mode::Global {vec![args.observer.pid,args.victim.pid]} else {vec![args.victim.pid]};
        let token=if args.pause_mode==Mode::Global {
            self.hybrid.as_mut().unwrap().begin_stop(&targets)
        } else {self.hybrid.as_mut().unwrap().begin_subset_stop(&targets)}.map_err(|e|e.to_string())?;
        // Install quarantine before waiting for acknowledgements; failures never reopen B.
        if args.action==Action::Evict {self.bounded_state.held=Some(args.clone());}
        self.sched_queue.bounded_forget_requests(args.victim.pid);
        self.bounded_event(args,"stop_begin",serde_json::json!({"target_pids":token.targets,"stop_epoch":token.epoch}));
        let mut acks=Vec::new();
        for pid in &token.targets {
            identity_matches(if *pid==args.victim.pid {&args.victim} else {&args.observer})?;
            let ack=self.bounded_rpc(args,*pid,GateAction::Disable).await?;
            self.bounded_event(args,"stop_ack",serde_json::json!({"ack":ack}));acks.push(ack);
        }
        let acknowledged=acks.iter().map(|a|a.pid).collect::<Vec<_>>();
        if acknowledged!=token.targets {return Err("bounded stop acknowledgements differ from exact targets".into());}
        self.hybrid.as_mut().unwrap().finish_stop(&token,&acknowledged).map_err(|e|e.to_string())?;
        for pid in &token.targets {
            self.hybrid_pending_allocations.remove(pid);
            self.sched_queue.bounded_forget_requests(*pid);
            self.sched_queue.get_client_mut_or_insert(*pid).make_resident_idle(StopReason::PreemptedBy(args.victim.pid,PreemptionReason::RoundRobin));
        }
        self.hybrid_refresh_representative();
        self.hybrid.as_ref().unwrap().assert_migration_safe(&[args.victim.pid]).map_err(|e|e.to_string())?;
        self.bounded_snapshot(args,"after_stop",before_on).await?;
        let mut cycle=None;
        if args.pause_mode!=Mode::Control {
            self.bounded_snapshot(args,"immediately_before_copy",before_on).await?;
            let (client,mapping)={let list=self.list.read().await;let h=list.get(&args.victim.pid).ok_or("victim client disappeared")?;(h.client(),h.dev_mapping())};
            let mut entries=Vec::new();
            for h in &args.expected_handles {
                let handle_idx=nixie_common::shm::PhysicalMemoryHandleId::new(h.generation,std::num::NonZeroU32::new(h.idx).ok_or("zero handle")?);
                let id=BufferId{pid:args.victim.pid,device_id:GlobalDeviceId(0),block_id:handle_idx,size:h.bytes as u32};
                if args.action==Action::Restore && (self.data_manager.shm.get_buffer(&id).is_none()
                    || self.data_manager.hostmem.contains(&id) || self.data_manager.storage.contains(&id)) {
                    return Err("bounded restore requires exact SHM-resident whole handles".into());
                }
                entries.push(MigrationSpecEntry{size:h.bytes as u32,handle_idx,ready_for_pcie_xfer:true});
            }
            let transfer=(args.victim.pid,MigrationSpec{device_map:HashMap::from([(GlobalDeviceId(0),entries)])},client,mapping);
            let (out,incoming)=if args.action==Action::Evict {(vec![transfer],None)} else {(Vec::new(),Some(transfer))};
            identity_matches(&args.victim)?;identity_matches(&args.observer)?;
            self.bounded_event(args,"copy_begin",serde_json::json!({"whole_handles":args.expected_handles,"expected_bytes":args.expected_bytes}));
            let task=DataMigrationTask::new(out,incoming,Vec::new(),Vec::new(),HashMap::new(),Vec::new(),Vec::new(),self.data_manager.clone());
            cycle=Some(task.run_bounded(&args.operation_id).await?);
            self.bounded_event(args,"copy_end",serde_json::json!({"migration_cycle_id":cycle,"success":true}));
        }
        let after_on=args.action==Action::Restore || args.pause_mode==Mode::Control;
        self.bounded_snapshot(args,"after_copy_or_control",after_on).await?;
        if args.pause_mode==Mode::Global {self.bounded_enable(args,args.observer.pid,"observer_resume").await?;}
        if args.action==Action::Restore {
            self.bounded_enable(args,args.victim.pid,"victim_resume").await?;
            self.bounded_state.held=None;
        }
        self.bounded_state.last_sequence=args.sequence;
        let response=Response{status:"PASS".into(),session_id:args.session_id.clone(),operation_id:args.operation_id.clone(),sequence:args.sequence,
            action:args.action,pause_mode:args.pause_mode,victim_pid:args.victim.pid,observer_pid:args.observer.pid,
            held:self.bounded_state.has_held(),expected_handles:args.expected_handles.clone(),stop_acks:acks,migration_cycle_id:cycle,
            completed_monotonic_ns:nixie_common::general::monotonic_timestamp_ns().unwrap_or(0),
            scope:"Sealed two-process protocol and host-observed copy envelopes; no GPU overlap claim".into()};
        self.bounded_event(args,if response.held {"held"} else {"complete"},serde_json::json!({"response":response}));
        Ok(response)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn args()->Args {Args{session_id:"test".into(),operation_id:"test-1".into(),sequence:1,action:Action::Evict,pause_mode:Mode::Local,
        device:0,victim:Identity{pid:20,starttime_ticks:1},observer:Identity{pid:10,starttime_ticks:2},expected_bytes:16<<20,
        expected_handles:vec![Handle{idx:1,generation:1,bytes:16<<20}],observer_handles:vec![Handle{idx:1,generation:1,bytes:8<<20}],sealed_scope:BOUNDED_SCOPE.into()}}
    #[test] fn shape_rejects_unbounded_duplicate_and_unknown_device() {
        assert!(validate_shape(&args()).is_ok());let mut a=args();a.device=1;assert!(validate_shape(&a).is_err());
        let mut a=args();a.expected_handles.push(a.expected_handles[0].clone());assert!(validate_shape(&a).is_err());
        let mut a=args();a.expected_bytes=32<<20;assert!(validate_shape(&a).is_err());
    }
    #[test] fn restore_requires_same_generation_and_process_instance() {
        let a=args();let mut b=a.clone();b.action=Action::Restore;b.sequence=2;b.operation_id="test-2".into();assert!(same_session(&a,&b));
        b.expected_handles[0].generation=2;assert!(!same_session(&a,&b));
        b=a.clone();b.victim.starttime_ticks+=1;assert!(!same_session(&a,&b));
    }
}
