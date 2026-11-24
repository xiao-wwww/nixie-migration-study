//! E5 finite three-role AB -> AC -> AB protocol. Ordinary scheduling is bypassed.
use super::*;
use nixie_common::cohort::{self as protocol,Action,Checkpoint,Config,GateAck,GateAction,GateRequest,Handle,Identity,Phase,Request,Response,Role,Strategy};
use crate::runtime::schedule::cohort_registry as registry;

pub(super) struct CohortState {
    config:Option<Config>,phase:Phase,operation_started_state:Phase,last_sequence:u64,last_request:Option<Request>,
    checkpoint:Option<Checkpoint>,failure:Option<String>,observed_exits:HashSet<i32>,
}
impl Default for CohortState {
    fn default()->Self {Self{config:None,phase:Phase::Unopened,operation_started_state:Phase::Unopened,last_sequence:0,last_request:None,checkpoint:None,failure:None,observed_exits:HashSet::new()}}
}
impl CohortState {
    fn exit_requires_retirement(&self,role:Role,pid:i32,strategy:Strategy)->Result<bool,&'static str> {
        if self.observed_exits.contains(&pid) {return Ok(false);}
        let expected=match role {
            Role::A=>matches!(self.phase,Phase::ABResumed|Phase::CReleased),
            Role::B=>matches!(self.phase,Phase::WaitingForBExit|Phase::ABResumed|Phase::ACRunning|Phase::CReleased)
                && (strategy==Strategy::Wait || self.phase==Phase::ABResumed),
            Role::C=>self.phase==Phase::ACRunning,
        };
        if expected {Ok(true)}else{Err("E5 participant exited outside its permitted completion phase")}
    }
}
fn sorted(mut handles:Vec<Handle>)->Vec<Handle> {handles.sort();handles}

impl Scheduler {
    fn cohort_event(&self,request:&Request,phase:&str,extra:serde_json::Value) {
        tracing::debug!("NIXIE_EVENT {}",serde_json::json!({"event_type":"e5_cohort","schema":1,
            "session_id":request.session_id,"operation_id":request.operation_id,"sequence":request.sequence,
            "action":request.action,"strategy":self.cohort_state.config.as_ref().map(|c|c.strategy),
            "phase":phase,"state":self.cohort_state.phase,"state_before":self.cohort_state.operation_started_state,
            "state_after":self.cohort_state.phase,"roles":self.cohort_state.config.as_ref().map(|c|&c.roles),
            "monotonic_ns":nixie_common::general::monotonic_timestamp_ns(),
            "active_pids":self.hybrid.as_ref().map(|g|g.members()),"extra":extra}));
    }
    pub(super) fn cohort_fail(&mut self,reason:&str) {
        self.cohort_state.phase=Phase::Failed;self.cohort_state.failure=Some(reason.into());registry::fail(reason.into());
        if let Some(group)=&mut self.hybrid {group.fail_closed(reason);}
        if let Some(request)=&self.cohort_state.last_request {self.cohort_event(request,"failure",serde_json::json!({"error":reason,"permanent":true}));}
    }
    fn cohort_config(&self)->Result<Config,String> {
        if let Some(error)=&self.cohort_state.failure {return Err(format!("E5 permanently failed: {error}"));}
        if let Some(error)=registry::failure() {return Err(format!("E5 registry failed: {error}"));}
        self.cohort_state.config.clone().ok_or("E5 cohort is not open".into())
    }
    async fn cohort_registered(&self,config:&Config)->Result<HashSet<i32>,String> {
        let pids=self.list.read().await.keys().copied().collect::<HashSet<_>>();
        for pid in &pids {
            let role=config.role_for(*pid).ok_or("E5 registry contains unknown client")?;
            protocol::check_identity(&config.roles[&role])?;
            if role==Role::C && !matches!(self.cohort_state.phase,Phase::ACRunning) {return Err("C is registered outside admitted phase".into());}
        }
        Ok(pids)
    }
    async fn cohort_rpc(&self,request:&Request,role:Role,action:GateAction)->Result<GateAck,String> {
        let config=self.cohort_config()?;let id=&config.roles[&role];protocol::check_identity(id)?;
        let client=self.list.read().await.get(&id.pid).map(|handle|handle.client()).ok_or("E5 sidecar absent")?;
        let epoch=self.hybrid.as_ref().ok_or("E5 requires Hybrid")?.epoch();
        let mut context=tarpc::context::current();context.deadline=Instant::now()+Duration::from_secs(8);
        let ack=client.cohort_schedule(context,GateRequest{session_id:request.session_id.clone(),operation_id:request.operation_id.clone(),epoch,action})
            .await.map_err(|e|e.to_string())??;
        if ack.protocol_version!=1 || ack.session_id!=request.session_id || ack.operation_id!=request.operation_id
            || ack.epoch!=epoch || ack.action!=action || ack.role!=role || ack.pid!=id.pid || ack.starttime_ticks!=id.starttime_ticks
            || ack.device!=0 || !ack.single_host_thread || ack.sealed_scope!=protocol::SCOPE || !ack.managed_inventory_complete
            || ack.credit.cap_bytes!=id.quota_bytes || ack.credit.pending_bytes.checked_add(ack.credit.logical_committed_bytes).is_none_or(|n|n>id.quota_bytes)
            || ack.on_gpu_handles.iter().chain(&ack.off_gpu_handles).map(|h|h.bytes).sum::<u64>()!=ack.credit.logical_committed_bytes
            || (action==GateAction::Disable && (ack.active_leases!=0 || !ack.sync_success || !ack.primary_context_verified || ack.quiesce_sequence.is_none() || ack.credit.pending_bytes!=0)) {
            return Err("E5 sidecar acknowledgement/credit/inventory mismatch".into());
        }
        protocol::check_identity(id)?;Ok(ack)
    }
    async fn cohort_b_inventory(&self,request:&Request,on_gpu:bool,stage:&str)->Result<GateAck,String> {
        let ack=self.cohort_rpc(request,Role::B,GateAction::Probe).await?;
        let expected=sorted(self.cohort_state.checkpoint.as_ref().ok_or("E5 B checkpoint absent")?.expected_handles.clone());
        if sorted(if on_gpu {ack.on_gpu_handles.clone()}else{ack.off_gpu_handles.clone()})!=expected
            || !(if on_gpu {&ack.off_gpu_handles}else{&ack.on_gpu_handles}).is_empty() || ack.credit.pending_bytes!=0 {
            return Err(format!("E5 exact whole-B inventory mismatch at {stage}"));
        }
        self.cohort_event(request,"inventory",serde_json::json!({"stage":stage,"role":"B","observed":ack,"expected_on_gpu":on_gpu,
            "state_manifest_sha256":self.cohort_state.checkpoint.as_ref().unwrap().state_manifest_sha256}));Ok(ack)
    }
    async fn cohort_enable(&mut self,request:&Request,role:Role,phase:&str)->Result<(),String> {
        let config=self.cohort_config()?;let id=&config.roles[&role];protocol::check_identity(id)?;
        let (resident,_)=self.hybrid_inventory().await.map_err(|e|e.to_string())?;
        // Credit ceilings are reserved headroom, explicitly distinct from real
        // residency. They prove admission safety, never three-workload pressure.
        let ceiling=config.roles[&Role::A].quota_bytes.checked_add(config.roles[&Role::B].quota_bytes.max(config.roles[&Role::C].quota_bytes)).ok_or("E5 quota overflow")?;
        let reserved=ceiling.checked_sub(resident).ok_or("E5 observed residency exceeds pair credit ceiling")?;
        let permit=self.hybrid.as_ref().ok_or("E5 Hybrid absent")?.prepare_admission(id.pid,resident,reserved,0).map_err(|e|e.to_string())?;
        let enabled=self.cohort_rpc(request,role,GateAction::Enable).await;
        if let Err(error)=enabled {
            let _=self.cohort_rpc(request,role,GateAction::Disable).await;return Err(error);
        }
        if let Err(error)=self.hybrid.as_mut().unwrap().commit_enabled(permit,nixie_common::general::monotonic_timestamp_ns().unwrap_or(0)) {
            let _=self.cohort_rpc(request,role,GateAction::Disable).await;return Err(error.to_string());
        }
        self.sched_queue.bounded_forget_requests(id.pid);self.sched_queue.get_client_mut_or_insert(id.pid).make_active();self.hybrid_refresh_representative();
        self.cohort_event(request,phase,serde_json::json!({"role":role,"ack":enabled.unwrap(),"observed_resident_bytes":resident,
            "reserved_credit_headroom_bytes":reserved,"pair_credit_ceiling_bytes":ceiling,"not_an_actual_ABC_pressure_measurement":true}));Ok(())
    }
    async fn cohort_stop(&mut self,request:&Request,roles:&[Role],global:bool)->Result<Vec<GateAck>,String> {
        let config=self.cohort_config()?;let pids=roles.iter().map(|r|config.roles[r].pid).collect::<Vec<_>>();
        let token=if global {self.hybrid.as_mut().unwrap().begin_stop(&pids)}else{self.hybrid.as_mut().unwrap().begin_subset_stop(&pids)}.map_err(|e|e.to_string())?;
        if token.targets.iter().any(|pid|!pids.contains(pid)) {return Err("E5 stop token includes an unauthorized role".into());}
        self.cohort_event(request,"stop_begin",serde_json::json!({"target_pids":token.targets,"stop_epoch":token.epoch}));
        let mut acks=Vec::new();
        for pid in &token.targets {
            let role=config.role_for(*pid).ok_or("E5 stop includes unknown client")?;
            let ack=self.cohort_rpc(request,role,GateAction::Disable).await?;
            self.cohort_event(request,"stop_ack",serde_json::json!({"ack":ack}));acks.push(ack);
        }
        let confirmed=acks.iter().map(|a|a.pid).collect::<Vec<_>>();self.hybrid.as_mut().unwrap().finish_stop(&token,&confirmed).map_err(|e|e.to_string())?;
        for pid in &token.targets {
            self.hybrid_pending_allocations.remove(pid);self.sched_queue.bounded_forget_requests(*pid);
            self.sched_queue.get_client_mut_or_insert(*pid).make_resident_idle(StopReason::PreemptedBy(config.roles[&Role::B].pid,PreemptionReason::RoundRobin));
        }
        self.hybrid_refresh_representative();Ok(acks)
    }
    fn cohort_no_residual(&self,pid:i32)->bool {
        !self.data_manager.shm.dump_buffers().keys().any(|id|id.pid==pid)
            && !self.data_manager.hostmem.dump_buffers().keys().any(|id|id.pid==pid)
            && !self.data_manager.storage.dump_buffers().keys().any(|id|id.pid==pid)
    }
    async fn cohort_confirm_exit(&mut self,request:&Request,role:Role)->Result<(),String> {
        let config=self.cohort_config()?;let id=&config.roles[&role];
        request.exit_receipt.as_ref().ok_or("E5 exit receipt is required")?.validate(role,id)?;
        if std::path::Path::new(&format!("/proc/{}",id.pid)).exists() || self.list.read().await.contains_key(&id.pid) || !self.cohort_no_residual(id.pid) {
            return Err("E5 role has not actually exited/deregistered/released all residency".into());
        }
        self.hybrid.as_mut().unwrap().release_member(id.pid).map_err(|e|e.to_string())?;
        self.hybrid_pending_allocations.remove(&id.pid);self.sched_queue.remove_client(id.pid);self.hybrid_refresh_representative();
        self.cohort_state.observed_exits.insert(id.pid);
        self.cohort_event(request,"role_exit",serde_json::json!({"role":role,"identity":id,"receipt":request.exit_receipt,"registry_absent":true,"all_residual_buffers_absent":true,"quota_authority_released":true}));Ok(())
    }
    async fn cohort_copy(&mut self,request:&Request,restore:bool)->Result<u64,String> {
        let config=self.cohort_config()?;let id=&config.roles[&Role::B];
        let checkpoint=self.cohort_state.checkpoint.clone().ok_or("E5 checkpoint absent")?;let bytes=checkpoint.validate()?;
        self.hybrid.as_ref().unwrap().assert_migration_safe(&[id.pid]).map_err(|e|e.to_string())?;
        let shm_capacity_bytes=self.data_manager.shm.capacity() as u64;
        let shm_free_bytes=(self.data_manager.shm.free_blocks_count().0 as u64)*(nixie_common::MIN_ALLOCATION_SIZE as u64);
        let required_shm_capacity_strict_bytes=bytes+2*nixie_common::MAX_ALLOCATION_SIZE as u64;
        if shm_capacity_bytes<=required_shm_capacity_strict_bytes {return Err("E5 SHM must exceed B payload plus 256MiB reserve".into());}
        if !restore && shm_free_bytes<bytes {return Err("E5 free SHM cannot hold all B handles".into());}
        let physical_free_bytes=if restore {
            let free=crate::staticly::get_nvml().device_by_index(0).map_err(|e|e.to_string())?.memory_info().map_err(|e|e.to_string())?.free;
            if free<=bytes+1024*1024*1024 {return Err("E5 restore requires payload plus >1GiB physical free".into());}
            Some(free)
        }else{None};
        self.cohort_b_inventory(request,!restore,"immediately_before_copy").await?;
        let (client,mapping)={let list=self.list.read().await;let h=list.get(&id.pid).ok_or("E5 B client disappeared")?;(h.client(),h.dev_mapping())};
        let mut entries=Vec::new();
        for h in &checkpoint.expected_handles {
            let index=nixie_common::shm::PhysicalMemoryHandleId::new(h.generation,std::num::NonZeroU32::new(h.idx).ok_or("E5 zero handle")?);
            let buffer=BufferId{pid:id.pid,device_id:GlobalDeviceId(0),block_id:index,size:h.bytes as u32};
            if restore && (self.data_manager.shm.get_buffer(&buffer).is_none() || self.data_manager.hostmem.contains(&buffer) || self.data_manager.storage.contains(&buffer)) {
                return Err("E5 whole B restore requires SHM-only exact generations".into());
            }
            entries.push(MigrationSpecEntry{size:h.bytes as u32,handle_idx:index,ready_for_pcie_xfer:true});
        }
        protocol::check_identity(id)?;protocol::check_identity(&config.roles[&Role::A])?;
        let transfer=(id.pid,MigrationSpec{device_map:HashMap::from([(GlobalDeviceId(0),entries)])},client,mapping);
        let (out,incoming)=if restore {(Vec::new(),Some(transfer))}else{(vec![transfer],None)};
        self.cohort_event(request,"copy_begin",serde_json::json!({"restore":restore,"expected_bytes":bytes,"whole_handles":checkpoint.expected_handles,
            "physical_free_bytes":physical_free_bytes,"required_physical_free_strict_bytes":if restore {Some(bytes+1024*1024*1024)}else{None},
            "shm_capacity_bytes":shm_capacity_bytes,"shm_free_bytes":shm_free_bytes,
            "required_shm_capacity_strict_bytes":required_shm_capacity_strict_bytes}));
        let task=DataMigrationTask::new(out,incoming,Vec::new(),Vec::new(),HashMap::new(),Vec::new(),Vec::new(),self.data_manager.clone());
        let cycle=task.run_bounded(&request.operation_id).await?;
        self.cohort_event(request,"copy_end",serde_json::json!({"restore":restore,"expected_bytes":bytes,"migration_cycle_id":cycle,"success":true}));
        self.cohort_b_inventory(request,restore,"after_copy").await?;Ok(cycle)
    }

    pub(super) async fn handle_cohort(&mut self,request:Request)->Result<Response,String> {
        if !protocol::enabled() {return Err("E5 cohort disabled".into());}
        self.cohort_state.operation_started_state=self.cohort_state.phase;
        self.cohort_event(&request,"request",serde_json::json!({"request":request}));
        let result=self.execute_cohort(&request).await;
        if let Err(error)=&result {self.cohort_state.last_request=Some(request.clone());self.cohort_fail(error);}
        result
    }
    pub(super) async fn cohort_inventory(&self,session_id:String)->Result<protocol::InventoryResponse,String> {
        if !protocol::enabled() {return Err("E5 cohort disabled".into());}
        let config=self.cohort_config()?;
        if session_id!=config.session_id {return Err("E5 inventory session mismatch".into());}
        let registered=self.cohort_registered(&config).await?;
        let request=self.cohort_state.last_request.as_ref().ok_or("E5 inventory before Open")?;
        let mut observations=Vec::new();
        for role in [Role::A,Role::B,Role::C] {
            if registered.contains(&config.roles[&role].pid) {
                let ack=self.cohort_rpc(request,role,GateAction::Probe).await?;
                self.cohort_event(request,"inventory",serde_json::json!({"stage":"external_readonly_probe","role":role,"observed":ack,"dynamic_inventory":role!=Role::B}));
                observations.push(ack);
            }
        }
        let mut registered_pids=registered.into_iter().collect::<Vec<_>>();registered_pids.sort();
        Ok(protocol::InventoryResponse{status:"PASS".into(),session_id,state:self.cohort_state.phase,registered_pids,observations,
            completed_monotonic_ns:nixie_common::general::monotonic_timestamp_ns().unwrap_or(0)})
    }
    async fn execute_cohort(&mut self,request:&Request)->Result<Response,String> {
        if request.action==Action::Finish {self.cohort_poll().await;}
        let config=if request.action==Action::Open {protocol::load_config()?}else{self.cohort_config()?};
        config.validate()?;request.validate(&config,self.cohort_state.last_sequence)?;
        let next=self.cohort_state.phase.transition(request.action,config.strategy)?;
        if self.hybrid_max_active!=2 || self.hybrid.as_ref().is_none_or(|g|g.budget_bytes()!=config.managed_budget_bytes)
            || std::env::var("NIXIE_RESEARCH_SCHEDULER").as_deref()!=Ok("fifo") || !nixie_common::general::event_trace_enabled() {
            return Err("E5 requires exact Hybrid=2 cap, FIFO and tracing".into());
        }
        let mut acks=Vec::new();let mut cycle=None;let before=self.cohort_state.phase;
        if request.action==Action::Open {
            if !self.list.read().await.is_empty() {return Err("E5 Open requires zero registered CUDA clients".into());}
            for id in config.roles.values() {protocol::check_identity(id)?;}
            registry::initialize(config.clone())?;self.cohort_state.config=Some(config.clone());
        }else{
            self.cohort_registered(&config).await?;
            if request.action!=Action::Finish {protocol::check_identity(&config.roles[&Role::A])?;}
        }
        match request.action {
            Action::Open=>{},
            Action::SealB=>{
                let expected=HashSet::from([config.roles[&Role::A].pid,config.roles[&Role::B].pid]);
                if self.cohort_registered(&config).await?!=expected || self.hybrid.as_ref().unwrap().members().into_iter().collect::<HashSet<_>>()!=expected {return Err("E5 seal requires exactly active A/B and no C".into());}
                let cp=request.checkpoint.clone().unwrap();let bytes=cp.validate()?;
                if bytes>config.roles[&Role::B].quota_bytes {return Err("E5 B checkpoint exceeds declared role credit".into());}
                self.cohort_state.checkpoint=Some(cp);self.cohort_b_inventory(request,true,"seal_b").await?;
                let a=self.cohort_rpc(request,Role::A,GateAction::Probe).await?;self.cohort_event(request,"inventory",serde_json::json!({"stage":"seal_b","role":"A","observed":a,"dynamic_inventory":true}));
            },
            Action::Arrival=>{
                if request.external_arrival_ns.unwrap()>nixie_common::general::monotonic_timestamp_ns().unwrap_or(0) {return Err("E5 arrival command precedes external arrival".into());}
                self.cohort_b_inventory(request,true,"before_arrival").await?;
                if config.strategy!=Strategy::Wait {
                    // Quarantine exists before any stop or copy; normal activity
                    // can never release this held role, even on a failed copy.
                    self.cohort_state.phase=Phase::BHeld;registry::publish(Phase::BHeld);
                    acks=self.cohort_stop(request,if config.strategy==Strategy::Global {&[Role::A,Role::B]}else{&[Role::B]},config.strategy==Strategy::Global).await?;
                    self.cohort_b_inventory(request,true,"after_stop").await?;
                    cycle=Some(self.cohort_copy(request,false).await?);
                    if config.strategy==Strategy::Global {self.cohort_enable(request,Role::A,"A_resume").await?;}
                }
            },
            Action::AdmitC=>{
                if config.strategy==Strategy::Wait {self.cohort_confirm_exit(request,Role::B).await?;}
                else {let b=self.cohort_b_inventory(request,false,"before_C_admission").await?;if b.was_running || self.hybrid.as_ref().unwrap().contains(b.pid) {return Err("E5 B unexpectedly running while held".into());}}
                protocol::check_identity(&config.roles[&Role::C])?;
                if self.list.read().await.contains_key(&config.roles[&Role::C].pid) {return Err("C registered before explicit admission".into());}
                let a=self.cohort_rpc(request,Role::A,GateAction::Probe).await?;
                if !a.was_running || !self.hybrid.as_ref().unwrap().contains(a.pid) {return Err("E5 A must remain permitted before C admission".into());}
                let free=crate::staticly::get_nvml().device_by_index(0).map_err(|e|e.to_string())?.memory_info().map_err(|e|e.to_string())?.free;
                if free<=config.roles[&Role::C].quota_bytes+1024*1024*1024 {return Err("E5 C admission requires full C ceiling plus >1GiB physical free".into());}
                self.cohort_event(request,"C_admission",serde_json::json!({"identity":config.roles[&Role::C],"A_observed":a,"physical_free_bytes":free,"C_cuda_initialization_authorized_after_response":true}));
            },
            Action::CReleased=>self.cohort_confirm_exit(request,Role::C).await?,
            Action::RestoreB=>{
                if self.list.read().await.contains_key(&config.roles[&Role::C].pid) || !self.cohort_no_residual(config.roles[&Role::C].pid) {return Err("E5 C residency remains before B restore".into());}
                let b=self.cohort_b_inventory(request,false,"before_restore_stop").await?;
                if b.was_running || self.hybrid.as_ref().unwrap().contains(b.pid) {return Err("E5 B escaped quarantine".into());}
                acks=self.cohort_stop(request,if config.strategy==Strategy::Global {&[Role::A,Role::B]}else{&[Role::B]},config.strategy==Strategy::Global).await?;
                cycle=Some(self.cohort_copy(request,true).await?);
                if config.strategy==Strategy::Global {self.cohort_enable(request,Role::A,"A_resume").await?;}
                self.cohort_enable(request,Role::B,"B_resume").await?;
            },
            Action::Finish=>{
                if !self.list.read().await.is_empty() || !self.hybrid.as_ref().unwrap().is_empty()
                    || config.roles.values().any(|id|std::path::Path::new(&format!("/proc/{}",id.pid)).exists() || !self.cohort_no_residual(id.pid)) {return Err("E5 Finish requires actual participant exit and zero registry/residency".into());}
            }
        }
        self.cohort_state.phase=next;self.cohort_state.last_sequence=request.sequence;self.cohort_state.last_request=Some(request.clone());registry::publish(next);
        let response=Response{status:"PASS".into(),session_id:request.session_id.clone(),operation_id:request.operation_id.clone(),sequence:request.sequence,action:request.action,
            strategy:config.strategy,state:next,active_pids:self.hybrid.as_ref().unwrap().members(),b_held:matches!(next,Phase::BHeld|Phase::ACRunning|Phase::CReleased)&&config.strategy!=Strategy::Wait,
            expected_handles:self.cohort_state.checkpoint.as_ref().map(|c|c.expected_handles.clone()).unwrap_or_default(),stop_acks:acks,migration_cycle_id:cycle,
            completed_monotonic_ns:nixie_common::general::monotonic_timestamp_ns().unwrap_or(0)};
        self.cohort_event(request,"complete",serde_json::json!({"state_before":before,"state_after":next,"response":response}));Ok(response)
    }

    pub(super) async fn cohort_activity(&mut self,pid:i32,data:ActivityUpdate) {
        let result=(||->Result<(Config,Role,Request),String>{
            let config=self.cohort_config()?;let role=config.role_for(pid).ok_or("E5 activity from unknown client")?;
            protocol::check_identity(&config.roles[&role])?;
            if !matches!(data.content,ActivityUpdateContent::RequestScheduling) {return Err("E5 ordinary allocation/idle/yield path is forbidden".into());}
            let allowed=match role {
                Role::A=>!matches!(self.cohort_state.phase,Phase::Unopened|Phase::Finished|Phase::Failed),
                Role::B=>matches!(self.cohort_state.phase,Phase::LoadingAB|Phase::ABSealed|Phase::WaitingForBExit|Phase::ABResumed),
                Role::C=>self.cohort_state.phase==Phase::ACRunning,
            };
            if !allowed {return Err("E5 held/unadmitted role requested ordinary enable".into());}
            Ok((config,role,self.cohort_state.last_request.clone().ok_or("E5 activity without operation identity")?))
        })();
        match result {
            Ok((_config,role,request))=>{
                if !self.hybrid.as_ref().unwrap().contains(pid) {
                    if let Err(error)=self.cohort_enable(&request,role,"role_admission").await {self.cohort_fail(&error);}
                }else{self.cohort_event(&request,"stale_permitted_request",serde_json::json!({"pid":pid,"role":role,"message_id":data.message_id}));}
            },
            Err(error)=>self.cohort_fail(&error),
        }
    }
    pub(super) async fn cohort_poll(&mut self) {
        if let Some(error)=registry::failure() {if self.cohort_state.failure.is_none(){self.cohort_fail(&error);}return;}
        let Some(config)=self.cohort_state.config.clone() else{return;};
        if matches!(self.cohort_state.phase,Phase::Failed|Phase::Finished) {return;}
        let registered=self.list.read().await.keys().copied().collect::<Vec<_>>();
        if registered.iter().any(|pid|config.role_for(*pid).is_none()) {self.cohort_fail("unknown registered E5 participant");return;}
        for (role,id) in &config.roles {
            if protocol::actual_starttime(id.pid).is_ok_and(|time|time!=id.starttime_ticks) {self.cohort_fail("E5 PID reused");return;}
            if !nixie_common::general::process_is_alive(id.pid) {
                match self.cohort_state.exit_requires_retirement(*role,id.pid,config.strategy) {
                    Ok(false)=>continue,Ok(true)=>{},Err(error)=>{self.cohort_fail(error);return;}
                }
                if let Err(error)=self.hybrid.as_mut().unwrap().release_member(id.pid) {self.cohort_fail(&error.to_string());return;}
                self.hybrid_pending_allocations.remove(&id.pid);self.sched_queue.remove_client(id.pid);self.cohort_state.observed_exits.insert(id.pid);
                if let Some(request)=&self.cohort_state.last_request {self.cohort_event(request,"exit_observed_pending_receipt",serde_json::json!({"role":role,"identity":id,"not_successful_release_authority":true}));}
            }
        }
        self.hybrid_refresh_representative();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]fn exit_confirmation_and_poll_accept_both_orders_without_reopening_role() {
        for (role,initial,after,strategy) in [(Role::C,Phase::ACRunning,Phase::CReleased,Strategy::Local),
            (Role::B,Phase::WaitingForBExit,Phase::ACRunning,Strategy::Wait)] {
            // Confirm first records the exit before advancing the protocol.
            let mut confirm_first=CohortState::default();confirm_first.phase=initial;
            confirm_first.observed_exits.insert(101);confirm_first.phase=after;
            assert_eq!(confirm_first.exit_requires_retirement(role,101,strategy),Ok(false));
            // Poll first only retires its permit; the later explicit receipt is
            // still needed by execute_cohort to authorize the phase transition.
            let mut poll_first=CohortState::default();poll_first.phase=initial;
            assert_eq!(poll_first.exit_requires_retirement(role,101,strategy),Ok(true));
            poll_first.observed_exits.insert(101);
            assert_eq!(poll_first.phase,initial);poll_first.phase=after;
            assert_eq!(poll_first.exit_requires_retirement(role,101,strategy),Ok(false));
        }
    }
    #[test]fn unexpected_or_held_role_exit_is_rejected() {
        for phase in [Phase::LoadingAB,Phase::ABSealed,Phase::BHeld,Phase::ACRunning] {
            let mut state=CohortState::default();state.phase=phase;
            assert!(state.exit_requires_retirement(Role::B,101,Strategy::Local).is_err());
        }
        let mut state=CohortState::default();state.phase=Phase::LoadingAB;
        assert!(state.exit_requires_retirement(Role::A,101,Strategy::Wait).is_err());
        assert!(state.exit_requires_retirement(Role::C,102,Strategy::Wait).is_err());
    }
}
