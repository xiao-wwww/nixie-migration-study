"""CPU-only protocol joins and rejection fixtures; no runtime/core authority."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

import e5_protocol_audit_v3 as p


def config(strategy="local"):
    return dict(schema=1,session_id="test",strategy=strategy,device=0,sealed_scope=p.SCOPE,
                managed_budget_bytes=1024,roles={r:dict(pid=i,starttime_ticks=100+i,quota_bytes=512) for i,r in enumerate(("A","B","C"),1)})


def snapshot(cap=512,pending=0,items=None):
    items=items or []
    return dict(cap_bytes=cap,pending_bytes=pending,logical_committed_bytes=sum(x["bytes"] for x in items),allocations=items)


def ack(role="B",action="Disable",op="test-3"):
    id=config()["roles"][role]
    return dict(protocol_version=1,session_id="test",operation_id=op,epoch=7,action=action,role=role,
                pid=id["pid"],starttime_ticks=id["starttime_ticks"],device=0,was_running=True,
                quiesce_sequence=4 if action=="Disable" else None,active_leases=0,sync_success=action=="Disable",
                primary_context_verified=action=="Disable",single_host_thread=True,sealed_scope=p.SCOPE,
                credit=snapshot(),on_gpu_handles=[],off_gpu_handles=[],managed_inventory_complete=True)


class ProtocolTests(unittest.TestCase):
    def credit(self,bad=None):
        events=[]
        for i,role in enumerate(("A","B","C"),1):
            ident=config()["roles"][role];hs=[dict(idx=i,generation=1,bytes=16)];allocation=dict(pointer=i*4096,bytes=16,handles=hs)
            common=dict(event_type="e5_credit",schema=1,session_id="test",role=role,pid=i,starttime_ticks=ident["starttime_ticks"])
            events.extend([dict(common,phase="reserve",monotonic_ns=i*100,extra=dict(transaction_id=1,bytes=16,success=True,credit=snapshot(pending=16))),
                           dict(common,phase="commit",monotonic_ns=i*100+1,extra=dict(transaction_id=1,pointer=i*4096,bytes=16,handles=hs,credit=snapshot(items=[allocation]))),
                           dict(common,phase="free",monotonic_ns=i*100+2,extra=dict(pointer=i*4096,bytes=16,success=True,handles=copy.deepcopy(hs),credit=snapshot()))])
        if bad=="free_generation":events[2]["extra"]["handles"][0]["generation"]=2
        if bad=="pending":events[0]["extra"]["credit"]["pending_bytes"]=0
        if bad=="missing_reserve":events=events[1:]
        for i,role in enumerate(("A","B","C"),1):
            events.append(dict(event_type="e5_credit",schema=1,session_id="test",role=role,pid=i,starttime_ticks=100+i,
                               phase="primary_context_verified",monotonic_ns=i*100-1,
                               extra=dict(current=123,primary=124 if bad=="nonprimary" else 123,device=0,checked_on_each_covered_submission=True)))
        a=p.Audit();p.replay_credit(a,events,config());return a

    def test_three_role_credit_transaction_replay(self):self.assertEqual(self.credit().errors,[])
    def test_wrong_generation_free_rejected(self):self.assertIn("CREDIT_FREE_UNKNOWN_OR_WRONG_GENERATION",[x["code"] for x in self.credit("free_generation").errors])
    def test_unexplained_pending_ledger_rejected(self):self.assertIn("CREDIT_LEDGER_REPLAY_MISMATCH",[x["code"] for x in self.credit("pending").errors])
    def test_commit_without_reservation_rejected(self):self.assertIn("CREDIT_COMMIT_WITHOUT_RESERVATION",[x["code"] for x in self.credit("missing_reserve").errors])
    def test_identity_observation_does_not_mutate_credit_and_nonprimary_rejects(self):
        self.assertEqual(self.credit().errors,[])
        self.assertIn("COVERED_SUBMISSION_PRIMARY_CONTEXT_NOT_VERIFIED",[x["code"] for x in self.credit("nonprimary").errors])

    def test_repeated_identical_probe_binds_consuming_event(self):
        value=ack(action="Probe");events=[dict(event_type="e5_sidecar",phase="ack",monotonic_ns=t,ack=value) for t in (10,20)]
        a=p.Audit();matched=p.verify_ack(a,value,config(),"test-3",events,action="Probe",observed_ns=15)
        self.assertEqual(matched["monotonic_ns"],10);self.assertEqual(a.errors+a.missing,[])

    def test_disable_requires_primary_context_and_zero_leases(self):
        value=ack();value["active_leases"]=1;value["primary_context_verified"]=False
        event=dict(event_type="e5_sidecar",phase="ack",monotonic_ns=20,ack=value)
        a=p.Audit();p.verify_ack(a,value,config(),"test-3",[event],action="Disable")
        self.assertIn("DISABLE_NOT_DRAINED_AND_SYNCHRONIZED",[x["code"] for x in a.errors])

    def quiesce(self,bad=None):
        value=ack();pid=value["pid"];seq=value["quiesce_sequence"]
        rows=[dict(event_type="quiesce_begin",pid=pid,sequence=seq,monotonic_ns=11),
              dict(event_type="quiesce_leases_drained",pid=pid,sequence=seq,monotonic_ns=12,active_leases=0),
              dict(event_type="quiesce_cuda_stage",pid=pid,sequence=seq,monotonic_ns=13,stage="e5_primary_context_synchronize",cuda_result=0,context="0x123"),
              dict(event_type="quiesce_end",pid=pid,sequence=seq,monotonic_ns=14,in_flight=0,sync_success=True)]
        if bad=="old_scope":rows[2]["stage"]="context_synchronize"
        if bad=="before_drain":rows[2]["monotonic_ns"]=11
        a=p.Audit();p.quiescence(a,rows,value,{"monotonic_ns":15},{"monotonic_ns":10},{"monotonic_ns":16},{"monotonic_ns":17})
        return a

    def test_context_sync_quiescence_chain(self):self.assertEqual(self.quiesce().errors+self.quiesce().missing,[])
    def test_old_sync_scope_does_not_satisfy_E5(self):self.assertIn("PRIMARY_CONTEXT_SYNC_MISSING",[x["code"] for x in self.quiesce("old_scope").missing])
    def test_copy_sync_order_failure(self):self.assertIn("ORDER_QUIESCE_BEFORE_COPY",[x["code"] for x in self.quiesce("before_drain").errors])

    def test_actual_restore_guard_is_strict_and_independent(self):
        payload=16*p.MIB
        extra=dict(required_shm_capacity_strict_bytes=payload+256*p.MIB,shm_capacity_bytes=512*p.MIB,shm_free_bytes=496*p.MIB,
                   required_physical_free_strict_bytes=payload+1024*p.MIB,physical_free_bytes=payload+1024*p.MIB+1)
        a=p.Audit();p.verify_actual_copy_guards(a,extra,payload,True);self.assertEqual(a.errors,[])
        extra["physical_free_bytes"]-=1
        a=p.Audit();p.verify_actual_copy_guards(a,extra,payload,True)
        self.assertIn("ACTUAL_CORE_RESTORE_PHYSICAL_GUARD",[x["code"] for x in a.errors])

    def test_actual_eviction_requires_SHM_free_and_strict_pool_margin(self):
        payload=16*p.MIB
        extra=dict(required_shm_capacity_strict_bytes=payload+256*p.MIB,shm_capacity_bytes=payload+256*p.MIB,shm_free_bytes=payload-1,
                   required_physical_free_strict_bytes=None,physical_free_bytes=None)
        a=p.Audit();p.verify_actual_copy_guards(a,extra,payload,False)
        self.assertEqual({x["code"] for x in a.errors},{"ACTUAL_CORE_SHM_STRICT_GUARD","ACTUAL_CORE_EVICT_SHM_FREE_GUARD"})

    def test_complete_actual_serde_operation_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/"operations").mkdir();(root/"B").mkdir();(root/"B/pre-epoch.checkpoint.json").write_text("{}\n")
            actions=["open","seal_b","arrival","admit_c","c_released","restore_b","finish"]
            states=["unopened","loading_ab","ab_sealed","b_held","ac_running","c_released","ab_resumed","finished"]
            events=[];expected=[];cfg=config()
            for i,action in enumerate(actions,1):
                low=i*100
                cp=None
                if action=="seal_b":
                    expected=[dict(idx=1,generation=4,bytes=16)]
                    cp=dict(step=1,state_manifest_sha256=p.sha((root/"B/pre-epoch.checkpoint.json").read_bytes()),expected_handles=expected)
                req=dict(session_id="test",operation_id=f"test-{i}",sequence=i,action=action,checkpoint=cp,
                         external_arrival_ns=1 if action=="arrival" else None,exit_receipt=None)
                response=dict(status="PASS",session_id="test",operation_id=f"test-{i}",sequence=i,action=action,strategy="local",state=states[i],
                              b_held=states[i] in ("b_held","ac_running","c_released"),active_pids=[],expected_handles=expected,stop_acks=[],migration_cycle_id=None,completed_monotonic_ns=low+5)
                common=dict(event_type="e5_cohort",schema=1,session_id="test",operation_id=f"test-{i}",sequence=i,action=action,strategy="local",roles=cfg["roles"])
                events.extend([dict(common,phase="request",monotonic_ns=low+1,extra=dict(request=req)),
                               dict(common,phase="complete",monotonic_ns=low+6,state_before=states[i-1],state_after=states[i],extra=dict(state_before=states[i-1],state_after=states[i],response=response))])
                (root/"operations"/f"{i:03d}-{action}.request.json").write_text(json.dumps(req))
                folder=root/"operations"/f"{i:03d}-{action}";folder.mkdir()
                (folder/"command.json").write_text(json.dumps(dict(exit_code=0,start_ns=low,end_ns=low+8)))
                (folder/"response.json").write_text(json.dumps(response));(folder/"stdout.log").write_text(json.dumps(response));(folder/"stderr.log").write_text("")
            audit=p.Audit();ops,hs=p.audit_operations(audit,root,cfg,events)
            self.assertEqual(len(ops),7);self.assertEqual(hs,expected);self.assertEqual(audit.errors+audit.missing,[])
            events[-1]["extra"]["state_before"]="ac_running"
            audit=p.Audit();p.audit_operations(audit,root,cfg,events)
            self.assertIn("STATE_TRANSITION",[x["code"] for x in audit.errors])

    def test_missing_safety_evidence_is_not_scene_miss(self):
        with tempfile.TemporaryDirectory() as tmp:
            value=p.audit_case(Path(tmp));self.assertEqual(value["status"],"INCOMPLETE_EVIDENCE")
            self.assertFalse(value["protocol_verified"]);self.assertFalse(value["full_E5_acceptance"])


if __name__=="__main__":
    result=unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(ProtocolTests))
    receipt=dict(schema="e5-protocol-audit-cpu-readiness-v3",status="PASS" if result.wasSuccessful() else "FAIL",tests=result.testsRun,
                 failures=len(result.failures),errors=len(result.errors),checker_sha256=p.sha(Path(p.__file__).read_bytes()),
                 GPU_or_WSL_executed=False,scope="Synthetic protocol predicates; complete real three-role case still requires first-run schema audit")
    Path(__file__).with_name("e5-protocol-audit-cpu-readiness-v3.json").write_text(json.dumps(receipt,indent=2)+"\n")
    raise SystemExit(0 if result.wasSuccessful() else 1)
