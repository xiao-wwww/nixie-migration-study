from pathlib import Path
repo=Path('/home/biubiu/Nixie')
def change(name,old,new):
    path=repo/name;text=path.read_text()
    assert text.count(old)==1,(name,text.count(old),old[:100])
    path.write_text(text.replace(old,new))
name='src/daemon/src/runtime/schedule/scheduler.rs'
change(name,'''            .await.map_err(|_| reject("target Disable/synchronize RPC failed"))?;''',
'''            .await.map_err(|_| reject("target Disable/synchronize RPC failed"))?
            .map_err(|_| reject("target CUDA synchronization failed"))?;''')
change(name,'''        self.sched_queue.update_active(self.active_client);
        // if we meet''','''        if self.hybrid.as_ref().is_some_and(|group|group.len()<self.hybrid_max_active)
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
        // if we meet''')
change(name,'''            let shared=self.list.clone();let control=shared.write().await;
            Self::perform_migration(incoming,-1,None,mem_req,''','''            let needs_restore=mem_req.is_some()
                && self.hybrid_inventory().await?.1.get(&incoming).copied().unwrap_or(0)>0;
            let shared=self.list.clone();let control=shared.write().await;
            if needs_restore {
                Self::perform_migration(incoming,-1,None,None,&control,self.data_manager.clone(),
                    Some((self.hybrid.as_ref().unwrap().epoch(),&quiesced))).await?;
            }
            Self::perform_migration(incoming,-1,None,mem_req,''')
name='src/daemon/src/runtime/schedule/policy.rs'
change(name,'collections::{HashMap, VecDeque},','collections::{HashMap, HashSet, VecDeque},')
change(name,'''pub struct ScheduleQueue {
    research_policy:''','''pub struct ScheduleQueue {
    hybrid_cofit_candidates: HashSet<i32>,
    research_policy:''')
change(name,'''        Self {
            research_policy:''','''        Self {
            hybrid_cofit_candidates: HashSet::new(),
            research_policy:''')
change(name,'''        let candidates=self.research_candidates();
        if let Some(index)=policy.choose(&candidates) {''','''        let candidates=self.research_candidates();
        // Only fill a free Hybrid slot with a fully resident pending process.
        // Preserve priority and the same bounded aging rule as the FIFO control.
        if !candidates.iter().any(|candidate|candidate.wait_ms>=super::research::ResearchPolicy::MAX_WAIT_MS) {
            let priority=candidates.iter().map(|candidate|candidate.priority).max();
            if let Some((index,_))=candidates.iter().enumerate()
                .filter(|(_,candidate)|Some(candidate.priority)==priority && self.hybrid_cofit_candidates.contains(&candidate.pid))
                .max_by(|(_,a),(_,b)|a.wait_ms.total_cmp(&b.wait_ms)) {
                let request=self.sched_req.remove(index).expect("valid Hybrid co-fit index");
                self.sched_req.push_front(request);return;
            }
        }
        if let Some(index)=policy.choose(&candidates) {''')
change(name,'''&& !(follow_same_priority_cooldown && Instant::now() < self.cooldown_until)''',
'''&& !(follow_same_priority_cooldown && Instant::now() < self.cooldown_until
                && !self.sched_req.front().is_some_and(|request|self.hybrid_cofit_candidates.contains(&request.pid)))''')
p=repo/name
p.write_text(p.read_text()+'''
impl ScheduleQueue {
    pub fn hybrid_set_cofit_candidates(&mut self, candidates:HashSet<i32>) {
        self.hybrid_cofit_candidates=candidates;
    }
}
''')
print('HYBRID_RESTORE_AND_WARM_GROUP_REFINED')
