"""Add an opt-in, fixed-quantum scheduling experiment with matched ablations."""
from pathlib import Path
repo=Path('/home/biubiu/Nixie')
path=repo/'src/daemon/src/runtime/schedule/research.rs'
assert not path.exists()
path.write_text(r'''//! Local research prototype. Disabled unless NIXIE_RESEARCH_SCHEDULER is set.
//! Model target is incoming off-GPU H2D service, not full switching latency.
//! Coefficients frozen from 13 earlier diagnostic runs before policy evaluation.
use std::time::Duration;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum ResearchPolicy { Fifo, Bytes, Allocation, AllocationNoAging }

#[derive(Clone, Copy, Debug)]
pub(super) struct Candidate {
    pub pid: i32,
    pub priority: u32,
    pub wait_ms: f64,
    pub bytes: u64,
    pub buffers: usize,
}

impl ResearchPolicy {
    pub const QUANTUM: Duration = Duration::from_millis(250);
    pub const MAX_WAIT_MS: f64 = 1500.0;
    const AGING_MS_PER_SECOND: f64 = 20.0;

    pub fn from_environment() -> Option<Self> {
        match std::env::var("NIXIE_RESEARCH_SCHEDULER").as_deref() {
            Ok("fifo") => Some(Self::Fifo),
            Ok("bytes") => Some(Self::Bytes),
            Ok("allocation") => Some(Self::Allocation),
            Ok("allocation-no-aging") => Some(Self::AllocationNoAging),
            Ok(other) => { tracing::warn!("Unknown research scheduler {other}; retaining default policy"); None },
            Err(_) => None,
        }
    }
    pub fn name(self) -> &'static str {
        match self { Self::Fifo => "fifo", Self::Bytes => "bytes",
            Self::Allocation => "allocation", Self::AllocationNoAging => "allocation-no-aging" }
    }
    pub fn aging(self) -> bool { self != Self::AllocationNoAging }
    pub fn overdue(self, age: Duration) -> bool {
        self.aging() && age.as_secs_f64()*1000.0 >= Self::MAX_WAIT_MS
    }
    pub fn predicted_h2d_ms(self, candidate: &Candidate) -> f64 {
        let mib = candidate.bytes as f64 / 1_048_576.0;
        match self {
            Self::Fifo => 0.0,
            Self::Bytes => 0.26944584185136894 * mib,
            Self::Allocation | Self::AllocationNoAging =>
                0.10854823409131359*mib + 0.6789638267603565*candidate.buffers as f64,
        }
    }
    pub fn choose(self, candidates: &[Candidate]) -> Option<usize> {
        if self.aging() {
            if let Some((index, _)) = candidates.iter().enumerate()
                .filter(|(_, c)| c.wait_ms >= Self::MAX_WAIT_MS)
                .max_by(|(_, a), (_, b)| a.wait_ms.total_cmp(&b.wait_ms)) {
                return Some(index);
            }
        }
        let priority = candidates.iter().map(|c|c.priority).max()?;
        candidates.iter().enumerate().filter(|(_, c)|c.priority == priority)
            .min_by(|(_, a), (_, b)| {
                let score = |c: &Candidate| match self {
                    Self::Fifo => -c.wait_ms,
                    _ => self.predicted_h2d_ms(c) - if self.aging() {
                        Self::AGING_MS_PER_SECOND*c.wait_ms/1000.0
                    } else { 0.0 },
                };
                score(a).total_cmp(&score(b)).then_with(||b.wait_ms.total_cmp(&a.wait_ms))
            }).map(|(index, _)|index)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn c(pid:i32,priority:u32,wait_ms:f64,bytes:u64,buffers:usize)->Candidate {
        Candidate {pid,priority,wait_ms,bytes,buffers}
    }
    #[test]
    fn allocation_model_uses_physical_buffer_count() {
        let candidates=[c(1,1,0.0,64<<20,32),c(2,1,0.0,64<<20,4)];
        assert_eq!(ResearchPolicy::Allocation.choose(&candidates),Some(1));
        assert_eq!(ResearchPolicy::Bytes.choose(&candidates),Some(0));
    }
    #[test]
    fn bounded_aging_overrides_cost_and_priority() {
        let candidates=[c(1,1,1600.0,128<<20,64),c(2,4,0.0,0,0)];
        assert_eq!(ResearchPolicy::Allocation.choose(&candidates),Some(0));
        assert_eq!(ResearchPolicy::Bytes.choose(&candidates),Some(0));
        assert_eq!(ResearchPolicy::Fifo.choose(&candidates),Some(0));
        assert_eq!(ResearchPolicy::AllocationNoAging.choose(&candidates),Some(1));
    }
    #[test]
    fn priority_is_preserved_before_aging_bound() {
        assert_eq!(ResearchPolicy::Allocation.choose(&[c(1,1,100.0,0,0),c(2,4,0.0,128<<20,64)]),Some(1));
    }
    #[test]
    fn fifo_control_uses_identical_quantum_and_oldest_request() {
        assert_eq!(ResearchPolicy::QUANTUM,Duration::from_millis(250));
        assert_eq!(ResearchPolicy::Fifo.choose(&[c(1,1,50.0,0,0),c(2,1,100.0,128<<20,64)]),Some(1));
    }
}
''')

def change(name,old,new):
    path=repo/name;text=path.read_text()
    assert text.count(old)==1,(name,text.count(old))
    path.write_text(text.replace(old,new))

mod=repo/'src/daemon/src/runtime/schedule/mod.rs'
mod.write_text(mod.read_text()+'\nmod research;\n')
change('src/daemon/src/runtime/schedule/policy.rs','pub struct ScheduleQueue {',
       'pub struct ScheduleQueue {\n    research_policy: Option<super::research::ResearchPolicy>,')
change('src/daemon/src/runtime/schedule/policy.rs','''        Self {
            data_manager_handle,''','''        Self {
            research_policy: super::research::ResearchPolicy::from_environment(),
            data_manager_handle,''')
change('src/daemon/src/runtime/schedule/policy.rs','''        self.compute_prioritization();
        if self.idle_req_queue''','''        self.compute_prioritization();
        self.apply_research_order();
        if self.idle_req_queue''')
change('src/daemon/src/runtime/schedule/policy.rs','''            return self.sched_req.pop_front().map(|front| {''','''            self.trace_research_selection();
            return self.sched_req.pop_front().map(|front| {''')
change('src/daemon/src/runtime/schedule/policy.rs','''            if let Some(active_stat) = self.clients.get(&pid)''','''            if self.research_policy.is_some_and(|policy| policy.overdue(queue_front.time.elapsed()))
                && !queue_front.is_yield {
                return PreemptionDecision::AllowPreempt { follow_same_priority_cooldown: false };
            }
            if let Some(active_stat) = self.clients.get(&pid)''')

p=repo/'src/daemon/src/runtime/schedule/policy.rs';t=p.read_text()
marker='// scheduling logic\nimpl ScheduleQueue {'
assert t.count(marker)==1
t=t.replace(marker,r'''impl ScheduleQueue {
    pub fn research_cooldown(&self, default: Duration) -> Duration {
        self.research_policy.map_or(default, |_| super::research::ResearchPolicy::QUANTUM)
    }

    fn research_candidates(&self) -> Vec<super::research::Candidate> {
        let mut residual = HashMap::<i32,(u64,usize)>::new();
        // Backends are mutually exclusive for a valid buffer. No CUDA or actor RPC here.
        for buffer in self.data_manager_handle.shm.dump_buffers().into_keys()
            .chain(self.data_manager_handle.hostmem.dump_buffers().into_keys())
            .chain(self.data_manager_handle.storage.dump_buffers().into_keys()) {
            let entry=residual.entry(buffer.pid).or_default();
            entry.0+=buffer.size as u64;entry.1+=1;
        }
        self.sched_req.iter().map(|request| {
            let (bytes,buffers)=residual.get(&request.pid).copied().unwrap_or_default();
            super::research::Candidate {
                pid:request.pid,
                priority:self.clients.get(&request.pid).map_or(0,|c|c.priority().level().as_u8() as u32),
                wait_ms:request.time.elapsed().as_secs_f64()*1000.0,bytes,buffers,
            }
        }).collect()
    }

    fn apply_research_order(&mut self) {
        let Some(policy)=self.research_policy else {return};
        // Keep all allocation/yield requests in the established lock-safe order.
        if self.sched_req.iter().any(|request|request.is_yield) {return;}
        let candidates=self.research_candidates();
        if let Some(index)=policy.choose(&candidates) {
            let request=self.sched_req.remove(index).expect("valid research candidate index");
            self.sched_req.push_front(request);
        }
    }

    fn trace_research_selection(&self) {
        let Some(policy)=self.research_policy else {return};
        if !nixie_common::general::event_trace_enabled() {return;}
        let candidates=self.research_candidates().into_iter().map(|c|serde_json::json!({
            "pid":c.pid,"priority":c.priority,"wait_ms":c.wait_ms,"off_gpu_bytes":c.bytes,
            "off_gpu_physical_buffers":c.buffers,"predicted_h2d_ms":policy.predicted_h2d_ms(&c),
            "prediction_status":"PREDICTED","overdue":c.wait_ms>=super::research::ResearchPolicy::MAX_WAIT_MS,
        })).collect::<Vec<_>>();
        tracing::debug!("NIXIE_EVENT {}",serde_json::json!({
            "event_type":"research_policy_selection","source":"scheduler","pid":self.sched_req.front().map(|r|r.pid),
            "policy":policy.name(),"quantum_ms":250,"aging_enabled":policy.aging(),"max_wait_ms":1500,
            "candidates":candidates,"yield_exempt":self.sched_req.iter().any(|r|r.is_yield),
            "monotonic_ns":nixie_common::general::monotonic_timestamp_ns(),
            "timestamp_ns":SystemTime::now().duration_since(SystemTime::UNIX_EPOCH).ok().map(|d|d.as_nanos()),
            "experiment_mode":"RESEARCH_B_SCHEDULER_PROTOTYPE",
            "model_scope":"incoming off-GPU H2D proxy; excludes victim eviction, CPU queueing, and extra tier hops",
        }));
    }
}

// scheduling logic
impl ScheduleQueue {''')
p.write_text(t)
change('src/daemon/src/runtime/schedule/scheduler.rs','''        self.sched_queue.cooldown(Some(cooldown));''',
       '''        let cooldown = self.sched_queue.research_cooldown(cooldown);
        self.sched_queue.cooldown(Some(cooldown));''')
print('OPT_IN_RESEARCH_SCHEDULER_ADDED')
