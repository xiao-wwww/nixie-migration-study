"""Bounded synthetic raw-artifact checks; CPU only, no model/CUDA import."""
import copy
import json
import math
from pathlib import Path
import struct
import tempfile
import unittest

import e5_native_audit as n


class NativeAuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, name, value):
        path = self.root/name; path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(value, bytes): path.write_bytes(value)
        else: path.write_text(json.dumps(value)+"\n")

    def lines(self, name, rows):
        path = self.root/name; path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text("".join(json.dumps(v)+"\n" for v in rows))

    def foreground(self, bad=None):
        epoch = 100; rows=[]
        for i in range(48):
            start=epoch+i*n.NS; previous=start+4; tokens=[]; raw=b""; path=f"A/logits/request-{i:04d}.bin"
            for j in range(16):
                payload=struct.pack("<4f", 1., 2., 3., 0.)
                if bad == "nonfinite" and i==0 and j==0: payload=struct.pack("<4f",1.,float("nan"),3.,0.)
                token=dict(request_id=i,token_index=j,token_id=1 if bad=="argmax" and i==0 and j==0 else 2,
                           dtype="float32",shape=[1,4],raw_file=path,raw_offset=len(raw),raw_bytes=len(payload),
                           full_logits_sha256=n.digest(payload),forward_start_ns=previous+1,forward_return_ns=previous+2,
                           token_end_ns=previous+3,output_verify_start_ns=previous+4,output_verify_end_ns=previous+5,monotonic_ns=previous+6)
                tokens.append(token); raw+=payload; previous+=7
            row=dict(request_id=i,prompt_id=i%4,scheduled_ns=start,emitted_ns=start+1,visible_ns=start+2,service_start_ns=start+3,
                     done_ns=previous+5,monotonic_ns=previous+6,output_tokens=16,input_token_ids=[i%4],
                     token_records=tokens,generated_token_ids=[x["token_id"] for x in tokens],raw_logits_file=path,
                     raw_logits_bytes=len(raw),raw_logits_sha256=n.digest(raw),
                     ttft_verified_ms=(tokens[0]["output_verify_end_ns"]-start)/1e6,
                     tpot_verified_ms=(tokens[-1]["output_verify_end_ns"]-tokens[0]["output_verify_end_ns"])/15e6,
                     e2e_ms=(previous+5-start)/1e6,queue_ms=3/1e6)
            if bad=="time" and i==0:row["e2e_ms"]+=1
            self.put(path,raw); self.put(f"A/request-{i:04d}.json",row)
            self.put(f"arrivals/{i:04d}.json",dict(session_id="s",request_id=i,prompt_id=i%4,scheduled_ns=start,emitted_ns=start+1))
            rows.append(row)
        self.lines("A/requests.jsonl",rows)
        a=n.Audit(self.root)
        n.audit_A(a,dict(session_id="s",A={"arrival":"steady"}),dict(completed_requests=48,tokens_per_request=16,
                  output_validation_in_service=True,compute_end_ns=rows[-1]["done_ns"]+10),
                  dict(input_token_ids=[[0],[1],[2],[3]]),epoch,lambda row,label:None)
        return a

    def test_all_768_raw_logits_and_tokens(self):
        self.assertEqual(self.foreground().errors, [])

    def test_wrong_argmax_rejected(self):
        self.assertIn("A_TOKEN_NOT_RAW_GREEDY_ARGMAX",self.foreground("argmax").errors)

    def test_nonfinite_logits_rejected(self):
        self.assertIn("A_NONFINITE_LOGIT",self.foreground("nonfinite").errors)

    def test_reported_timing_cannot_hide_validation(self):
        self.assertIn("A_REPORTED_TIMING_DIFFERS",self.foreground("time").errors)

    def checkpoint(self, bad=None):
        expected=n.shapes(4096); rows=[]
        for i,(key,shape) in enumerate(expected.items()):
            for name in ("model."+key,"gradient."+key,f"optimizer.state.{i}.exp_avg",f"optimizer.state.{i}.exp_avg_sq"):
                rows.append(dict(name=name,shape=shape,dtype="torch.float32",bytes=math.prod(shape)*4,sha256="a"*64,device="cuda:0"))
            rows.append(dict(name=f"optimizer.state.{i}.step",shape=[],dtype="torch.float32",bytes=4,
                             sha256=n.digest(struct.pack("<f",63 if bad=="step" else 64)),device="cpu"))
        if bad=="missing_gradient":rows=[r for r in rows if r["name"]!="gradient.0.weight"]
        scalars=[]
        for key,value in {"lr":.001,"betas.0":.9,"betas.1":.999,"eps":1e-8,"weight_decay":0,"amsgrad":False,"foreach":False}.items():
            scalars.append(dict(name="optimizer.param_groups.0."+key,type=type(value).__name__,value_repr=repr(value)))
        for i in range(6):scalars.append(dict(name=f"optimizer.param_groups.0.params.{i}",type="int",value_repr=str(i)))
        rng={}
        for label in ("cpu","cuda"):
            file=f"B/final.{label}-rng.bin"; self.put(file,b"rng")
            rng[label]=dict(file=file,bytes=3,sha256=n.digest(b"rng"))
        value=dict(phase="final",completed_steps=64,data_cursor=8192,data_order_sha256="b"*64,
                   verification_start_ns=1,verification_end_ns=2,monotonic_ns=3,tensors=rows,scalar_state=scalars,rng=rng,
                   model_optimizer_sha256="c"*64,gradient_sha256="d"*64)
        self.put("B/final.checkpoint.json",value)
        a=n.Audit(self.root); n.audit_checkpoint(a,"B","final",64,4096,"b"*64,lambda row,label:None)
        return a

    def test_full_model_optimizer_gradient_inventory(self):
        self.assertEqual(self.checkpoint().errors,[])

    def test_missing_gradient_rejected(self):
        self.assertIn("CHECKPOINT_COMPLETE_MODEL_ADAM_GRAD_INVENTORY",self.checkpoint("missing_gradient").errors)

    def test_wrong_adam_counter_rejected(self):
        self.assertIn("ADAM_STEP_COUNTER_DIGEST",self.checkpoint("step").errors)

    def resource_fixture(self,bad=None):
        hosts=[];samples=[];queries=[];receipts=[];owned=dict(pid=5,pgid=5,starttime_ticks=8)
        def obs(i,kind,start):
            return dict(session="monitor",seq=i,nonce=str(i),probe_pid=9,gpu_uuid=n.GPU_UUID,gpu_index=0,
                        status="OK",errors=[],kind=kind,calls=[dict(nvml_result=0)],parent_start_ns=start,
                        query_start_ns=start+2,query_end_ns=start+5,parent_end_ns=start+6)
        receipts.append(dict(success=True,operation="startup",observation=obs(0,"ready",1)))
        for i,phase in enumerate(("fresh_native_start","certified_finish_barrier","after_native_exit"),1):
            start=i*100;minmem=4096*n.MIB if i==1 else 1024*n.MIB
            host=dict(request=dict(nonce=f"h{i}"),response=dict(nonce=f"h{i}",available_bytes=6*1024*n.MIB,total_bytes=16*1024*n.MIB,monitor_pid=7),
                      status="PASS",start_monotonic_ns=start+1,request_published_monotonic_ns=start+2,response_received_monotonic_ns=start+3,
                      finish_monotonic_ns=start+4,deadline_monotonic_ns=start+1+3*n.NS,roundtrip_ns=3,minimum_bytes=minmem,available_bytes=6*1024*n.MIB,
                      mismatched_response_nonces=[])
            mon=obs(i,"memory",start+10);mon.update(memory_query_start_ns=start+13,memory_query_end_ns=start+14,free_bytes=4*1024*n.MIB)
            receipts.append(dict(success=True,operation="memory",observation=copy.deepcopy(mon)))
            mon.update(ram_query_start_ns=start+10,ram_query_end_ns=start+11,gpu_floor_bytes=1024*n.MIB,ram_floor_bytes=1536*n.MIB)
            res=dict(monitor=mon,mem_available_bytes=6*1024*n.MIB,gpu_free_bytes=4*1024*n.MIB)
            hosts.append(host);queries.append(dict(success=True,begin_ns=start+9,end_ns=start+17,observation=res))
            sample=dict(phase=phase,start_ns=start,end_ns=start+18,windows=host,resources=res,status="PASS",
                        ownership_scope="resource_only_after_authorized_exit" if i==3 else "strict_live_native_process")
            if i==2:sample["worker_identity"]=owned
            samples.append(sample)
        receipts.append(dict(success=True,operation="shutdown",observation=obs(4,"shutdown",400)))
        if bad=="nonce": hosts[1]["request"]["nonce"]="h1"
        if bad=="floor": samples[1]["resources"]["gpu_free_bytes"]=0
        self.lines("host-memory-checks.jsonl",hosts);self.lines("resource-samples.jsonl",samples);self.lines("monitor/monitor-queries.jsonl",queries)
        self.lines("monitor/persistent-probe/persistent-probe-receipts.jsonl",receipts);self.put("monitor/monitor-identity.json",{"test":True})
        a=n.Audit(self.root);n.audit_resources(a,{"monitor_identity":{"test":True}},owned,250)
        return a

    def test_persistent_resource_chain(self):
        self.assertEqual(self.resource_fixture().errors,[])

    def test_nonce_reuse_rejected(self):
        self.assertIn("HOST_NONCE_REUSED_OR_MISMATCH",self.resource_fixture("nonce").errors)

    def test_gpu_floor_cannot_be_replaced_by_pass(self):
        self.assertIn("WSL_GPU_RESOURCE_FLOOR",self.resource_fixture("floor").errors)

    def test_missing_case_never_eligible(self):
        report=n.audit_case(self.root,{"worker":"a"*64,"controller":"b"*64})
        self.assertEqual(report["status"],"FAIL");self.assertFalse(report["reference_eligible"])

    def test_raw_path_escape_rejected(self):
        with self.assertRaises(ValueError):n.Audit(self.root).raw("../other.bin")


if __name__=="__main__":
    suite=unittest.defaultTestLoader.loadTestsFromTestCase(NativeAuditTests);result=unittest.TextTestRunner(verbosity=2).run(suite)
    receipt=dict(schema="e5-native-audit-cpu-readiness-v1",status="PASS" if result.wasSuccessful() else "FAIL",tests=result.testsRun,
                 failures=len(result.failures),errors=len(result.errors),synthetic_only=True,GPU_or_WSL_executed=False,
                 checker_sha256=n.digest(Path(n.__file__).read_bytes()),full_real_case_schema_validation="Pending first bounded Native output")
    Path(__file__).with_name("e5-native-audit-cpu-readiness.json").write_text(json.dumps(receipt,indent=2)+"\n")
    raise SystemExit(0 if result.wasSuccessful() else 1)
