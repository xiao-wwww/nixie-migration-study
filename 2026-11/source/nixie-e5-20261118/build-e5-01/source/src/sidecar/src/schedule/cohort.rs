//! E5-only immutable role credit and primary-context quiescence.
use super::*;
use nixie_common::cohort::{self,Config,Role,GateAction,GateRequest,GateAck,
    Handle,CreditAllocation,CreditLedger,CreditSnapshot};
use std::sync::{Mutex,OnceLock};

struct Local {config:Config,role:Role,ledger:Mutex<CreditLedger>}
static TRANSACTION_ID:std::sync::atomic::AtomicU64=std::sync::atomic::AtomicU64::new(1);
static LOCAL:OnceLock<Result<Local,String>>=OnceLock::new();
fn local()->Result<&'static Local,String> {
    LOCAL.get_or_init(|| {
        let config=cohort::load_config()?;
        let role=match std::env::var("NIXIE_E5_ROLE").as_deref() {Ok("A")=>Role::A,Ok("B")=>Role::B,Ok("C")=>Role::C,_=>return Err("missing E5 role".into())};
        let id=&config.roles[&role];
        if id.pid!=std::process::id() as i32 {return Err("E5 manifest role PID differs from worker".into());}
        cohort::check_identity(id)?;
        if !hybrid_enabled() || nixie_common::experimental_residency_budget()!=Some(config.managed_budget_bytes)
            || !nixie_common::general::event_trace_enabled() || crate::env_config::sidecar_config().auto_idle || crate::env_config::sidecar_config().auto_dup {
            return Err("E5 requires exact cap, Hybrid, tracing, auto_idle=false and auto_dup=false".into());
        }
        let cap=id.quota_bytes;
        Ok(Local{config,role,ledger:Mutex::new(CreditLedger::new(cap))})
    }).as_ref().map_err(Clone::clone)
}

fn event(phase:&str,extra:serde_json::Value) {
    if let Ok(local)=local() {
        let id=&local.config.roles[&local.role];
        crate::utils::trace_record(serde_json::json!({"event_type":"e5_credit","schema":1,
            "session_id":local.config.session_id,"role":local.role,"pid":id.pid,"starttime_ticks":id.starttime_ticks,
            "phase":phase,"monotonic_ns":nixie_common::general::monotonic_timestamp_ns(),"extra":extra}).to_string());
    }
}
pub(crate) fn poison(reason:&str) {
    let mut gate=SCHED_CTL.allow_running.lock().unwrap();gate.program_state=ProgramState::Paused;
    gate.quiesce_failure=Some(reason.into());drop(gate);
    event("failure",serde_json::json!({"error":reason,"permanent":true}));
}

pub(crate) struct Reservation {bytes:u64,active:bool,transaction_id:u64}
impl Reservation {
    // Preserve an uncertain physical allocation as pending credit after failed
    // driver cleanup. The permanently failed process must not reuse its quota.
    pub(crate) fn abandon(mut self) {self.active=false;}
    pub(crate) fn commit(&mut self,pointer:u64,handles:Vec<Handle>)->Result<(),String> {
        let local=local()?;
        let mut ledger=local.ledger.lock().unwrap();
        ledger.commit(CreditAllocation{pointer,bytes:self.bytes,handles:handles.clone()})?;
        self.active=false;let snapshot=ledger.snapshot();drop(ledger);
        event("commit",serde_json::json!({"transaction_id":self.transaction_id,"pointer":pointer,"bytes":self.bytes,"handles":handles,"credit":snapshot}));Ok(())
    }
}
impl Drop for Reservation {
    fn drop(&mut self) {
        if self.active {
            if let Ok(local)=local() {
                let mut ledger=local.ledger.lock().unwrap();let result=ledger.rollback(self.bytes);let snapshot=ledger.snapshot();drop(ledger);
                event("rollback",serde_json::json!({"transaction_id":self.transaction_id,"bytes":self.bytes,"success":result.is_ok(),"credit":snapshot}));
                if let Err(error)=result {poison(&error);}
            }
        }
    }
}
pub(crate) fn reserve(bytes:u64)->Result<Reservation,String> {
    let transaction_id=TRANSACTION_ID.fetch_add(1,std::sync::atomic::Ordering::Relaxed);
    let local=local()?;let mut ledger=local.ledger.lock().unwrap();
    let result=ledger.reserve(bytes);let snapshot=ledger.snapshot();drop(ledger);
    event("reserve",serde_json::json!({"transaction_id":transaction_id,"bytes":bytes,"success":result.is_ok(),"credit":snapshot}));
    result?;Ok(Reservation{bytes,active:true,transaction_id})
}
pub(crate) fn release(pointer:u64,handles:&[Handle])->Result<(),String> {
    let local=local()?;let mut ledger=local.ledger.lock().unwrap();
    let result=ledger.release(pointer,handles);let snapshot=ledger.snapshot();drop(ledger);
    event("free",serde_json::json!({"pointer":pointer,"handles":handles,"success":result.is_ok(),"bytes":result.as_ref().ok(),"credit":snapshot}));
    result.map(|_|())
}
pub(crate) fn check_allocator()->Result<(),String> {local().map(|_|())}
pub(crate) fn check_primary_context(required:bool)->Result<(),String> {
    use cudarc::driver::sys::cudaError_enum::{CUDA_SUCCESS,CUDA_ERROR_NOT_INITIALIZED};
    unsafe {
        let mut current=std::ptr::null_mut();let observed=cu_api::cuCtxGetCurrent(&mut current);
        if !required && (observed==CUDA_ERROR_NOT_INITIALIZED || (observed==CUDA_SUCCESS && current.is_null())) {return Ok(());}
        if observed!=CUDA_SUCCESS || current.is_null() {return Err("E5 current CUDA context is unavailable".into());}
        let mut primary=std::ptr::null_mut();let retained=cu_api::cuDevicePrimaryCtxRetain(&mut primary,0);
        if retained!=CUDA_SUCCESS {return Err(format!("E5 primary identity retain failed: {retained:?}"));}
        let matches=current==primary;let released=cudarc::driver::sys::cuDevicePrimaryCtxRelease_v2(0);
        if !matches || released!=CUDA_SUCCESS {return Err("E5 submission uses nonprimary context or release failed".into());}
        static FIRST:std::sync::atomic::AtomicBool=std::sync::atomic::AtomicBool::new(true);
        if FIRST.swap(false,std::sync::atomic::Ordering::Relaxed) {
            event("primary_context_verified",serde_json::json!({"current":current as usize,"primary":primary as usize,"device":0,"checked_on_each_covered_submission":true}));
        }
    } Ok(())
}

fn inventory()->Result<(CreditSnapshot,Vec<Handle>,Vec<Handle>),String> {
    let local=local()?;
    let Some(data)=crate::GENERIC_DATA.get() else {
        let credit=local.ledger.lock().unwrap().snapshot();
        if credit.logical_committed_bytes!=0 {return Err("E5 credit without allocation table".into());}
        return Ok((credit,Vec::new(),Vec::new()));
    };
    // Allocation and free commit their ledger under the same table lock, in this
    // lock order. A live dynamic observer therefore needs no frozen handle map.
    let table=data.lock(0);let credit=local.ledger.lock().unwrap().snapshot();
    let mut on=Vec::new();let mut off=Vec::new();let mut entries=Vec::new();
    for entry in table.entry.iter() {
        let mut handles=Vec::new();let mut cursor=Some(entry.handle_idx.idx);
        while let Some(idx)=cursor {
            let h=table.handle_list.get_handle_by_raw_idx(idx).ok_or("E5 table has broken handle chain")?;
            let handle=Handle{idx:idx.get(),generation:h.alloc_generation,bytes:h.size as u64};
            if h.on_gpu {on.push(handle.clone());}else{off.push(handle.clone());}
            handles.push(handle);cursor=h.next_handle_idx;
        }
        handles.sort();entries.push(CreditAllocation{pointer:entry.addr,bytes:entry.len as u64,handles});
    }
    entries.sort_by_key(|a|a.pointer);
    let mut expected=credit.allocations.clone();for a in &mut expected {a.handles.sort();}expected.sort_by_key(|a|a.pointer);
    if entries!=expected || credit.logical_committed_bytes!=entries.iter().map(|a|a.bytes).sum::<u64>() {
        return Err("E5 real handle table differs from committed allocation credit".into());
    }
    on.sort();off.sort();Ok((credit,on,off))
}

fn sync_primary(sequence:u64)->Result<(),String> {
    use cudarc::driver::sys::cudaError_enum::CUDA_SUCCESS;
    if std::env::var("NIXIE_HYBRID_TEST_FAIL_SYNC").as_deref()==Ok("1") {return Err("INJECTED_TEST E5 sync failure".into());}
    unsafe {
        let mut count=0;if cu_api::cuDeviceGetCount(&mut count)!=CUDA_SUCCESS || count!=1 {return Err("E5 requires exactly one CUDA device".into());}
        let mut context=std::ptr::null_mut();
        let retained=cu_api::cuDevicePrimaryCtxRetain(&mut context,0);
        if retained!=CUDA_SUCCESS || context.is_null() {return Err(format!("E5 primary retain failed: {retained:?}"));}
        let selected=cu_api::cuCtxSetCurrent(context);
        let synchronized=if selected==CUDA_SUCCESS {cu_api::cuCtxSynchronize()}else{selected};
        quiesce_cuda_stage(sequence,"e5_primary_context_synchronize",synchronized,context);
        let released=cudarc::driver::sys::cuDevicePrimaryCtxRelease_v2(0);
        if synchronized!=CUDA_SUCCESS || released!=CUDA_SUCCESS {return Err(format!("E5 primary sync/release failed: {synchronized:?}/{released:?}"));}
    } Ok(())
}

impl Scheduler {
    pub(crate) fn set_cohort_running(&'static self,param:CallParameter<GateRequest,Result<GateAck,String>>) {
        let (args,ret)=param.into_parts();
        let result:Result<GateAck,String>=(|| {
            let local=local()?;let identity=&local.config.roles[&local.role];cohort::check_identity(identity)?;
            if args.session_id!=local.config.session_id || !nixie_common::rpc::bounded_token_valid(&args.operation_id)
                || HYBRID_HOST_OWNER.owner.lock().unwrap().is_none() {return Err("E5 sidecar session/owner mismatch".into());}
            let was_running=self.allow_running.lock().unwrap().program_state==ProgramState::Running;
            let mut sequence=None;let mut synchronized=false;
            match args.action {
                GateAction::Probe=>{},
                GateAction::Enable=>self.enable_hybrid()?,
                GateAction::Disable=>{
                    let value=self.begin_quiescence_timeout(Duration::from_secs(5))?;sequence=Some(value);
                    let result=sync_primary(value);let mut gate=self.allow_running.lock().unwrap();gate.program_state=ProgramState::Paused;
                    if let Err(error)=&result {gate.quiesce_failure=Some(error.clone());}
                    quiesce_event("quiesce_end",value,gate.in_flight_submissions,result.is_ok());drop(gate);result?;synchronized=true;
                }
            }
            let (credit,on_gpu_handles,off_gpu_handles)=inventory()?;
            let ack=GateAck{protocol_version:1,session_id:args.session_id.clone(),operation_id:args.operation_id.clone(),epoch:args.epoch,action:args.action,
                role:local.role,pid:identity.pid,starttime_ticks:identity.starttime_ticks,device:0,was_running,quiesce_sequence:sequence,
                active_leases:self.allow_running.lock().unwrap().in_flight_submissions,sync_success:synchronized,
                primary_context_verified:synchronized,single_host_thread:true,sealed_scope:cohort::SCOPE.into(),credit,
                on_gpu_handles,off_gpu_handles,managed_inventory_complete:true};
            crate::utils::trace_record(serde_json::json!({"event_type":"e5_sidecar","schema":1,"phase":"ack","session_id":args.session_id,
                "operation_id":args.operation_id,"monotonic_ns":nixie_common::general::monotonic_timestamp_ns(),"ack":ack}).to_string());Ok(ack)
        })();
        if let Err(error)=&result {poison(error);}
        let _=ret.ret(result);
    }
}
