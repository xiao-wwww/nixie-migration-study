"""Independent CPU-only E5 protocol raw checker v3 for the actual cohort schema.

Checks operation/state identity, primary-context quiescence, exact whole-B
copies/publication, role credit transactions, worker permission/exit chains and
observed pending A requests. Does not import a CUDA library or run commands.
Missing mandatory protocol evidence is INCOMPLETE_EVIDENCE, distinct from a
NOT_COVERED application scene. This module does not certify a budget or replace
the separate Native numerical, resource, preload or source-regression gates.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys

HERE=Path(__file__).resolve().parent
E3_SHA="9f3f740654cda29a5b125917574b5e8f8c6ccaf445805eee6662ff0fe4cc11a9"
SCOPE="torch-primary-single-submit-cooperative-v1"
MIB=1024**2
NS=10**9


def sha(raw):return hashlib.sha256(raw).hexdigest()
def integer(v,minimum=0):return type(v) is int and v>=minimum
def ts(e):return e.get("monotonic_ns")
def kind(e):return e.get("event_type",e.get("event"))
def clean(e):return {k:v for k,v in e.items() if not k.startswith("_")}
def handle_key(h):return h["idx"],h["generation"],h["bytes"]
def handles(value):return sorted(handle_key(x) for x in value)
def allocations(value):return sorted((x["pointer"],x["bytes"],tuple(handles(x["handles"]))) for x in value)


class Audit:
    def __init__(self):self.errors=[];self.missing=[];self.scene_missing=[];self.inputs={};self.details={}
    def need(self,condition,code,detail=None):
        if not condition:self.errors.append(dict(code=code,detail=detail))
        return bool(condition)
    def unique(self,events,code):
        if not events:self.missing.append(dict(code=code+"_MISSING"));return None
        if len(events)!=1:self.errors.append(dict(code=code+"_AMBIGUOUS",count=len(events)));return None
        return events[0]
    def chain(self,values,label):self.need(all(integer(v) for v in values) and values==sorted(values),"ORDER_"+label,values)
    def read(self,root,relative):
        path=(root/relative).resolve()
        if not path.is_relative_to(root.resolve()):raise ValueError("Case input path escaped root")
        raw=path.read_bytes();self.inputs[str(relative)]=sha(raw);return raw
    def js(self,root,relative):return json.loads(self.read(root,relative).decode("utf-8-sig"))
    def jl(self,root,relative):return [json.loads(x) for x in self.read(root,relative).decode("utf-8-sig").splitlines() if x.strip()]


def read_events(a,root,relative):
    result=[]
    for index,line in enumerate(a.read(root,relative).decode("utf-8",errors="strict").splitlines(),1):
        if "NIXIE_EVENT " in line:line=line.split("NIXIE_EVENT ",1)[1]
        elif not line.lstrip().startswith("{"):continue
        try:value=json.loads(line)
        except ValueError:a.errors.append(dict(code="MALFORMED_TRACE_JSON",file=relative,line=index));continue
        if isinstance(value,dict) and ("event_type" in value or "event" in value):
            result.append(dict(value,_file=relative,_line=index))
    return result


def load_copy_helper():
    path=HERE.parent/"nixie-e2e4-20261118/e3_independent_checker.py"
    if sha(path.read_bytes())!=E3_SHA:raise ValueError("Frozen positive-byte copy validator changed")
    spec=importlib.util.spec_from_file_location("e5_exact_copy_only",path)
    module=importlib.util.module_from_spec(spec);sys.modules[spec.name]=module;spec.loader.exec_module(module)
    return module


def check_credit_snapshot(a,snapshot,quota,label):
    a.need(snapshot["cap_bytes"]==quota and integer(snapshot["pending_bytes"]) and integer(snapshot["logical_committed_bytes"])
           and snapshot["pending_bytes"]+snapshot["logical_committed_bytes"]<=quota,"CREDIT_BOUND",label)
    allocs=snapshot["allocations"];seen=set();total=0
    for item in allocs:
        hs=handles(item["handles"])
        a.need(integer(item["pointer"],1) and item["pointer"] not in seen and integer(item["bytes"],1)
               and item["bytes"]==sum(h[2] for h in hs),"CREDIT_ALLOCATION_SHAPE",label)
        seen.add(item["pointer"]);total+=item["bytes"]
        a.need(bool(hs) and len(hs)==len({h[:2] for h in hs}) and all(0<h[0] and 0<h[1] and 0<h[2]<=128*MIB for h in hs),"CREDIT_HANDLE_SHAPE",label)
    a.need(total==snapshot["logical_committed_bytes"],"CREDIT_LOGICAL_SUM",label)


def verify_ack(a,ack,config,operation,events,*,action=None,role=None,observed_ns=None):
    r=ack["role"];identity=config["roles"][r]
    a.need(ack["protocol_version"]==1 and ack["session_id"]==config["session_id"] and ack["operation_id"]==operation
           and ack["pid"]==identity["pid"] and ack["starttime_ticks"]==identity["starttime_ticks"] and ack["device"]==0
           and ack["single_host_thread"] is True and ack["sealed_scope"]==SCOPE and ack["managed_inventory_complete"] is True,
           "ACK_IDENTITY_SCOPE",dict(operation=operation,role=r))
    if action is not None:a.need(ack["action"]==action,"ACK_ACTION",operation)
    if role is not None:a.need(r==role,"ACK_ROLE",operation)
    check_credit_snapshot(a,ack["credit"],identity["quota_bytes"],operation+"/"+r)
    all_handles=handles(ack["on_gpu_handles"]+ack["off_gpu_handles"])
    charged=sorted(h for x in ack["credit"]["allocations"] for h in handles(x["handles"]))
    a.need(all_handles==charged and len(all_handles)==len({h[:2] for h in all_handles}),"ACK_REAL_INVENTORY_CREDIT_DIFFER",operation)
    if ack["action"]=="Disable":
        a.need(ack["active_leases"]==0 and ack["sync_success"] is True and ack["primary_context_verified"] is True
               and integer(ack["quiesce_sequence"],1) and ack["credit"]["pending_bytes"]==0,"DISABLE_NOT_DRAINED_AND_SYNCHRONIZED",operation)
    match=[e for e in events if kind(e)=="e5_sidecar" and e.get("phase")=="ack" and e.get("ack")==ack]
    # Probe ACK values can be identical for two serialized RPCs in one command.
    # Bind the latest identical raw receipt preceding the consuming daemon event;
    # do not invent an unlogged RPC nonce or reject valid repeated observations.
    if observed_ns is not None:
        match=[e for e in match if ts(e)<=observed_ns]
        if match:
            latest=max(ts(e) for e in match);match=[e for e in match if ts(e)==latest]
    return a.unique(match,"SIDECAR_ACK_"+operation+"_"+r+"_"+ack["action"])


def replay_credit(a,events,config,retirements=None):
    summary={}
    for role,identity in config["roles"].items():
        rows=sorted([e for e in events if kind(e)=="e5_credit" and e.get("pid")==identity["pid"]],key=ts)
        a.need(bool(rows),"ROLE_CREDIT_TRACE_EMPTY",role)
        pending={};live={};used_ids=set();last_transaction=0;counts=defaultdict(int)
        for row in rows:
            a.need(row.get("role")==role and row.get("starttime_ticks")==identity["starttime_ticks"] and row.get("session_id")==config["session_id"],"CREDIT_EVENT_IDENTITY",role)
            phase=row["phase"];extra=row["extra"];counts[phase]+=1
            if phase=="failure":a.need(False,"PERMANENT_CREDIT_FAILURE",extra);continue
            if phase=="primary_context_verified":
                a.need(integer(extra.get("current"),1) and extra["current"]==extra.get("primary")
                       and extra.get("device")==0 and extra.get("checked_on_each_covered_submission") is True,
                       "COVERED_SUBMISSION_PRIMARY_CONTEXT_NOT_VERIFIED",role)
                continue
            snapshot=extra["credit"];check_credit_snapshot(a,snapshot,identity["quota_bytes"],role+"/"+phase)
            if phase=="reserve":
                txn=extra["transaction_id"];size=extra["bytes"]
                a.need(integer(txn,1) and txn not in used_ids and txn>last_transaction and integer(size,1)
                       and extra.get("success") is True,"CREDIT_RESERVE_FAILURE_REPLAY_OR_SIZE",role)
                used_ids.add(txn);last_transaction=txn;pending[txn]=size
            elif phase=="commit":
                txn=extra["transaction_id"];pointer=extra["pointer"]
                a.need(pending.get(txn)==extra["bytes"] and pointer not in live,"CREDIT_COMMIT_WITHOUT_RESERVATION",role)
                pending.pop(txn,None);live[pointer]=dict(pointer=pointer,bytes=extra["bytes"],handles=extra["handles"])
            elif phase=="rollback":
                txn=extra["transaction_id"]
                a.need(extra.get("success") is True and pending.get(txn)==extra["bytes"],"CREDIT_ROLLBACK_NOT_EXACT",role);pending.pop(txn,None)
                # A successful complete workload must not quietly absorb an allocator failure.
                a.need(False,"ROLLBACK_IN_SUCCESSFUL_COHORT",dict(role=role,transaction_id=txn))
            elif phase=="free":
                pointer=extra["pointer"];previous=live.get(pointer)
                a.need(extra.get("success") is True and previous is not None and previous["bytes"]==extra["bytes"]
                       and handles(previous["handles"])==handles(extra["handles"]),"CREDIT_FREE_UNKNOWN_OR_WRONG_GENERATION",role);live.pop(pointer,None)
            else:a.need(False,"UNKNOWN_CREDIT_PHASE",phase)
            a.need(snapshot["pending_bytes"]==sum(pending.values()) and allocations(snapshot["allocations"])==allocations(live.values()),"CREDIT_LEDGER_REPLAY_MISMATCH",dict(role=role,phase=phase))
        # A process-local ledger need not emit cudaFree for library-retained
        # allocations during process destruction. Never fabricate a free event
        # or zero its final snapshot. Only actual exit plus the daemon's full
        # retirement guards can close ownership of the preserved residual set.
        a.need(not pending,"ROLE_CREDIT_TRANSACTION_PENDING_AT_EXIT",role)
        retirement=(retirements or {}).get(role)
        if live:
            a.need(retirement is not None and retirement.get("status")=="PROCESS_EXIT_OWNERSHIP_RETIRED"
                   and retirement.get("session_id")==config["session_id"] and retirement.get("role")==role
                   and retirement.get("identity")=={k:identity[k] for k in ("pid","starttime_ticks")}
                   and retirement.get("exit_code")==0
                   and max(ts(row) for row in rows)<=retirement["child_exit_observed_ns"],
                   "ROLE_TERMINAL_CREDIT_LACKS_ACTUAL_EXIT_RETIREMENT",role)
        a.need(counts["primary_context_verified"]==1,"PRIMARY_CONTEXT_OBSERVATION_DENOMINATOR",role)
        summary[role]=dict(events=len(rows),transactions=len(used_ids),counts=dict(counts),final_pending=sum(pending.values()),final_allocations=len(live),
            terminal_allocations=list(live.values()),terminal_committed_bytes=sum(item["bytes"] for item in live.values()),
            terminal_ledger_zero=not pending and not live,ownership_retirement=retirement,
            interpretation="Terminal local ledger is retained verbatim. Process-exit ownership retirement is distinct from explicit free and does not timestamp physical GPU-page release.")
    a.details["credit_replay"]=summary


def quiescence(a,events,ack,sidecar,stop_begin,stop_ack,copy_begin):
    pid,seq=ack["pid"],ack["quiesce_sequence"]
    rows=[e for e in events if e.get("pid")==pid and e.get("sequence")==seq and ts(stop_begin)<=ts(e)<=ts(stop_ack)]
    qbegin=a.unique([e for e in rows if kind(e)=="quiesce_begin"],"QUIESCE_BEGIN")
    drain=a.unique([e for e in rows if kind(e)=="quiesce_leases_drained"],"QUIESCE_DRAIN")
    sync=a.unique([e for e in rows if kind(e)=="quiesce_cuda_stage" and e.get("stage")=="e5_primary_context_synchronize"],"PRIMARY_CONTEXT_SYNC")
    qend=a.unique([e for e in rows if kind(e)=="quiesce_end"],"QUIESCE_END")
    if all(x is not None for x in (qbegin,drain,sync,qend,sidecar)):
        a.need(drain.get("active_leases")==0 and sync.get("cuda_result")==0 and sync.get("context") not in (None,"0x0","0x0000000000000000")
               and qend.get("in_flight")==0 and qend.get("sync_success") is True,"PRIMARY_CONTEXT_DRAIN_SYNC_FAILED",pid)
        a.chain([ts(stop_begin),ts(qbegin),ts(drain),ts(sync),ts(qend),ts(sidecar),ts(stop_ack),ts(copy_begin)],"QUIESCE_BEFORE_COPY")
    return qbegin


def audit_operations(a,root,config,events):
    strategy=config["strategy"];session=config["session_id"];roles=config["roles"]
    actions=["open","seal_b","arrival","admit_c","c_released"]+([] if strategy=="wait" else ["restore_b"])+["finish"]
    state_names=["unopened","loading_ab","ab_sealed","waiting_for_b_exit" if strategy=="wait" else "b_held","ac_running","c_released"]+([] if strategy=="wait" else ["ab_resumed"])+["finished"]
    paths=sorted((root/"operations").glob("*.request.json"))
    a.need([p.name for p in paths]==[f"{i:03d}-{action}.request.json" for i,action in enumerate(actions,1)],"COMPLETE_OPERATION_SEQUENCE")
    results={};previous_end=0;expected_handles=[]
    for i,action in enumerate(actions,1):
        request=a.js(root,f"operations/{i:03d}-{action}.request.json")
        folder=f"operations/{i:03d}-{action}"
        command,response=a.js(root,folder+"/command.json"),a.js(root,folder+"/response.json")
        stdout=a.read(root,folder+"/stdout.log");a.read(root,folder+"/stderr.log")
        a.need(json.loads(stdout.decode())==response and command["exit_code"]==0,"CLI_REAL_SUCCESS_RESPONSE",action)
        a.need(request["session_id"]==session and request["sequence"]==i and request["operation_id"]==f"{session}-{i}" and request["action"]==action,"REQUEST_IDENTITY_SEQUENCE",action)
        a.need(all(response[k]==request[k] for k in ("session_id","operation_id","sequence","action")) and response["status"]=="PASS" and response["strategy"]==strategy,"RESPONSE_IDENTITY",action)
        scoped=[e for e in events if kind(e)=="e5_cohort" and e.get("operation_id")==request["operation_id"]]
        req=a.unique([e for e in scoped if e.get("phase")=="request"],"REQUEST_"+action)
        done=a.unique([e for e in scoped if e.get("phase")=="complete"],"COMPLETE_"+action)
        if req is None or done is None:continue
        a.need(req["extra"]["request"]==request and done["extra"]["response"]==response,"RAW_COMMAND_RESPONSE_DIFFER",action)
        before,after=state_names[i-1:i+1]
        a.need(done["extra"]["state_before"]==before and done["extra"]["state_after"]==after and response["state"]==after,"STATE_TRANSITION",dict(action=action,expected=[before,after]))
        a.need(done.get("state_before")==before and done.get("state_after")==after,"COMMON_STATE_TRANSITION",action)
        a.chain([previous_end,command["start_ns"],ts(req),response["completed_monotonic_ns"],ts(done),command["end_ns"]],"COMMAND_"+action)
        previous_end=command["end_ns"]
        a.need(response["b_held"]==(strategy!="wait" and after in ("b_held","ac_running","c_released")),"B_HELD_RESPONSE",action)
        if action=="seal_b":
            cp=request["checkpoint"];expected_handles=cp["expected_handles"]
            a.need(cp["step"]==1 and cp["state_manifest_sha256"]==sha(a.read(root,"B/pre-epoch.checkpoint.json")),"SEALED_CHECKPOINT_BINDING")
        else:a.need(request["checkpoint"] is None,"UNEXPECTED_CHECKPOINT_REQUEST",action)
        a.need(handles(response["expected_handles"])==handles(expected_handles),"TERMINAL_WHOLE_B_HANDLES",action)
        if action!="arrival":a.need(request["external_arrival_ns"] is None,"UNEXPECTED_EXTERNAL_ARRIVAL_FIELD",action)
        entries=[e for e in scoped if command["start_ns"]<=ts(e)<=command["end_ns"]]
        for e in entries:
            a.need(e.get("schema")==1 and e.get("session_id")==session and e.get("sequence")==i and e.get("action")==action,"DAEMON_EVENT_COMMAND_IDENTITY",action)
            if not (action=="open" and e["phase"]=="request"):
                a.need(e.get("roles")==roles and e.get("strategy")==strategy,"DAEMON_EVENT_ROLE_IDENTITY",action)
        results[action]=dict(request=request,response=response,command=command,request_event=req,complete_event=done,events=entries)
    return results,expected_handles


def verify_inventories(a,config,operations,expected,events):
    mandatory={"seal_b":dict(seal_b=True),"arrival":dict(before_arrival=True)}
    if config["strategy"]!="wait":
        mandatory["arrival"].update(after_stop=True,immediately_before_copy=True,after_copy=False)
        mandatory["admit_c"]={"before_C_admission":False}
        mandatory["restore_b"]={"before_restore_stop":False,"immediately_before_copy":False,"after_copy":True}
    evidence={}
    for action,stages in mandatory.items():
        op=operations[action];role_evidence={}
        for stage,on_gpu in stages.items():
            row=a.unique([e for e in op["events"] if e["phase"]=="inventory" and e["extra"].get("role")=="B" and e["extra"].get("stage")==stage],"B_INVENTORY_"+action+"_"+stage)
            if row is None:continue
            ack=row["extra"]["observed"];verify_ack(a,ack,config,op["request"]["operation_id"],events,action="Probe",role="B",observed_ns=ts(row))
            a.need(handles(ack["on_gpu_handles"] if on_gpu else ack["off_gpu_handles"])==handles(expected)
                   and (ack["off_gpu_handles"] if on_gpu else ack["on_gpu_handles"])==[] and ack["credit"]["pending_bytes"]==0
                   and row["extra"].get("expected_on_gpu") is on_gpu,"B_INVENTORY_NOT_EXACT",dict(action=action,stage=stage))
            a.need(row["extra"]["state_manifest_sha256"]==operations["seal_b"]["request"]["checkpoint"]["state_manifest_sha256"],"B_INVENTORY_CHECKPOINT_CHANGED")
            role_evidence[stage]=row
        evidence[action]=role_evidence
    return evidence


def verify_actual_copy_guards(a,extra,payload,restore):
    a.need(extra["required_shm_capacity_strict_bytes"]==payload+256*MIB
           and extra["shm_capacity_bytes"]>payload+256*MIB,"ACTUAL_CORE_SHM_STRICT_GUARD")
    if restore:
        a.need(extra["required_physical_free_strict_bytes"]==payload+1024*MIB
               and integer(extra["physical_free_bytes"]) and extra["physical_free_bytes"]>payload+1024*MIB,
               "ACTUAL_CORE_RESTORE_PHYSICAL_GUARD")
    else:
        a.need(extra["physical_free_bytes"] is None and extra["required_physical_free_strict_bytes"] is None
               and extra["shm_free_bytes"]>=payload,"ACTUAL_CORE_EVICT_SHM_FREE_GUARD")


def verify_transfers(a,config,operations,inventories,expected,events):
    copy_helper=load_copy_helper();strategy=config["strategy"];pid_b=config["roles"]["B"]["pid"];pid_a=config["roles"]["A"]["pid"]
    starts=[e for e in events if kind(e)=="migration_start"]
    if strategy=="wait":
        a.need(not starts and not any(kind(e)=="bounded_migration_cycle" for e in events),"WAIT_PERFORMED_COPY")
        a.need(not any(kind(e)=="e5_cohort" and e.get("phase") in ("stop_begin","stop_ack","copy_begin","copy_end","A_resume","B_resume") for e in events),"WAIT_PERFORMED_PAUSE_OR_RESTORE")
        return []
    a.need(len(starts)==2*len(expected),"GLOBAL_COPY_DIRECTION_HANDLE_DENOMINATOR")
    all_receipts=[]
    for action,restore in (("arrival",False),("restore_b",True)):
        op=operations[action];rows=op["events"];op_id=op["request"]["operation_id"]
        phase=lambda name:[e for e in rows if e.get("phase")==name]
        stop=a.unique(phase("stop_begin"),"STOP_BEGIN_"+action)
        begin=a.unique(phase("copy_begin"),"COPY_BEGIN_"+action);end=a.unique(phase("copy_end"),"COPY_END_"+action)
        if any(x is None for x in (stop,begin,end)):continue
        targets={pid_a,pid_b} if strategy=="global" else {pid_b}
        a.need(set(stop["extra"]["target_pids"])==targets and len(stop["extra"]["target_pids"])==len(targets),"EXACT_STOP_TARGETS",action)
        ack_rows=phase("stop_ack");acks=[x["extra"]["ack"] for x in ack_rows]
        a.need({x["pid"] for x in acks}==targets and len(acks)==len(targets) and op["response"]["stop_acks"]==acks,"STOP_ACK_DENOMINATOR",action)
        quiescence_starts={}
        for row in ack_rows:
            ack=row["extra"]["ack"];sidecar=verify_ack(a,ack,config,op_id,events,action="Disable")
            a.need(ack["epoch"]==stop["extra"]["stop_epoch"],"STOP_EPOCH_BINDING",action)
            a.need(ack["was_running"] is (not (restore and ack["role"]=="B")),"STOP_PREVIOUS_PERMISSION",dict(action=action,role=ack["role"]))
            quiescence_starts[ack["role"]]=quiescence(a,events,ack,sidecar,stop,row,begin)
        a.need(begin["extra"]["restore"] is restore and end["extra"]["restore"] is restore and end["extra"]["success"] is True
               and handles(begin["extra"]["whole_handles"])==handles(expected)
               and begin["extra"]["expected_bytes"]==end["extra"]["expected_bytes"]==sum(h["bytes"] for h in expected),"WHOLE_B_COPY_SCOPE",action)
        verify_actual_copy_guards(a,begin["extra"],sum(h["bytes"] for h in expected),restore)
        cycle=end["extra"]["migration_cycle_id"]
        cycle_rows=[e for e in events if kind(e)=="bounded_migration_cycle" and e.get("operation_id")==op_id]
        cbegin=a.unique([e for e in cycle_rows if e.get("phase")=="begin"],"CYCLE_BEGIN_"+action)
        cend=a.unique([e for e in cycle_rows if e.get("phase")=="end"],"CYCLE_END_"+action)
        if cbegin and cend:
            a.need(cbegin["migration_cycle_id"]==cend["migration_cycle_id"]==cycle==op["response"]["migration_cycle_id"] and cend["success"] is True,"COPY_CYCLE_BINDING",action)
            a.chain([ts(begin),ts(cbegin),ts(cend),ts(end)],"COPY_CYCLE_ENVELOPE")
        source,dest=("shm","gpu") if restore else ("gpu","shm")
        directional=[e for e in starts if e.get("migration_cycle_id")==cycle]
        expected_ids={f'{h["idx"]}<{h["generation"]}>':h["bytes"] for h in expected}
        a.need(len(directional)==len(expected_ids) and {e.get("allocation_id") for e in directional}==set(expected_ids)
               and all(e.get("pid")==pid_b and e.get("device")==0 and e.get("source")==source and e.get("destination")==dest for e in directional),"COPY_HAS_EXTRA_MISSING_OR_WRONG_ROLE_HANDLE",action)
        copies=[]
        for allocation,size in expected_ids.items():
            sub,receipt=copy_helper.verify_copy(events,victim_pid=pid_b,device=0,allocation_id=allocation,expected_bytes=size,
                cycle_id=cycle,source=source,destination=dest,start_ns=ts(begin),end_ns=ts(end),a_requests=[])
            a.errors.extend(dict(x,operation=op_id,allocation=allocation) for x in sub.errors)
            a.missing.extend(dict(x,operation=op_id,allocation=allocation) for x in sub.missing)
            copies.append(receipt)
        drained=a.unique([e for e in events if kind(e)=="migration_workers_drained" and e.get("migration_cycle_id")==cycle and ts(begin)<=ts(e)<=ts(end)],"COPY_WORKERS_DRAINED_"+action)
        if drained:
            a.need(drained.get("active_workers")==0,"COPY_WORKERS_REMAIN_ACTIVE",action)
            a.need(all(x.get("end") is not None and ts(x["end"])<=ts(drained) for x in copies),"COPY_DRAIN_PRECEDES_SUCCESSFUL_HANDLE_END",action)
        before=inventories[action].get("immediately_before_copy");after=inventories[action].get("after_copy")
        if before and after:a.chain([ts(before),ts(begin),ts(end),ts(after)],"COPY_INVENTORY_BRACKET")
        resumes={}
        for role,name in (("A","A_resume"),("B","B_resume")):
            expected_resume=(role=="A" and strategy=="global") or (role=="B" and restore)
            found=phase(name)
            if not expected_resume:a.need(not found,"UNEXPECTED_ROLE_RESUME",dict(action=action,role=role));continue
            row=a.unique(found,"RESUME_"+role+"_"+action)
            if row:
                ack=row["extra"]["ack"];sidecar=verify_ack(a,ack,config,op_id,events,action="Enable",role=role)
                a.need(ack["was_running"] is False,"RESUME_PREVIOUSLY_RUNNING",role)
                if sidecar:a.chain([ts(end),ts(sidecar),ts(row),ts(op["complete_event"])],"RESUME_AFTER_COPY")
                expected_active={pid_a,pid_b} if role=="B" else {pid_a}
                a.need(set(row["active_pids"])==expected_active,"RESUME_ACTIVE_SET",dict(action=action,role=role))
                resumes[role]=row
        a.need(set(op["response"]["active_pids"])==({pid_a,pid_b} if restore else {pid_a}),"POST_TRANSFER_ACTIVE_SET",action)
        all_receipts.append(dict(action=action,source=source,destination=dest,cycle=cycle,copy_begin=begin,copy_end=end,
                                 copies=copies,quiescence_starts=quiescence_starts,resumes=resumes))
    return all_receipts


def verify_B_storage(a,root,operations,config):
    row=a.js(root,"B/warm-ready.storages.json")
    inventory=next(e["extra"]["observed"] for e in operations["seal_b"]["events"] if e.get("phase")=="inventory" and e["extra"].get("role")=="B")
    a.need(row["pid"]==config["roles"]["B"]["pid"] and row["starttime_ticks"]==config["roles"]["B"]["starttime_ticks"]
           and row["session_id"]==config["session_id"] and row["phase"]=="warm-ready","B_STORAGE_MANIFEST_IDENTITY")
    a.chain([row["monotonic_ns"],ts(operations["seal_b"]["request_event"])],"B_STORAGE_BEFORE_SEAL")
    allocs=inventory["credit"]["allocations"];names=[s["name"] for s in row["storages"]]
    wanted={f"{prefix}.{suffix}" for prefix in ("parameter","gradient") for suffix in ("0.weight","0.bias","2.weight","2.bias","4.weight","4.bias")}
    wanted.update(f"optimizer.{i}.{kind}" for i in range(6) for kind in ("exp_avg","exp_avg_sq"))
    a.need(set(names)==wanted and len(names)==len(wanted),"B_ALL_CUDA_PARAMETER_GRAD_ADAM_STORAGES")
    coverage=[]
    for storage in row["storages"]:
        low,high=storage["pointer"],storage["pointer"]+storage["bytes"]
        matches=[x for x in allocs if x["pointer"]<=low and high<=x["pointer"]+x["bytes"]]
        a.need(len(matches)==1 and storage["bytes"]>0,"B_STORAGE_NOT_FULLY_IN_SEALED_MANAGED_ALLOCATION",storage["name"])
        coverage.append(dict(name=storage["name"],bytes=storage["bytes"],allocation_pointer=matches[0]["pointer"] if matches else None,
                             handles=matches[0]["handles"] if matches else []))
    a.details["B_tensor_storage_coverage"]=coverage


def verify_all_permission_events(a,config,operations,events):
    by_id={op["request"]["operation_id"]:action for action,op in operations.items()}
    strategy=config["strategy"];counts=defaultdict(int)
    allowed_enables={"A":{"open"}|({"arrival","restore_b"} if strategy=="global" else set()),
                     "B":{"open"}|({"restore_b"} if strategy!="wait" else set()),"C":{"admit_c"}}
    for row in events:
        if kind(row)!="e5_sidecar":continue
        ack=row.get("ack")
        if not a.need(isinstance(ack,dict),"SIDECAR_RECEIPT_WITHOUT_ACK"):continue
        role=ack.get("role");operation=ack.get("operation_id");action=ack.get("action")
        if not a.need(role in config["roles"] and operation in by_id,"UNKNOWN_SIDECAR_ROLE_OR_OPERATION"):continue
        verify_ack(a,ack,config,operation,events,observed_ns=ts(row))
        counts[role+"/"+action]+=1
        if action=="Enable":a.need(by_id[operation] in allowed_enables[role],"PREMATURE_OR_HELD_ROLE_ENABLE",dict(role=role,operation=operation))
        elif action=="Disable":
            a.need(strategy!="wait" and role in ({"A","B"} if strategy=="global" else {"B"})
                   and by_id[operation] in ("arrival","restore_b"),"UNAUTHORIZED_ROLE_DISABLE",dict(role=role,operation=operation))
        else:a.need(action=="Probe","UNKNOWN_GATE_ACTION",action)
    expected={"A/Enable":3 if strategy=="global" else 1,"B/Enable":1 if strategy=="wait" else 2,"C/Enable":1,
              "A/Disable":2 if strategy=="global" else 0,"B/Disable":0 if strategy=="wait" else 2,"C/Disable":0}
    for key,count in expected.items():a.need(counts[key]==count,"EXACT_PERMISSION_ACTION_DENOMINATOR",dict(key=key,observed=counts[key],expected=count))
    a.details["permission_counts"]=dict(counts)


def verify_lifecycle(a,root,config,operations,events):
    session=config["session_id"];roles=config["roles"];strategy=config["strategy"]
    epoch=a.js(root,"measure-go.json")["epoch_ns"]
    arrival=a.js(root,"C-arrival.json")
    a.need(arrival["session_id"]==session and arrival["scheduled_ns"]==epoch+a.js(root,"design.json")["c_arrival_offset_ns"],"C_FROZEN_EXTERNAL_ARRIVAL")
    a.need(operations["arrival"]["request"]["external_arrival_ns"]==arrival["emitted_ns"],"CORE_ARRIVAL_NOT_ACTUAL_EMISSION")
    a.chain([arrival["scheduled_ns"],arrival["emitted_ns"],ts(operations["arrival"]["request_event"])],"C_ARRIVAL")
    exits={}
    for role,identity in roles.items():
        gpu=a.js(root,role+".gpu-allow.json");cpu=a.js(root,role+"/cpu-ready.json");first=a.js(root,role+"/first-cuda.json")
        permit=a.js(root,role+".exit-allow.json");finish=a.js(root,role+"/finish-ready.json");released=a.js(root,role+"/gpu-release-candidate.json")
        result=a.js(root,role+"/result.json");exit_row=a.js(root,"exits/"+role+".json")
        a.need(cpu["pid"]==first["pid"]==result["pid"]==identity["pid"] and cpu["starttime_ticks"]==result["starttime_ticks"]==identity["starttime_ticks"],"WORKER_CONFIG_GENERATION",role)
        for marker in (gpu,permit):a.need(marker["session_id"]==session and marker["role"]==role and marker["allow"] is True,"ROLE_MARKER_AUTHORITY",role)
        authorization=operations["admit_c"] if role=="C" else operations["open"]
        a.chain([cpu["monotonic_ns"],ts(authorization["complete_event"]),gpu["monotonic_ns"],first["call_start_ns"]],"GPU_PERMISSION_"+role)
        init=[e for e in events if kind(e)=="e5_initialization" and e.get("pid")==identity["pid"]]
        a.need(bool(init),"INITIALIZATION_TRACE_MISSING",role)
        for event in init:
            a.need(event.get("role")==role and event.get("starttime_ticks")==identity["starttime_ticks"] and ts(event)>=gpu["monotonic_ns"],"PREMATURE_OR_WRONG_GENERATION_GPU_INITIALIZATION",role)
        for event in events:
            if event.get("pid")==identity["pid"] and kind(event) in ("allocation_map","e5_credit","hybrid_api_begin"):
                a.need(ts(event)>=gpu["monotonic_ns"],"PREPERMIT_GPU_ACTIVITY",dict(role=role,event=kind(event)))
        a.need(exit_row["session_id"]==session and exit_row["role"]==role and exit_row["identity"]=={k:identity[k] for k in ("pid","starttime_ticks")}
               and exit_row["exit_code"]==0 and exit_row["worker_result_sha256"]==a.inputs[role+"/result.json"],"REAL_ROLE_EXIT_BINDING",role)
        a.chain([result["compute_end_ns"],finish["monotonic_ns"],permit["monotonic_ns"],released["release_begin_ns"],released["release_end_ns"],
                 result["result_written_ns"],exit_row["child_exit_observed_ns"],exit_row["child_reaped_observed_ns"]],"ROLE_FINISH_RELEASE_EXIT_"+role)
        drain=a.js(root,"exits/"+role+"-registry-drain.json")
        a.need(drain["status"]=="PASS" and drain["role"]==role and drain["timeout_seconds"]==3
               and 0<=drain["elapsed_seconds"]<=3 and bool(drain["polls"]),"ROLE_REGISTRY_DRAIN_NOT_BOUNDED",role)
        for poll in drain["polls"]:
            a.need(poll["exit_code"]==0 and json.loads(poll["output"])==poll["inventory"]
                   and not any(x.get("status")=="unowned" for x in poll["ownership"]),"ROLE_DRAIN_QUERY_OR_OWNERSHIP_FAILED",role)
            a.chain([exit_row["child_reaped_observed_ns"],poll["monotonic_ns"]],"ROLE_DRAIN_AFTER_REAL_EXIT_"+role)
        a.need(all(x["pid"]!=identity["pid"] for x in drain["polls"][-1]["inventory"]),"ROLE_REMAINS_IN_FINAL_DRAIN",role)
        exits[role]=exit_row
    for action,role in (("c_released","C"),)+((("admit_c","B"),) if strategy=="wait" else ()):
        op=operations[action];row=a.unique([e for e in op["events"] if e["phase"]=="role_exit"],"ROLE_EXIT_"+role)
        if row:
            extra=row["extra"];request_receipt=op["request"]["exit_receipt"];identity=roles[role]
            a.need(extra["role"]==role and extra["identity"]==identity and extra["receipt"]==request_receipt
                   and extra["registry_absent"] is True and extra["all_residual_buffers_absent"] is True and extra["quota_authority_released"] is True,"DAEMON_ROLE_EXIT_NOT_COMPLETE",role)
            a.need(request_receipt==dict(role=role,pid=identity["pid"],starttime_ticks=identity["starttime_ticks"],wrapper_exit_code=0,worker_result_sha256=exits[role]["worker_result_sha256"]),"DAEMON_ROLE_EXIT_RECEIPT_BINDING",role)
            a.chain([exits[role]["child_reaped_observed_ns"],ts(op["request_event"]),ts(row)],"DAEMON_RELEASE_AFTER_REAL_EXIT_"+role)
    admit=a.unique([e for e in operations["admit_c"]["events"] if e["phase"]=="C_admission"],"C_ADMISSION")
    if admit:
        extra=admit["extra"]
        a.need(extra["identity"]==roles["C"] and extra["physical_free_bytes"]>roles["C"]["quota_bytes"]+1024*MIB
               and extra["C_cuda_initialization_authorized_after_response"] is True,"C_ADMISSION_GUARDS")
        verify_ack(a,extra["A_observed"],config,operations["admit_c"]["request"]["operation_id"],events,action="Probe",role="A",observed_ns=ts(admit))
        a.need(extra["A_observed"]["was_running"] is True,"A_NOT_ENABLED_AT_C_ADMISSION")
    bpermit=a.js(root,"B.work-allow.json")
    predecessor=operations["arrival"] if strategy=="wait" else operations["restore_b"]
    a.chain([ts(predecessor["complete_event"]),bpermit["monotonic_ns"]],"B_WORK_RELEASE_AFTER_AUTHORIZED_TRANSITION")
    if strategy!="wait":a.chain([exits["C"]["child_reaped_observed_ns"],ts(operations["c_released"]["complete_event"]),ts(operations["restore_b"]["request_event"])],"C_RELEASE_BEFORE_B_RESTORE")
    a.need(operations["finish"]["response"]["active_pids"]==[],"FINISH_ACTIVE_SET_NOT_EMPTY")
    for role,receipt in exits.items():a.chain([receipt["child_reaped_observed_ns"],ts(operations["finish"]["request_event"])],"FINISH_AFTER_EXIT_"+role)
    if a.errors or a.missing:return {}
    retirements={}
    for role,receipt in exits.items():
        action="c_released" if role=="C" else "admit_c" if role=="B" and strategy=="wait" else "finish"
        retirements[role]=dict(status="PROCESS_EXIT_OWNERSHIP_RETIRED",session_id=session,role=role,
            identity=receipt["identity"],exit_code=receipt["exit_code"],worker_result_sha256=receipt["worker_result_sha256"],
            child_exit_observed_ns=receipt["child_exit_observed_ns"],child_reaped_observed_ns=receipt["child_reaped_observed_ns"],
            daemon_guard_action=action,daemon_guard_completed_ns=ts(operations[action]["complete_event"]),
            raw_exit_receipt="exits/"+role+".json",raw_registry_drain="exits/"+role+"-registry-drain.json",
            guard_scope="Known-generation real exit0 and raw bounded registry drain; frozen core role_exit/Finish also require absent /proc and all daemon SHM/host/storage buffers, with empty permit ownership.",
            vmm_scope="Frozen build-e5-01 sidecar VMM handles use requestedHandleTypes=NONE, no export/import path. No per-handle explicit free or exact physical release-time claim.")
    return retirements


def audit_case(root):
    root=Path(root);a=Audit()
    try:
        design,config,completion=a.js(root,"design.json"),a.js(root,"cohort-config.json"),a.js(root,"completion.json")
        a.need(design["schema"]=="e5-cohort-case-v1" and design["cohort"]=="correctness_instrumented_v1" and config["schema"]==1
               and config["session_id"]==design["session_id"] and config["strategy"]==design["strategy"] and config["device"]==0
               and config["sealed_scope"]==SCOPE and config["managed_budget_bytes"]==design["managed_mib"]*MIB,"COHORT_CONFIG")
        a.need(set(config["roles"])=={"A","B","C"} and len({r["pid"] for r in config["roles"].values()})==3,"THREE_DISTINCT_ROLES")
        for role,id in config["roles"].items():a.need(integer(id["pid"],1) and integer(id["starttime_ticks"],1) and id["quota_bytes"]==design["quota_mib"][role]*MIB,"ROLE_IDENTITY_QUOTA",role)
        a.need(max(config["roles"]["A"]["quota_bytes"]+config["roles"][r]["quota_bytes"] for r in ("B","C"))<=config["managed_budget_bytes"],"PAIR_QUOTA_EXCEEDS_CAP")
        a.need(completion["status"]=="PASS_EXECUTION_PENDING_INDEPENDENT_COHORT_AUDIT" and completion["workload_status"]=="PASS"
               and completion["exit_codes"]==dict(A=0,B=0,C=0) and completion["design_sha256"]==a.inputs["design.json"],"COHORT_EXECUTION_OR_HASH_FAILED")
        # This retirement interpretation is limited to the reviewed nonexportable
        # process-owned VMM implementation, not arbitrary future CUDA IPC builds.
        a.js(root,"build-manifest.json");a.js(root,"source-manifest.json")
        a.need(a.inputs["build-manifest.json"]==design["build_manifest_sha256"]=="41553f7e2b881f6b3292a830d7d3d941a09e38116ecfd65b885716238c15eb8e"
               and a.inputs["source-manifest.json"]==design["source_manifest_sha256"]=="409100042433da1fb007eded520d25d49bec8791f72ffe0c64384806ed57dc00"
               and design["binary_sha256"]=={"nixie":"a61c497574e57a4dc86d786e9c40b95f16ba8bd90dfc1f424f3c963230e884a1",
                    "libnixiesidecar.so":"080c7696b2a1d87d87afd76b33c4be9b9e19dc2424e431da770308c40f195ecb"},
               "PROCESS_EXIT_RETIREMENT_REQUIRES_EXACT_NONEXPORTABLE_CORE")
        cleanup=completion["cleanup"]
        a.need(cleanup["status"]=="PASS" and cleanup["registered_clients_empty"] is True and cleanup["shm_name_exists"] is False,"COHORT_FINAL_CLEANUP")
        events=[]
        for file in ("daemon.trace.log","A.log","B.log","C.log"):events.extend(read_events(a,root,file))
        a.need(not any(kind(e) in ("e5_cohort","e5_credit") and e.get("phase")=="failure" for e in events),"PERMANENT_PROTOCOL_FAILURE")
        operations,expected=audit_operations(a,root,config,events)
        required=6 if config["strategy"]=="wait" else 7
        if len(operations)!=required:a.missing.append(dict(code="CANNOT_JOIN_COMPLETE_OPERATION_CHAIN"))
        else:
            inventories=verify_inventories(a,config,operations,expected,events)
            receipts=verify_transfers(a,config,operations,inventories,expected,events)
            verify_B_storage(a,root,operations,config);retirements=verify_lifecycle(a,root,config,operations,events)
            verify_all_permission_events(a,config,operations,events)
            replay_credit(a,events,config,retirements)
            a.details["transfers"]=receipts
            if config["strategy"]=="local":
                pid=config["roles"]["A"]["pid"]
                a.need(not any(kind(e)=="quiesce_begin" and e.get("pid")==pid for e in events),"LOCAL_A_QUIESCED")
                a.need(not any(kind(e)=="e5_sidecar" and e.get("ack",{}).get("pid")==pid and e["ack"].get("action")=="Disable" for e in events),"LOCAL_A_DISABLED")
            requests=a.jl(root,"A/requests.jsonl");scene=[]
            for transfer in receipts:
                start,end=ts(transfer["copy_begin"]),ts(transfer["copy_end"])
                pending=[r["request_id"] for r in requests if r["emitted_ns"]<end and r["done_ns"]>start]
                scene.append(dict(action=transfer["action"],positive_copy_host_window_ns=[start,end],pending_request_ids=pending,
                                  completed_request_ids=[r["request_id"] for r in requests if start<=r["service_start_ns"]<=r["done_ns"]<=end],hardware_DMA_overlap="UNKNOWN"))
            a.details["scene_observations"]=scene
            a.details["scene_policy"]="Observed only; prospective formal eviction/restore pending qualification is not yet frozen"
            a.details["actual_B_payload_bytes"]=sum(h["bytes"] for h in expected)
        a.details["independent_gates_not_certified_here"]=["Native role numerical comparisons", "continuous resource nonce/NVML observations", "external script/build/source/provenance freeze", "pre-open zero-GPU regression", "actual metadata failure-branch rollback tests", "same-accounting managed budget feasibility", "formal A pending coverage policy"]
    except (OSError,ValueError,KeyError,TypeError,IndexError,StopIteration) as exc:
        a.missing.append(dict(code="MISSING_OR_MALFORMED_PROTOCOL_ARTIFACT",detail=repr(exc)))
    status="FAIL" if a.errors else "INCOMPLETE_EVIDENCE" if a.missing else "PASS"
    return dict(schema="e5-three-role-protocol-audit-v3",status=status,protocol_verified=status=="PASS",full_E5_acceptance=False,
                errors=a.errors,missing=a.missing,scene_missing=a.scene_missing,details=a.details,inputs_sha256=a.inputs,
                checker_sha256=sha(Path(__file__).read_bytes()),scope="Actual new E5 cohort protocol raw evidence only; independent gates explicitly remain separate")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("root",type=Path);p.add_argument("--output",type=Path,required=True)
    args=p.parse_args();report=audit_case(args.root);args.output.write_text(json.dumps(report,indent=2,ensure_ascii=False)+"\n")
    print(json.dumps({k:report[k] for k in ("status","protocol_verified","errors","missing")},ensure_ascii=False))
    raise SystemExit(0 if report["status"]=="PASS" else 1)
