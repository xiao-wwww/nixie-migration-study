//! Conservative state for the opt-in, single-GPU Hybrid experiment.
//!
//! This module does not perform CUDA operations or prove quiescence itself.
//! Call `finish_stop` only after every target's Disable RPC and its inner
//! synchronization result succeeded. Idle and yield messages are not such a
//! proof. A failed stop poisons this group until the daemon is restarted.

use std::collections::{BTreeMap, BTreeSet};

#[derive(Clone, Debug, PartialEq, Eq)]
pub(super) struct HybridError(pub String);

impl std::fmt::Display for HybridError {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter.write_str(&self.0)
    }
}

impl std::error::Error for HybridError {}

#[derive(Clone, Debug)]
pub(super) struct AdmissionPermit {
    pub pid: i32,
    pub projected_bytes: u64,
    epoch: u64,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub(super) struct StopToken {
    pub epoch: u64,
    pub targets: Vec<i32>,
}

#[derive(Debug)]
pub(super) struct ActiveGroup {
    max_active: usize,
    budget_bytes: u64,
    epoch: u64,
    members: BTreeMap<i32, u64>,
    quiesced: BTreeSet<i32>,
    stopping: Option<StopToken>,
    failure: Option<String>,
}

impl ActiveGroup {
    pub fn new(max_active: usize, budget_bytes: u64) -> Result<Self, HybridError> {
        if !(1..=2).contains(&max_active) || budget_bytes == 0 {
            return Err(HybridError("Hybrid requires one or two execution slots and an explicit positive residency budget".into()));
        }
        Ok(Self {
            max_active, budget_bytes, epoch: 0, members: BTreeMap::new(),
            quiesced: BTreeSet::new(), stopping: None, failure: None,
        })
    }

    pub fn members(&self) -> Vec<i32> { self.members.keys().copied().collect() }
    pub fn contains(&self, pid: i32) -> bool { self.members.contains_key(&pid) }
    pub fn len(&self) -> usize { self.members.len() }
    pub fn is_empty(&self) -> bool { self.members.is_empty() }
    pub fn epoch(&self) -> u64 { self.epoch }
    pub fn active_since(&self, pid: i32) -> Option<u64> { self.members.get(&pid).copied() }
    pub fn budget_bytes(&self) -> u64 { self.budget_bytes }

    fn ready(&self) -> Result<(), HybridError> {
        if let Some(reason) = &self.failure {
            return Err(HybridError(format!("Hybrid fail-closed: {reason}")));
        }
        if self.stopping.is_some() {
            return Err(HybridError("Hybrid group stop is awaiting complete synchronization acknowledgements".into()));
        }
        Ok(())
    }

    fn advance_epoch(&mut self) -> Result<(), HybridError> {
        match self.epoch.checked_add(1) {
            Some(next) => { self.epoch = next; Ok(()) }
            None => {
                self.fail_closed("Hybrid generation exhausted");
                Err(HybridError("Hybrid generation exhausted".into()))
            }
        }
    }

    /// Bytes are managed physical handles. CUDA context and native allocations
    /// are excluded; the caller must retain the independent physical-free guard.
    /// Inventory must be complete and collected at the serialized admission
    /// boundary. Pending bytes must include outstanding unmaterialized grants.
    pub fn prepare_admission(
        &self, pid: i32, resident_bytes: u64, pending_bytes: u64, restore_bytes: u64,
    ) -> Result<AdmissionPermit, HybridError> {
        self.ready()?;
        if pid <= 0 { return Err(HybridError("invalid Hybrid process id".into())); }
        if !self.contains(pid) && self.len() >= self.max_active {
            return Err(HybridError("Hybrid execution slots are full".into()));
        }
        let projected_bytes = resident_bytes.checked_add(pending_bytes)
            .and_then(|sum| sum.checked_add(restore_bytes))
            .ok_or_else(|| HybridError("Hybrid residency projection overflow".into()))?;
        if projected_bytes > self.budget_bytes {
            return Err(HybridError(format!("Hybrid residency projection {projected_bytes} exceeds budget {}", self.budget_bytes)));
        }
        Ok(AdmissionPermit { pid, projected_bytes, epoch: self.epoch })
    }

    /// Call after successful Enable, without processing another scheduling
    /// request between prepare and commit. If this fails after Enable, the
    /// caller must Disable the process and fail closed, never continue untracked.
    pub fn commit_enabled(&mut self, permit: AdmissionPermit, started_ns: u64) -> Result<(), HybridError> {
        self.ready()?;
        if permit.epoch != self.epoch {
            return Err(HybridError("stale Hybrid admission generation".into()));
        }
        if permit.projected_bytes > self.budget_bytes
            || (!self.contains(permit.pid) && self.len() >= self.max_active) {
            return Err(HybridError("Hybrid admission no longer fits".into()));
        }
        self.advance_epoch()?;
        self.quiesced.remove(&permit.pid);
        self.members.entry(permit.pid).or_insert(started_ns);
        Ok(())
    }

    /// Idle/yield releases a slot, but deliberately does not establish CUDA
    /// quiescence. Its buffers remain ineligible as migration sources until an
    /// explicit successful Disable appears in a completed stop token.
    pub fn release_member(&mut self, pid: i32) -> Result<bool, HybridError> {
        self.ready()?;
        if self.contains(pid) {
            self.advance_epoch()?;
            self.members.remove(&pid);
            return Ok(true);
        }
        Ok(false)
    }

    /// Include every active member automatically. Extra targets should include
    /// incoming and any prospective inactive donor whose last pause was not an
    /// explicit Disable/synchronize acknowledgement.
    pub fn begin_stop(&mut self, extra_pids: &[i32]) -> Result<StopToken, HybridError> {
        self.ready()?;
        if extra_pids.iter().any(|pid| *pid <= 0) {
            return Err(HybridError("invalid Hybrid stop target".into()));
        }
        let mut targets = self.members.keys().copied().collect::<BTreeSet<_>>();
        targets.extend(extra_pids.iter().copied());
        self.advance_epoch()?;
        let token = StopToken { epoch: self.epoch, targets: targets.into_iter().collect() };
        self.stopping = Some(token.clone());
        Ok(token)
    }

    /// Bounded independent-allocation experiment only. Preserve nonvictim membership.
    /// Caller must prove no cross-process memory/synchronization dependencies.
    pub(super) fn begin_subset_stop(&mut self, targets: &[i32]) -> Result<StopToken,HybridError> {
        self.ready()?;
        let unique=targets.iter().copied().collect::<BTreeSet<_>>();
        if unique.is_empty() || unique.len()!=targets.len() || targets.iter().any(|pid|*pid<=0) {
            return Err(HybridError("invalid bounded subset stop targets".into()));
        }
        self.advance_epoch()?;
        let token=StopToken{epoch:self.epoch,targets:unique.into_iter().collect()};
        self.stopping=Some(token.clone());
        Ok(token)
    }

    /// Supply only targets whose transport AND inner synchronization result
    /// succeeded (or whose death the OS independently confirmed). A verified
    /// superset is accepted so the caller can quiesce all live registered PIDs,
    /// including idle clients. Missing, duplicate or stale acknowledgements fail
    /// closed.
    pub fn finish_stop(&mut self, token: &StopToken, acknowledged: &[i32]) -> Result<(), HybridError> {
        let unique = acknowledged.iter().copied().collect::<BTreeSet<_>>();
        let expected = token.targets.iter().copied().collect::<BTreeSet<_>>();
        if self.failure.is_some() || self.stopping.as_ref() != Some(token)
            || token.epoch != self.epoch || unique.len() != acknowledged.len() || !expected.is_subset(&unique) {
            self.fail_closed("incomplete, stale, or invalid group synchronization acknowledgement");
            return Err(HybridError("Hybrid group synchronization was not fully confirmed; migration refused".into()));
        }
        self.advance_epoch()?;
        for pid in &unique {
            self.members.remove(pid);
            self.quiesced.insert(*pid);
        }
        self.stopping = None;
        Ok(())
    }

    pub fn assert_migration_safe(&self, victims: &[i32]) -> Result<(), HybridError> {
        self.ready()?;
        if victims.iter().any(|pid| self.contains(*pid) || !self.quiesced.contains(pid)) {
            return Err(HybridError("Hybrid refuses migration from an active or not explicitly synchronized process".into()));
        }
        Ok(())
    }

    pub fn fail_closed(&mut self, reason: impl Into<String>) {
        if self.failure.is_none() { self.failure = Some(reason.into()); }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn enable(group: &mut ActiveGroup, pid: i32) {
        let permit = group.prepare_admission(pid, 64, 0, 0).unwrap();
        group.commit_enabled(permit, 100).unwrap();
    }

    #[test]
    fn live_group_is_not_a_migration_source_and_full_group_stops_together() {
        let mut group = ActiveGroup::new(2, 256).unwrap();
        enable(&mut group, 1); enable(&mut group, 2);
        assert!(group.assert_migration_safe(&[1]).is_err());
        let token = group.begin_stop(&[3]).unwrap();
        assert_eq!(token.targets, vec![1, 2, 3]);
        assert!(group.assert_migration_safe(&[1, 2]).is_err());
        group.finish_stop(&token, &[3, 1, 2]).unwrap();
        assert!(group.is_empty());
        group.assert_migration_safe(&[1, 2, 3]).unwrap();
        assert!(group.assert_migration_safe(&[4]).is_err());
    }

    #[test]
    fn verified_acknowledgement_superset_also_proves_idle_clients_stopped() {
        let mut group = ActiveGroup::new(2, 256).unwrap();
        enable(&mut group, 1);
        let token = group.begin_stop(&[2]).unwrap();
        group.finish_stop(&token, &[1, 2, 3]).unwrap();
        group.assert_migration_safe(&[1, 2, 3]).unwrap();
    }

    #[test]
    fn one_failed_disable_poison_keeps_conservative_membership() {
        let mut group = ActiveGroup::new(2, 256).unwrap();
        enable(&mut group, 1); enable(&mut group, 2);
        let token = group.begin_stop(&[]).unwrap();
        assert!(group.finish_stop(&token, &[1]).is_err());
        assert_eq!(group.members(), vec![1, 2]);
        assert!(group.assert_migration_safe(&[1]).is_err());
        assert!(group.prepare_admission(3, 0, 0, 0).is_err());
    }

    #[test]
    fn idle_and_yield_do_not_prove_quiescence() {
        let mut group = ActiveGroup::new(2, 256).unwrap();
        enable(&mut group, 1);
        assert!(group.release_member(1).unwrap());
        assert!(group.assert_migration_safe(&[1]).is_err());
        let token = group.begin_stop(&[1]).unwrap();
        group.finish_stop(&token, &[1]).unwrap();
        group.assert_migration_safe(&[1]).unwrap();
        enable(&mut group, 1);
        assert!(group.assert_migration_safe(&[1]).is_err());
    }

    #[test]
    fn capacity_and_outstanding_allocation_and_restore_bytes_are_checked() {
        let mut group = ActiveGroup::new(2, 256).unwrap();
        enable(&mut group, 1); enable(&mut group, 2);
        assert!(group.prepare_admission(3, 64, 0, 0).is_err());
        assert!(group.prepare_admission(1, 200, 32, 24).is_ok());
        assert!(group.prepare_admission(1, 200, 32, 25).is_err());
        assert!(group.prepare_admission(1, u64::MAX, 1, 0).is_err());
    }

    #[test]
    fn already_active_request_does_not_consume_an_extra_slot() {
        let mut group = ActiveGroup::new(2, 256).unwrap();
        enable(&mut group, 1); enable(&mut group, 2);
        let permit = group.prepare_admission(1, 128, 32, 0).unwrap();
        group.commit_enabled(permit, 200).unwrap();
        assert_eq!(group.len(), 2);
        assert_eq!(group.active_since(1), Some(100));
    }

    #[test]
    fn generation_rejects_stale_admission_after_another_enable_or_stop() {
        let mut group = ActiveGroup::new(2, 256).unwrap();
        let stale = group.prepare_admission(1, 0, 64, 0).unwrap();
        enable(&mut group, 2);
        assert!(group.commit_enabled(stale, 200).is_err());
        let stale = group.prepare_admission(1, 64, 64, 0).unwrap();
        let token = group.begin_stop(&[]).unwrap();
        group.finish_stop(&token, &[2]).unwrap();
        assert!(group.commit_enabled(stale, 300).is_err());
    }

    #[test]
    fn stale_or_duplicate_stop_acknowledgements_fail_closed() {
        let mut group = ActiveGroup::new(2, 256).unwrap();
        enable(&mut group, 1);
        let token = group.begin_stop(&[]).unwrap();
        assert!(group.finish_stop(&token, &[1, 1]).is_err());
        assert!(group.assert_migration_safe(&[1]).is_err());
        let mut other = ActiveGroup::new(2, 256).unwrap();
        enable(&mut other, 1);
        let mut token = other.begin_stop(&[]).unwrap();
        token.epoch -= 1;
        assert!(other.finish_stop(&token, &[1]).is_err());
    }
    #[test]
    fn bounded_subset_stop_preserves_unrelated_permission_and_protects_active_data() {
        let mut group=ActiveGroup::new(2,1024).unwrap();
        enable(&mut group,1);enable(&mut group,2);
        let before=group.active_since(1);
        let token=group.begin_subset_stop(&[2]).unwrap();
        assert_eq!(token.targets,vec![2]);
        assert!(group.assert_migration_safe(&[2]).is_err());
        group.finish_stop(&token,&[2]).unwrap();
        assert_eq!(group.members(),vec![1]);
        assert_eq!(group.active_since(1),before);
        assert!(group.assert_migration_safe(&[2]).is_ok());
        assert!(group.assert_migration_safe(&[1]).is_err());
    }
    #[test]
    fn bounded_subset_rejects_duplicate_targets_and_failed_stop_never_licenses_copy() {
        let mut group=ActiveGroup::new(2,1024).unwrap();enable(&mut group,1);enable(&mut group,2);
        assert!(group.begin_subset_stop(&[2,2]).is_err());
        let token=group.begin_subset_stop(&[2]).unwrap();
        assert!(group.finish_stop(&token,&[]).is_err());
        assert!(group.assert_migration_safe(&[2]).is_err());
        assert!(group.prepare_admission(2,0,0,0).is_err());
        assert_eq!(group.members(),vec![1,2]);
    }

}
