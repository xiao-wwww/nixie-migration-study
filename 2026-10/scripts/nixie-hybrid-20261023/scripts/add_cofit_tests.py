from pathlib import Path
p=Path('/home/biubiu/Nixie/src/daemon/src/runtime/schedule/policy.rs')
t=p.read_text();marker='''    #[test]
    fn compute_cooldown_uses_max_of_inputs() {'''
assert t.count(marker)==1
t=t.replace(marker,'''    #[test]
    fn hybrid_warm_slot_preserves_priority_and_bounded_wait() {
        let mut env=new_test_queue();
        let queue=&mut env.queue;
        queue.research_policy=Some(super::super::research::ResearchPolicy::Fifo);
        queue.schedule_push(1,req_scheduling(1));queue.schedule_push(2,req_scheduling(1));
        set_client_priority(queue,1,Priority::Fixed(PriorityLevel::Interactive));
        set_client_priority(queue,2,Priority::Fixed(PriorityLevel::Interactive));
        queue.sched_req[0].time=Instant::now()-Duration::from_millis(100);
        queue.hybrid_set_cofit_candidates([2].into_iter().collect());
        queue.compute_prioritization();queue.apply_research_order();
        assert_eq!(queue.sched_req.front().unwrap().pid,2);
        queue.sched_req.iter_mut().find(|request|request.pid==1).unwrap().time=Instant::now()-Duration::from_secs(2);
        queue.compute_prioritization();queue.apply_research_order();
        assert_eq!(queue.sched_req.front().unwrap().pid,1);
        queue.sched_req.iter_mut().find(|request|request.pid==1).unwrap().time=Instant::now()-Duration::from_millis(100);
        set_client_priority(queue,2,Priority::Fixed(PriorityLevel::Batch));
        queue.compute_prioritization();queue.apply_research_order();
        assert_eq!(queue.sched_req.front().unwrap().pid,1);
    }

    #[test]
    fn hybrid_warm_slot_never_bypasses_memory_yield_requests() {
        let mut env=new_test_queue();let queue=&mut env.queue;
        queue.research_policy=Some(super::super::research::ResearchPolicy::Fifo);
        queue.schedule_push(1,req_yield_then_schedule(1));queue.schedule_push(2,req_scheduling(1));
        queue.hybrid_set_cofit_candidates([2].into_iter().collect());
        queue.compute_prioritization();queue.apply_research_order();
        assert_eq!(queue.sched_req.front().unwrap().pid,1);
        assert!(queue.sched_req.front().unwrap().is_yield);
    }

'''+marker)
p.write_text(t)
print('HYBRID_COFIT_POLICY_TESTS_ADDED')
