//! Local research prototype. Disabled unless NIXIE_RESEARCH_SCHEDULER is set.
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
