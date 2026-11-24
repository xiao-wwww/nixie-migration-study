from pathlib import Path
p=Path('/home/biubiu/Nixie/src/daemon/src/runtime/schedule/policy.rs')
t=p.read_text();old='''        let will_preempt = self.compute_can_preempt(active_client);'''
assert t.count(old)==1
t=t.replace(old,'''        // A verified co-fit process uses a free slot; it does not preempt the
        // existing higher-priority process and need not wait for its cooldown.
        let will_preempt = if self.sched_req.front().is_some_and(|request|
            !request.is_yield && self.hybrid_cofit_candidates.contains(&request.pid)) {
            PreemptionDecision::AllowPreempt { follow_same_priority_cooldown:false }
        } else { self.compute_can_preempt(active_client) };''')
marker='''    #[test]
    fn hybrid_warm_slot_preserves_priority_and_bounded_wait() {'''
assert t.count(marker)==1
t=t.replace(marker,'''    #[test]
    fn hybrid_lower_priority_can_join_free_slot_without_preempting_active_client() {
        let mut env=new_test_queue();let queue=&mut env.queue;
        queue.research_policy=Some(super::super::research::ResearchPolicy::Fifo);
        queue.schedule_push(2,req_scheduling(1));
        set_client_priority(queue,1,Priority::Fixed(PriorityLevel::Interactive));
        set_client_priority(queue,2,Priority::Fixed(PriorityLevel::Batch));
        queue.hybrid_set_cofit_candidates([2].into_iter().collect());
        queue.cooldown(Some(Duration::from_secs(8)));
        let request=queue.schedule_pop(ActiveClientState::Active{pid:1,since:Instant::now()});
        assert!(matches!(request,Some(GenericRequest::Schedule(SchedRequest{pid:2,..}))));
    }

'''+marker)
p.write_text(t)
print('HYBRID_COFIT_DOES_NOT_PREEMPT_ACTIVE_PRIORITY')
