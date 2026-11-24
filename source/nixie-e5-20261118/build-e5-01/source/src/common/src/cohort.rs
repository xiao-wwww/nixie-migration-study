//! Default-off, finite E5 role/credit protocol. No CUDA operations live here.
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

pub const SCOPE: &str = "torch-primary-single-submit-cooperative-v1";
pub fn enabled() -> bool { std::env::var("NIXIE_E5_COHORT").as_deref() == Ok("1") }

#[derive(Clone,Copy,Debug,PartialEq,Eq,PartialOrd,Ord,Serialize,Deserialize)]
pub enum Role { A, B, C }
#[derive(Clone,Copy,Debug,PartialEq,Eq,Serialize,Deserialize)]
#[serde(rename_all="lowercase")]
pub enum Strategy { Wait, Global, Local }
#[derive(Clone,Debug,PartialEq,Eq,Serialize,Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Identity { pub pid:i32, pub starttime_ticks:u64, pub quota_bytes:u64 }
#[derive(Clone,Debug,PartialEq,Eq,Serialize,Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    pub schema:u32, pub session_id:String, pub strategy:Strategy, pub device:i32,
    pub sealed_scope:String, pub managed_budget_bytes:u64, pub profile_sha256:String,
    pub roles:BTreeMap<Role,Identity>,
}
impl Config {
    pub fn validate(&self)->Result<(),String> {
        if self.schema!=1 || !crate::rpc::bounded_token_valid(&self.session_id) || self.device!=0
            || self.sealed_scope!=SCOPE || self.managed_budget_bytes==0
            || self.profile_sha256.len()!=64 || !self.profile_sha256.bytes().all(|c|c.is_ascii_hexdigit())
            || self.roles.keys().copied().collect::<Vec<_>>()!=vec![Role::A,Role::B,Role::C] {
            return Err("invalid E5 cohort configuration".into());
        }
        let mut pids=std::collections::BTreeSet::new();
        for id in self.roles.values() {
            if id.pid<=0 || id.starttime_ticks==0 || id.quota_bytes==0 || !pids.insert(id.pid) {
                return Err("invalid/duplicate E5 role identity or quota".into());
            }
        }
        for other in [Role::B,Role::C] {
            if self.roles[&Role::A].quota_bytes.checked_add(self.roles[&other].quota_bytes)
                .is_none_or(|n|n>self.managed_budget_bytes) {return Err("E5 pair quotas exceed managed cap".into());}
        }
        Ok(())
    }
    pub fn role_for(&self,pid:i32)->Option<Role> {self.roles.iter().find(|(_,id)|id.pid==pid).map(|(role,_)|*role)}
}
pub fn load_config()->Result<Config,String> {
    if !enabled() || std::env::var("NIXIE_BOUNDED_EVICTION").as_deref()==Ok("1") {
        return Err("E5 disabled or mutually exclusive bounded mode enabled".into());
    }
    let path=std::env::var("NIXIE_E5_MANIFEST").map_err(|_|"missing E5 manifest")?;
    if !std::path::Path::new(&path).is_absolute() {return Err("E5 manifest must be absolute".into());}
    let config:Config=serde_json::from_slice(&std::fs::read(path).map_err(|e|e.to_string())?).map_err(|e|e.to_string())?;
    config.validate()?;Ok(config)
}
pub fn actual_starttime(pid:i32)->Result<u64,String> {
    let text=std::fs::read_to_string(format!("/proc/{pid}/stat")).map_err(|e|e.to_string())?;
    text.rsplit_once(')').ok_or("invalid proc stat")?.1.split_whitespace().nth(19)
        .ok_or("missing process generation")?.parse::<u64>().map_err(|e|e.to_string())
}
pub fn check_identity(id:&Identity)->Result<(),String> {
    if actual_starttime(id.pid)?!=id.starttime_ticks || !crate::general::process_is_alive(id.pid) {
        return Err("E5 PID generation mismatch or dead participant".into());
    } Ok(())
}

#[derive(Clone,Debug,PartialEq,Eq,PartialOrd,Ord,Serialize,Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Handle {pub idx:u32,pub generation:u32,pub bytes:u64}
#[derive(Clone,Debug,PartialEq,Eq,Serialize,Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Checkpoint {pub step:u64,pub state_manifest_sha256:String,pub expected_handles:Vec<Handle>}
impl Checkpoint {
    pub fn validate(&self)->Result<u64,String> {
        if self.step!=1 || self.state_manifest_sha256.len()!=64 || !self.state_manifest_sha256.bytes().all(|c|c.is_ascii_hexdigit())
            || self.expected_handles.is_empty() || self.expected_handles.len()>4096 {return Err("invalid E5 B checkpoint".into());}
        let mut ids=std::collections::BTreeSet::new();let mut bytes=0u64;
        for h in &self.expected_handles {
            if h.idx==0 || h.generation==0 || h.bytes==0 || h.bytes>crate::MAX_ALLOCATION_SIZE as u64 || !ids.insert((h.idx,h.generation)) {
                return Err("invalid/duplicate E5 B generation-qualified handle".into());
            }
            bytes=bytes.checked_add(h.bytes).ok_or("E5 B byte overflow")?;
        } Ok(bytes)
    }
}
#[derive(Clone,Debug,Serialize,Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ExitReceipt {pub role:Role,pub pid:i32,pub starttime_ticks:u64,pub wrapper_exit_code:i32,pub worker_result_sha256:String}
impl ExitReceipt {
    pub fn validate(&self,role:Role,id:&Identity)->Result<(),String> {
        if self.role!=role || self.pid!=id.pid || self.starttime_ticks!=id.starttime_ticks || self.wrapper_exit_code!=0
            || self.worker_result_sha256.len()!=64 || !self.worker_result_sha256.bytes().all(|c|c.is_ascii_hexdigit()) {
            return Err("E5 role exit receipt mismatch".into());
        } Ok(())
    }
}
#[derive(Clone,Copy,Debug,PartialEq,Eq,Serialize,Deserialize)]
#[serde(rename_all="snake_case")]
pub enum Action {Open,SealB,Arrival,AdmitC,CReleased,RestoreB,Finish}
#[derive(Clone,Debug,Serialize,Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Request {
    pub session_id:String,pub operation_id:String,pub sequence:u64,pub action:Action,
    pub checkpoint:Option<Checkpoint>,pub external_arrival_ns:Option<u64>,pub exit_receipt:Option<ExitReceipt>,
}
impl Request {
    pub fn validate(&self,config:&Config,last:u64)->Result<(),String> {
        if self.session_id!=config.session_id || self.sequence!=last.checked_add(1).ok_or("E5 sequence overflow")?
            || self.operation_id!=format!("{}-{}",self.session_id,self.sequence) || !crate::rpc::bounded_token_valid(&self.operation_id)
            || (self.action==Action::SealB)!=self.checkpoint.is_some()
            || (self.action==Action::Arrival)!=self.external_arrival_ns.is_some()
            || self.exit_receipt.is_some() && !matches!(self.action,Action::AdmitC|Action::CReleased) {
            return Err("E5 request identity/sequence/shape mismatch".into());
        } Ok(())
    }
}
#[derive(Clone,Copy,Debug,PartialEq,Eq,Serialize,Deserialize)]
#[serde(rename_all="snake_case")]
pub enum Phase {Unopened,#[serde(rename="loading_ab")]LoadingAB,#[serde(rename="ab_sealed")]ABSealed,
    WaitingForBExit,#[serde(rename="b_held")]BHeld,#[serde(rename="ac_running")]ACRunning,CReleased,
    #[serde(rename="ab_resumed")]ABResumed,Finished,Failed}
impl Phase {
    pub fn transition(self,action:Action,strategy:Strategy)->Result<Self,String> {
        use {Action::*,Phase::*};
        match (self,action,strategy) {
            (Unopened,Open,_)=>Ok(LoadingAB),(LoadingAB,SealB,_)=>Ok(ABSealed),
            (ABSealed,Arrival,Strategy::Wait)=>Ok(WaitingForBExit),(ABSealed,Arrival,_)=>Ok(BHeld),
            (WaitingForBExit,AdmitC,Strategy::Wait)|(BHeld,AdmitC,Strategy::Global|Strategy::Local)=>Ok(ACRunning),
            (ACRunning,Action::CReleased,_)=>Ok(Phase::CReleased),
            (Phase::CReleased,RestoreB,Strategy::Global|Strategy::Local)=>Ok(ABResumed),
            (Phase::CReleased,Finish,Strategy::Wait)|(ABResumed,Finish,Strategy::Global|Strategy::Local)=>Ok(Finished),
            _=>Err(format!("invalid E5 transition {self:?}/{action:?}/{strategy:?}")),
        }
    }
}

#[derive(Clone,Debug,Default,Serialize,Deserialize,PartialEq,Eq)]
pub struct CreditSnapshot {pub cap_bytes:u64,pub pending_bytes:u64,pub logical_committed_bytes:u64,pub allocations:Vec<CreditAllocation>}
#[derive(Clone,Debug,Serialize,Deserialize,PartialEq,Eq)]
pub struct CreditAllocation {pub pointer:u64,pub bytes:u64,pub handles:Vec<Handle>}
/// Ledger only: actual VMM operations/table commits are performed by the caller.
#[derive(Debug,Default)]
pub struct CreditLedger {cap:u64,pending:u64,committed:u64,allocations:BTreeMap<u64,CreditAllocation>}
impl CreditLedger {
    pub fn new(cap:u64)->Self {Self{cap,..Default::default()}}
    pub fn reserve(&mut self,bytes:u64)->Result<(),String> {
        let total=self.committed.checked_add(self.pending).and_then(|n|n.checked_add(bytes)).ok_or("E5 credit arithmetic overflow")?;
        if bytes==0 || total>self.cap {return Err("E5 role credit exhausted".into());}
        self.pending=self.pending.checked_add(bytes).ok_or("E5 pending overflow")?;Ok(())
    }
    pub fn rollback(&mut self,bytes:u64)->Result<(),String> {
        self.pending=self.pending.checked_sub(bytes).ok_or("E5 rollback exceeds pending reservation")?;Ok(())
    }
    pub fn commit(&mut self,allocation:CreditAllocation)->Result<(),String> {
        let bytes=allocation.bytes;
        let mut seen=std::collections::BTreeSet::new();
        let total=allocation.handles.iter().try_fold(0u64,|n,h| {
            if h.idx==0 || h.generation==0 || h.bytes==0 || !seen.insert((h.idx,h.generation)) {return None;}
            n.checked_add(h.bytes)
        });
        if allocation.pointer==0 || self.allocations.contains_key(&allocation.pointer) || bytes==0 || total!=Some(bytes) || self.pending<bytes {
            return Err("E5 credit commit lacks exact unique allocation/handles/reservation".into());
        }
        let committed=self.committed.checked_add(bytes).ok_or("E5 committed overflow")?;
        self.pending-=bytes;self.committed=committed;self.allocations.insert(allocation.pointer,allocation);Ok(())
    }
    pub fn release(&mut self,pointer:u64,handles:&[Handle])->Result<u64,String> {
        let allocation=self.allocations.get(&pointer).ok_or("E5 free is unknown or duplicated")?;
        let mut expected=allocation.handles.clone();expected.sort();let mut observed=handles.to_vec();observed.sort();
        if expected!=observed {return Err("E5 free handle generation mismatch".into());}
        let bytes=allocation.bytes;let remaining=self.committed.checked_sub(bytes).ok_or("E5 release underflow")?;
        self.allocations.remove(&pointer);self.committed=remaining;Ok(bytes)
    }
    pub fn snapshot(&self)->CreditSnapshot {CreditSnapshot{cap_bytes:self.cap,pending_bytes:self.pending,logical_committed_bytes:self.committed,allocations:self.allocations.values().cloned().collect()}}
}

#[derive(Clone,Copy,Debug,PartialEq,Eq,Serialize,Deserialize)]
pub enum GateAction {Probe,Disable,Enable}
#[derive(Clone,Debug,Serialize,Deserialize)]
pub struct GateRequest {pub session_id:String,pub operation_id:String,pub epoch:u64,pub action:GateAction}
#[derive(Clone,Debug,Serialize,Deserialize)]
pub struct GateAck {
    pub protocol_version:u32,pub session_id:String,pub operation_id:String,pub epoch:u64,pub action:GateAction,
    pub role:Role,pub pid:i32,pub starttime_ticks:u64,pub device:i32,pub was_running:bool,
    pub quiesce_sequence:Option<u64>,pub active_leases:usize,pub sync_success:bool,pub primary_context_verified:bool,
    pub single_host_thread:bool,pub sealed_scope:String,pub credit:CreditSnapshot,
    pub on_gpu_handles:Vec<Handle>,pub off_gpu_handles:Vec<Handle>,pub managed_inventory_complete:bool,
}
#[derive(Clone,Debug,Serialize,Deserialize)]
pub struct Response {
    pub status:String,pub session_id:String,pub operation_id:String,pub sequence:u64,pub action:Action,
    pub strategy:Strategy,pub state:Phase,pub active_pids:Vec<i32>,pub b_held:bool,
    pub expected_handles:Vec<Handle>,pub stop_acks:Vec<GateAck>,pub migration_cycle_id:Option<u64>,pub completed_monotonic_ns:u64,
}
#[derive(Clone,Debug,Serialize,Deserialize)]
pub struct InventoryResponse {
    pub status:String,pub session_id:String,pub state:Phase,pub registered_pids:Vec<i32>,
    pub observations:Vec<GateAck>,pub completed_monotonic_ns:u64,
}

#[cfg(test)]
mod tests {
    use super::*;
    fn allocation()->CreditAllocation {CreditAllocation{pointer:4096,bytes:16,handles:vec![Handle{idx:1,generation:2,bytes:16}]}}
    #[test] fn credit_rollback_and_failed_commit_are_transactional() {
            let mut l=CreditLedger::new(32);l.reserve(16).unwrap();let mut a=allocation();a.handles[0].bytes=15;
            assert!(l.commit(a).is_err());assert_eq!(l.snapshot().pending_bytes,16);l.rollback(16).unwrap();assert_eq!(l.snapshot().logical_committed_bytes,0);
    }
    #[test] fn credit_overflow_duplicate_free_and_wrong_generation_reject() {
        let mut l=CreditLedger::new(16);l.reserve(16).unwrap();assert!(l.reserve(1).is_err());l.commit(allocation()).unwrap();
        let mut wrong=allocation().handles;wrong[0].generation+=1;assert!(l.release(4096,&wrong).is_err());
        assert_eq!(l.snapshot().logical_committed_bytes,16);assert_eq!(l.release(4096,&allocation().handles).unwrap(),16);
        assert!(l.release(4096,&allocation().handles).is_err());assert!(l.rollback(1).is_err());
    }
    #[test] fn legal_wait_and_transfer_paths() {
        for strategy in [Strategy::Wait,Strategy::Global,Strategy::Local] {
            let mut phase=Phase::Unopened;
            for action in [Action::Open,Action::SealB,Action::Arrival,Action::AdmitC,Action::CReleased] {phase=phase.transition(action,strategy).unwrap();}
            if strategy!=Strategy::Wait {phase=phase.transition(Action::RestoreB,strategy).unwrap();}
            assert_eq!(phase.transition(Action::Finish,strategy).unwrap(),Phase::Finished);
        }
    }
    #[test] fn cannot_admit_early_restore_early_or_resume_failed_session() {
        assert!(Phase::ABSealed.transition(Action::AdmitC,Strategy::Local).is_err());
        assert!(Phase::ACRunning.transition(Action::RestoreB,Strategy::Local).is_err());
        assert!(Phase::Failed.transition(Action::Open,Strategy::Local).is_err());
        assert!(Phase::WaitingForBExit.transition(Action::RestoreB,Strategy::Wait).is_err());
    }
    #[test] fn serialized_phase_and_gate_contract_is_explicit() {
        for (phase,text) in [(Phase::LoadingAB,"loading_ab"),(Phase::ABSealed,"ab_sealed"),
            (Phase::BHeld,"b_held"),(Phase::ACRunning,"ac_running"),(Phase::ABResumed,"ab_resumed"),
            (Phase::CReleased,"c_released"),(Phase::WaitingForBExit,"waiting_for_b_exit")] {
            assert_eq!(serde_json::to_value(phase).unwrap(),serde_json::Value::String(text.into()));
        }
        assert_eq!(serde_json::to_value(GateAction::Disable).unwrap(),"Disable");
    }
}
