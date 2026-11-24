"""Independent whole-case E5 auditor: provenance, resources, lifecycle and numerics.

CPU-only and read-only. Calibration can pass its executed safety/numerical
gates while pressure remains unestablished; it never becomes formal-eligible.
Mandatory evidence absent -> INCOMPLETE_EVIDENCE, safety failure -> FAIL,
and only a prospectively required scene miss -> NOT_COVERED.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import posixpath
from pathlib import Path, PurePosixPath
import sys

HERE=Path(__file__).resolve().parent
MIB=1024**2
NS=10**9
GPU_UUID="GPU-0f63e836-56e0-8291-5916-408b84e513b7"
DEPENDENCIES={"e5_protocol_audit_v3.py":"548b69e4015a3d624eb5490a4bb31cdf5c92345c54537fe1b181c567dc5db1fa",
              "e5_role_audit_v3.py":"e9131f4abe425e3e0500ceca7f00d9a13a843c22c423aad8da88c83a2e4ca594",
              "e5_native_audit_v3.py":"71b9d2993c5b1367e4924189fdf566f9113297fe90951b55357a1cfc4e2bdfcb",
              "e5_restore_schedule_audit_v2.py":"6c8c3e649f5e3e250d6a13921afffd3c6bdcc4f7b155d6dbb5ea7d64caf25034",
              "e5_formal_metadata_audit_v2.py":"c263b5ca9a2c6eba23dca0b1a40df667c8f8a0db7cf31648b3171b9161a17b16"}


def sha_file(path):
    h=hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda:f.read(MIB),b""):h.update(block)
    return h.hexdigest()


def load_module(filename):
    path=HERE/filename
    if sha_file(path)!=DEPENDENCIES[filename]:raise ValueError("Auditor dependency changed: "+filename)
    spec=importlib.util.spec_from_file_location("e5_whole_"+path.stem,path)
    module=importlib.util.module_from_spec(spec);sys.modules[spec.name]=module;spec.loader.exec_module(module);return module


def basename(path):return PurePosixPath(str(path).replace("\\","/")).name
def raw_json(path):return json.loads(Path(path).read_text(encoding="utf-8-sig"))
def integer(value,minimum=0):return type(value) is int and value>=minimum


class Audit:
    def __init__(self,root):self.root=Path(root).resolve();self.errors=[];self.missing=[];self.inputs={};self.gates={};self.observations={}
    def need(self,condition,code,detail=None):
        if not condition:self.errors.append(dict(code=code,detail=detail))
        return bool(condition)
    def absent(self,code,detail=None):self.missing.append(dict(code=code,detail=detail))
    def path(self,relative):
        path=(self.root/relative).resolve()
        if not path.is_relative_to(self.root):raise ValueError("Input path escapes case root")
        return path
    def raw(self,relative):
        path=self.path(relative);data=path.read_bytes();self.inputs[str(relative)]=hashlib.sha256(data).hexdigest();return data
    def js(self,relative):return json.loads(self.raw(relative).decode("utf-8-sig"))
    def jl(self,relative):return [json.loads(x) for x in self.raw(relative).decode("utf-8-sig").splitlines() if x.strip()]
    def chain(self,values,code):self.need(all(integer(x) for x in values) and values==sorted(values),code,values)
    def merge(self,report,label):
        self.gates[label]=report
        self.errors.extend(dict(code=label+"_FAILED",detail=e) for e in report.get("errors",[]))
        self.missing.extend(dict(code=label+"_MISSING",detail=e) for e in report.get("missing",[]))
        if report.get("status")=="FAIL" and not report.get("errors"):self.need(False,label+"_FAILED_WITHOUT_DETAILS")


def locate_bound_root(declared,anchor,explicit=None):
    candidates=[Path(explicit)] if explicit else [Path(declared),Path(anchor)/basename(declared),HERE/basename(declared)]
    existing=[p.resolve() for p in candidates if p.is_dir()]
    if not existing:raise FileNotFoundError("No explicit or controlled-basename mirror: "+str(declared))
    return existing[0]


def provenance(a,expected_freeze_sha256,build_snapshot_root=None):
    d,c,f,profile,build,source=[a.js(x) for x in ("design.json","completion.json","input-freeze.json","profile.json","build-manifest.json","source-manifest.json")]
    a.need(a.inputs["input-freeze.json"]==expected_freeze_sha256==d["input_freeze_sha256"],"EXTERNAL_INPUT_FREEZE_CHANGED")
    a.need(f["schema"]=="e5-cohort-input-freeze-v1" and d["schema"]=="e5-cohort-case-v1" and d["cohort"]=="correctness_instrumented_v1","CASE_SCHEMA")
    a.need(c["design_sha256"]==a.inputs["design.json"] and f["profile_sha256"]==d["profile_sha256"]==a.inputs["profile.json"],"DESIGN_PROFILE_HASH_BINDING")
    a.need(f["script_sha256"]==d["script_sha256"] and f["helper_sha256"]==d["helper_sha256"],"CASE_SCRIPT_HELPER_FREEZE")
    scripts=dict(worker="e5_app_worker_v3.py",controller="e5_cohort_case_v5.py",role_checker="e5_role_audit_v3.py",native_checker="e5_native_audit_v3.py",
                 formal_admission="e5_formal_admission_v1.py",restore_scheduler="e5_restore_schedule_v1.py")
    a.need(set(d['script_sha256'])==set(scripts),'FINAL_SIX_SCRIPT_IDENTITIES')
    for key,name in scripts.items():
        if key=="controller":
            matches=[p for p in a.path("scripts-snapshot").glob("e5_cohort_case*.py") if sha_file(p)==d["script_sha256"][key]]
            if len(matches)!=1:raise ValueError("No unique controller snapshot matching external freeze")
            name=matches[0].name
        if "script_files" in d:a.need(d["script_files"][key]==name,"DECLARED_SCRIPT_FILENAME",key)
        a.need(hashlib.sha256(a.raw("scripts-snapshot/"+name)).hexdigest()==d["script_sha256"][key],"SCRIPT_SNAPSHOT_HASH",name)
    for name,h in d["helper_sha256"].items():a.need(hashlib.sha256(a.raw("scripts-snapshot/"+name)).hexdigest()==h,"HELPER_SNAPSHOT_HASH",name)
    if "forward_library_sha256" in f:
        libraries=f["forward_library_sha256"]
        a.need(libraries==d["forward_library_sha256"] and len(libraries)==2
               and all(sum(basename(p)==name or basename(p).startswith(name+".") for p in libraries)==1 for name in ("libcublas.so.12","libcublasLt.so.12"))
               and all(p.startswith("/") and posixpath.normpath(p)==p and len(h)==64 for p,h in libraries.items()),"EXTERNAL_FORWARD_LIBRARY_BINDING")
    a.need(d["script_sha256"]["worker"]=="890bf7eb8fd03fed0ac261ee742bd20bf3c36a005f45dbf91b6f94b88ee89d72"
           and d["script_sha256"]["role_checker"]==DEPENDENCIES["e5_role_audit_v3.py"] and d["script_sha256"]["native_checker"]==DEPENDENCIES["e5_native_audit_v3.py"],"APP_AUDITOR_PROFILE_CHANGED")
    a.need(d["training"]["width"]==1024,"NEW_COHORT_WIDTH_1024")
    binding=d["native_A_equivalence"]
    a.need(binding["file"]=="native-A-equivalence-gate.json","NATIVE_A_EQUIVALENCE_FILENAME")
    gate=a.js(binding["file"])
    a.need(a.inputs[binding["file"]]==binding["sha256"]==f["native_A_equivalence_sha256"]==profile["native_A_equivalence"]["sha256"],"EXTERNAL_A_EQUIVALENCE_HASH")
    a.need(gate["schema"]=="e5-native-A-worker-equivalence-gate-v2" and gate["status"]=="PASS" and gate["errors"]==[]
           and gate["role"]=="A" and gate["candidate_worker_sha256"]==d["script_sha256"]["worker"]
           and gate["reference_worker_sha256"]=="0dfb48ac2c423dc00f12896226adae0f225d1f26800a03d3e6ad5867f9e48648"
           and len(gate["approved_references"])==6,"EXACT_A_EQUIVALENCE_SCOPE")
    selected=[row for row in gate["approved_references"] if row["repeat"]==d["repeat"] and row["arrival"]==d["A"]["arrival"]]
    a.need(len(selected)==1 and selected[0]["audit_file"]==d["references"]["A"]["audit_file"]
           and selected[0]["audit_sha256"]==d["references"]["A"]["audit_sha256"],"SELECTED_A_EQUIVALENCE_APPROVAL")
    for role,ref in d["references"].items():
        a.need(ref["audit_file"]==("independent-native-audit-v1.json" if role=="A" else "independent-native-audit-v3.json"),"EXPLICIT_ROLE_NATIVE_APPROVAL_VERSION",role)
    for key,file in (("build_manifest_sha256","build-manifest.json"),("source_manifest_sha256","source-manifest.json")):
        a.need(f[key]==d[key]==a.inputs[file],"SOURCE_BUILD_FREEZE",key)
    a.need(build["status"]=="PASS" and build["source_manifest_sha256"]==a.inputs["source-manifest.json"]
           and build["source_files"]==source["files"] and build["binary_sha256"]==d["binary_sha256"],"BUILD_SOURCE_TABLE_BINDING")
    a.need(source["source_root"]==d["isolated_repo"] and d["expected_sidecar_path"]==d["isolated_repo"]+"/target/release/libnixiesidecar.so","EXACT_ISOLATED_SOURCE_AND_SIDECAR")
    roots=[Path(build_snapshot_root)] if build_snapshot_root else sorted(HERE.glob("build-e5-*"))
    matching=[p for p in roots if (p/"build-manifest.json").is_file() and sha_file(p/"build-manifest.json")==a.inputs["build-manifest.json"]]
    if len(matching)!=1:a.absent("UNIQUE_IMMUTABLE_BUILD_SNAPSHOT_REQUIRED",[str(p) for p in matching])
    else:
        snapshot=matching[0]
        for name,record in source["files"].items():
            target=(snapshot/"source"/name).resolve()
            a.need(target.is_relative_to((snapshot/"source").resolve()) and sha_file(target)==record["sha256"],"SOURCE_SNAPSHOT_FILE_HASH",name)
        for name,h in build["binary_sha256"].items():a.need(sha_file(snapshot/"binaries"/name)==h,"BINARY_SNAPSHOT_HASH",name)
        a.observations["bound_build_snapshot"]=str(snapshot)
    tests=build.get("tests",build.get("commands",[]))
    # The concrete CPU test record list is validated below by its real field.
    if not tests:
        tests=next((v for v in build.values() if isinstance(v,list) and v and isinstance(v[0],dict) and "passed_tests" in v[0]),[])
    a.need(build.get("passed_cpu_tests")==60 and bool(tests) and all(t.get("status")=="PASS" and t.get("exit_code")==0 for t in tests)
           and sum(t.get("passed_tests",0) for t in tests)==60,"CPU_REGRESSION_BUILD_GATE")
    a.need(d["training"]==profile["training"] and d["managed_mib"]==profile["managed_mib"] and d["quota_mib"]==profile["quota_mib"]
           and d["shmem_mib"]==profile["shmem_mib"] and d["c_arrival_offset_ns"]==profile["c_arrival_offset_ns"],"CASE_PROFILE_VALUES")
    repeat=d["repeat"];a.need(d["seeds"]==dict(A=19+repeat,B=19+repeat,C=119+repeat) and d["references"]==profile["native_references"][str(repeat)],"MATCHED_ROLE_SEEDS_REFERENCES")
    a.need(d["floors"]==dict(windows_start=4096*MIB,windows_runtime=1024*MIB,wsl=1536*MIB,gpu=1024*MIB),"RESOURCE_FLOORS_CHANGED")
    gpu=a.js("gpu-driver-identity.json")
    a.need(gpu["exit_code"]==0 and [x.strip() for x in gpu["stdout"].strip().split(",")]==[GPU_UUID,profile["driver_version"]]
           and 0<=gpu["end_ns"]-gpu["start_ns"]<=3*NS,"GPU_DRIVER_IDENTITY_FRESHNESS")
    return d,c,f,profile


def resource_stream(a,design,cpu):
    hosts=a.jl("host-memory-checks.jsonl");samples=a.jl("resource-samples.jsonl");queries=a.jl("monitor/monitor-queries.jsonl")
    persistent=a.jl("monitor/persistent-probe/persistent-probe-receipts.jsonl")
    a.need(a.js("monitor/monitor-identity.json")==design["monitor_identity"],"MONITOR_IDENTITY")
    identity=design["monitor_identity"]
    for key,helper in (("helper_sha256","nvml_persistent_probe.py"),("helper_v1_dependency_sha256","nvml_memory_probe.py"),
                       ("sampler_sha256","sampler.py"),("original_launcher_sha256","launcher.py"),("integration_sha256","monitor_cohort_v2.py")):
        a.need(identity[key]==design["helper_sha256"][helper],"MONITOR_CODE_BINDING",helper)
    a.need(identity["timeout_seconds"]==3 and identity["gpu_floor_bytes"]==1024*MIB and identity["ram_floor_bytes"]==1536*MIB,"MONITOR_FIXED_RESOURCE_GATES")
    a.need(bool(hosts) and len(hosts)==len(samples)==len(queries),"RESOURCE_SAMPLE_DENOMINATOR")
    ledger={}
    for i,h in enumerate(hosts):
        nonce=h["request"]["nonce"];response=h["response"]
        a.need(nonce not in ledger and response["nonce"]==nonce,"HOST_NONCE_UNIQUE_IDENTITY");ledger[nonce]=h
        start,end=h["start_monotonic_ns"],h["finish_monotonic_ns"]
        a.chain([start,h["request_published_monotonic_ns"],h["response_received_monotonic_ns"],end],"HOST_NONCE_ORDER")
        a.need(h["status"]=="PASS" and not response.get("error") and not h.get("mismatched_response_nonces")
               and h["deadline_monotonic_ns"]==start+3*NS and h["roundtrip_ns"]==end-start<=3*NS
               and h["available_bytes"]==response["available_bytes"]>=h["minimum_bytes"]>=(4096*MIB if i==0 else 1024*MIB),"HOST_FRESHNESS_FLOOR")
        a.need(0<=response["available_bytes"]<=response["total_bytes"] and integer(response["monitor_pid"],1),"HOST_MEMORY_SCHEMA")
    observations=[x["observation"] for x in persistent]
    a.need(bool(persistent) and persistent[0]["operation"]=="startup" and persistent[-1]["operation"]=="shutdown"
           and all(x["success"] is True for x in persistent),"PERSISTENT_MONITOR_LIFECYCLE")
    a.need([x["seq"] for x in observations]==list(range(len(observations))) and len({x["nonce"] for x in observations})==len(observations)
           and len({x["session"] for x in observations})==len({x["probe_pid"] for x in observations})==1,"PERSISTENT_MONITOR_SEQUENCE_IDENTITY")
    memory=[x for x in observations if x["kind"]=="memory"]
    a.need(len(memory)==len(samples),"PERSISTENT_MEMORY_DENOMINATOR")
    for row in observations:
        a.need(row["status"]=="OK" and row["errors"]==[] and row["gpu_uuid"]==GPU_UUID and row["gpu_index"]==0
               and all(c["nvml_result"]==0 for c in row["calls"]),"NVML_RAW_ERROR_OR_IDENTITY")
        a.chain([row["parent_start_ns"],row["query_start_ns"],row["query_end_ns"],row["parent_end_ns"]],"NVML_QUERY_ORDER")
        a.need(row["parent_end_ns"]-row["parent_start_ns"]<=3*NS,"NVML_QUERY_STALE")
    role_pids={r:v["pid"] for r,v in cpu.items()};valid_pids=set(role_pids.values());minima={"windows":[],"wsl":[],"gpu":[]}
    for i,(sample,query) in enumerate(zip(samples,queries)):
        h,res=sample["windows"],sample["resources"];m=res["monitor"]
        a.need(sample["status"]=="PASS" and ledger.get(h["request"]["nonce"])==h and query["success"] is True and query["observation"]==res,"RESOURCE_LEDGER_CONSISTENCY")
        a.need(sample["number"]==i+1,"RESOURCE_SAMPLE_SEQUENCE")
        a.need(i<len(memory) and all(m.get(k)==v for k,v in memory[i].items()),"MONITOR_RECEIPT_CONSISTENCY")
        a.chain([sample["start_ns"],h["start_monotonic_ns"],h["finish_monotonic_ns"],query["begin_ns"],m["ram_query_start_ns"],m["ram_query_end_ns"],
                 m["query_start_ns"],m["memory_query_start_ns"],m["memory_query_end_ns"],m["query_end_ns"],query["end_ns"],sample["end_ns"]],"RESOURCE_PHASE_ORDER")
        a.need(query["end_ns"]-query["begin_ns"]<=3*NS and res["mem_available_bytes"]>=1536*MIB
               and res["gpu_free_bytes"]==m["free_bytes"]>=1024*MIB,"RESOURCE_FLOOR_OR_STALE")
        for role in sample["authorized_exit_roles"]:
            permit=a.js(role+".exit-allow.json")
            a.need(role in cpu and permit["allow"] is True and permit["monotonic_ns"]<=sample["start_ns"],"RESOURCE_EXIT_AUTHORIZATION_EARLY")
        a.need(sample["ownership_scope"] in ("strict_live_and_registry","certified_role_exit_resource_only"),"RESOURCE_OWNERSHIP_SCOPE")
        if sample["ownership_scope"]=="certified_role_exit_resource_only":a.need(bool(sample["authorized_exit_roles"]),"RESOURCE_ONLY_WITHOUT_EXIT_AUTHORITY")
        if "inventory" in sample:
            clients=sample["inventory"]
            owners=sample["client_ownership"]
            a.need(all(x["pid"] in valid_pids for x in clients) and len(clients)==len(owners)
                   and [x["pid"] for x in clients]==[x["pid"] for x in owners] and len({x["pid"] for x in clients})==len(clients),"UNKNOWN_REGISTRY_CLIENT")
            for owner in owners:
                live=owner["status"]=="owned-live";cached=owner["status"]=="cached-exited"
                a.need(live or cached,"UNKNOWN_REGISTRY_OWNERSHIP_STATUS",owner)
                if not (live or cached):continue
                identity=owner["identity"] if live else owner["cached"];role=identity["role"]
                a.need(role in cpu and all(identity[k]==cpu.get(role,{}).get(k) for k in ("pid","starttime_ticks"))
                       and identity["pid"]==owner["pid"]==identity["child_pid"]==identity["pgid"],"REGISTRY_PROCESS_GENERATION_BINDING",owner)
                if cached:a.need(role in sample["authorized_exit_roles"] and owner["child_exit_code"]==0 and owner["proc_absent"] is True,"REGISTRY_EXIT_WITHOUT_AUTHORITY",owner)
            resident=sum(v["on_gpu_size"] for x in clients for v in x["allocations"])
            a.need(resident==sample["resident_managed_bytes"]<=design["managed_mib"]*MIB,"OBSERVED_MANAGED_CAP")
        for key,value in (("windows",h["available_bytes"]),("wsl",res["mem_available_bytes"]),("gpu",res["gpu_free_bytes"])):minima[key].append(value)
    a.need(samples[0]["phase"]=="fresh_start","RESOURCE_START_PHASE")
    a.observations["resources"]=dict(samples=len(samples),minima_bytes={k:min(v) if v else None for k,v in minima.items()},
        scope="Fresh sampled active-case observations. Cleanup has separate process/registry evidence, not a claim of continuous memory observation")
    return samples


def positive_control(a,path,expected_sha):
    if path is None or expected_sha is None:a.absent("PID_NAMESPACE_POSITIVE_CONTROL_HASH_REQUIRED");return
    value=raw_json(path);a.need(sha_file(path)==expected_sha,"POSITIVE_CONTROL_HASH_CHANGED")
    before,after=value["identity_before"],value["identity_after"]
    a.need(value["schema"]=="e5-wsl-native-gpu-pid-positive-control-v1" and before==after and integer(before["pid"],1)
           and integer(before["starttime_ticks"],1) and value["exit_code"]==0 and 0<=value["query_end_ns"]-value["query_start_ns"]<=3*NS,"POSITIVE_CONTROL_IDENTITY_FRESHNESS")
    parsed=[int(x.strip()) for x in value["stdout"].splitlines() if x.strip()]
    a.need(parsed==value["parsed_pids"] and before["pid"] in parsed and any(x["target"]=="/dev/dxg" for x in value["gpu_device_fd_targets"]),"POSITIVE_CONTROL_KNOWN_GPU_PROCESS")
    a.observations["compute_PID_positive_control"]=dict(path=str(path),sha256=expected_sha,pid=before["pid"],
        scope="Known Native workload PID namespace/visibility control for this host; no universal hidden-context or driver-path claim")


def cpu_and_launch(a,design,config=None):
    cpu=a.js("cpu-ready-identities.json");launches=a.jl("launch-commands.jsonl")
    a.need(set(cpu)=={"A","B","C"} and {x["role"] for x in launches}==set(cpu) and len(launches)==3,"THREE_ROLE_LAUNCH_DENOMINATOR")
    for item in launches:
        role=item["role"];row=a.js(role+"/cpu-ready.json");id=item["identity"]
        a.need(row==cpu[role] and row["pid"]==id["pid"] and row["starttime_ticks"]==id["starttime_ticks"] and row["session_id"]==design["session_id"]
               and row["seed"]==design["seeds"][role] and row["cuda_initialized"] is False and row["application_cuda_api_calls"]==0,"CPU_READY_ACTUAL_IDENTITY",role)
        a.need(item["environment"]["LD_PRELOAD"]==design["expected_sidecar_path"] and item["environment"]["NIXIE_E5_ROLE"]==role
               and item["environment"]["NIXIE_E5_COHORT"]=="1" and not item["environment"].get("NIXIE_BOUNDED_EVICTION")
               and item["environment"]["CUBLAS_WORKSPACE_CONFIG"]==":4096:8","ROLE_ENVIRONMENT",role)
        argv=item["argv"];a.need(argv[argv.index("--role")+1]==role and argv[argv.index("--backend")+1]=="nixie"
               and basename(argv[3])=="e5_app_worker_v3.py" and basename(argv[argv.index("--root")+1])==a.root.name,"ROLE_LAUNCH_ARGV",role)
        preload=a.js(role+"/preload-sidecar-identity.json");maps=a.raw(role+"/cpu-preload.maps.txt").decode()
        mapped=[line.split(maxsplit=5)[5] for line in maps.splitlines() if len(line.split(maxsplit=5))==6 and "libnixiesidecar.so" in line]
        a.need(mapped and set(mapped)=={design["expected_sidecar_path"]} and preload["path"]==design["expected_sidecar_path"]
               and preload["sha256"]==design["binary_sha256"]["libnixiesidecar.so"] and preload["maps_sha256"]==a.inputs[role+"/cpu-preload.maps.txt"],"EXACT_PRELOADED_SIDECAR",role)
        profile=a.js(role+"/numerical-profile.json");a.need(row["numerical_profile_sha256"]==a.inputs[role+"/numerical-profile.json"]
               and profile["role"]==role and profile["seed"]==design["seeds"][role],"ROLE_NUMERICAL_PROFILE",role)
        if config is not None:
            cuda=a.js(role+"/cuda-identity.json")
            for name in ("cudaMalloc","cudaFree","cudaMemcpy","cudaLaunchKernel","cudaDeviceSynchronize","cublasSgemm_v2","cublasGemmEx"):
                binding=cuda["bindings"][name]
                a.need(binding.get("path")==design["expected_sidecar_path"] and binding.get("file_sha256")==design["binary_sha256"]["libnixiesidecar.so"],"CRITICAL_API_BINDING",role+"/"+name)
            a.need(cuda["cohort_config_sha256"]==a.inputs["cohort-config.json"] and cuda["current_stream"]==cuda["default_stream"]
                   and config["roles"][role]["pid"]==id["pid"] and config["roles"][role]["starttime_ticks"]==id["starttime_ticks"],"CUDA_CONFIG_IDENTITY",role)
            a.observations.setdefault("setter_visibility",{})[role]=cuda["bindings"]["cublasSetStream_v2"]
    return cpu


def compute_trace(a,role,identity):
    """Audit covered submissions, not all possible hidden CUDA library paths.

    The frozen core queries each classic handle's actual stream and capture
    state after obtaining its submission lease; Lt checks its explicit stream.
    It does not export the non-submitting SetStream setter or log stream IDs.
    No default-stream assertion is inferred for library-internal work.
    """
    p=load_module("e5_protocol_audit_v3.py");sub=p.Audit();rows=p.read_events(sub,a.root,role+".log")
    a.errors.extend(sub.errors);a.inputs.update(sub.inputs)
    symbols={"cublasSgemm_v2","cublasSgemmEx","cublasSgemmStridedBatched","cublasGemmEx","cublasGemmStridedBatchedEx","cublasLtMatmul"}
    calls={};contexts=set();counts={};resolutions=[]
    for row in rows:
        kind=row.get("event_type","")
        if not kind.startswith("cublas_"):continue
        a.need(row["pid"]==identity["pid"] and row["source"]=="sidecar" and row["tid"]==identity["pid"],"CUBLAS_ACTUAL_OWNER",role)
        if kind=="cublas_reject":a.need(False,"CUBLAS_ACTUAL_REJECTION",row);continue
        symbol=row["symbol"];expected="libcublasLt.so.12" if symbol.startswith("cublasLt") else "libcublas.so.12"
        name=basename(row["forward_path"])
        a.need((name==expected or name.startswith(expected+".")) and int(row["forward_address"],16)>0 and row["status"]==0,
               "CUBLAS_ORIGINAL_DSO_OR_STATUS",row)
        if kind=="cublas_resolve":resolutions.append(row);continue
        a.need(kind in ("cublas_enter","cublas_exit") and symbol in symbols and row["api"]==symbol,"CUBLAS_EVENT_OR_API",row)
        a.need(row["hybrid"] is True and row["context_query_success"] is True and row["primary_context_verified"] is True
               and int(row["context"],16)>0 and row["context"]==row["primary_context"],"CUBLAS_PRIMARY_CONTEXT",row)
        contexts.add(row["primary_context"]);key=row["call_id"]
        a.need(integer(key,1),"CUBLAS_CALL_ID",key)
        calls.setdefault(key,[]).append(row)
    a.need(bool(calls) and len(contexts)==1,"CUBLAS_COMPLETE_NONEMPTY_CONTEXT",role)
    previous_end=None
    for call_id,pair in sorted(calls.items()):
        if not a.need(len(pair)==2 and [x["event_type"] for x in pair]==["cublas_enter","cublas_exit"],"CUBLAS_EXACT_ENTER_EXIT",dict(role=role,call_id=call_id)):continue
        enter,exit=pair
        a.need(enter["reason"]=="lease_held" and exit["reason"]=="returned" and enter["monotonic_ns"]<=exit["monotonic_ns"]
               and all(enter[k]==exit[k] for k in ("pid","tid","api","symbol","context","primary_context","forward_path","forward_address")),
               "CUBLAS_PAIRED_LEASED_SUBMISSION",dict(role=role,call_id=call_id))
        if previous_end is not None:a.need(previous_end<=enter["monotonic_ns"],"CUBLAS_SINGLE_SUBMIT_SEQUENCE",role)
        previous_end=exit["monotonic_ns"];counts[enter["api"]]=counts.get(enter["api"],0)+1
    a.observations.setdefault("actual_compute_calls",{})[role]=dict(calls=len(calls),api_counts=counts,primary_contexts=sorted(contexts),resolution_observations=len(resolutions),
        scope="Covered actual cuBLAS submissions hold the lease with per-call primary-context/stream-capture preflight and successful paired return. Library stream IDs are unrecorded; no hidden-path or universal default-stream claim")


def forward_trace_proof(a,role,identity,design):
    """Bind actual NVIDIA resolution to externally frozen files and raw prefix.

    Windows audit does not resolve Linux symlinks. Canonical routes come from
    the hash-bound controller's live read-only resolution receipts and are
    cross-checked against their exact raw entries and the complete final log.
    """
    libraries=design["forward_library_sha256"];stage="first-step-ready" if role=="C" else "warm-ready"
    report=a.js(role+"/compute-proof-"+stage+"-v2.json")
    prefix=a.raw(report["log_prefix_file"]);full=a.raw(role+".log")
    a.need(report["status"]=="PASS" and report["role"]==role and report["stage"]==stage and report["forward_libraries"]==libraries
           and report["owner_tid"]==identity["pid"] and report["prefix_bytes"]==len(prefix)
           and report["prefix_sha256"]==hashlib.sha256(prefix).hexdigest() and full.startswith(prefix),"COMPUTE_PREFIX_RAW_BINDING",role)
    a.chain([report["check_start_ns"],report["check_end_ns"]],"COMPUTE_PREFIX_CHECK_TIME")
    protocol=load_module("e5_protocol_audit_v3.py");sub=protocol.Audit();rows=protocol.read_events(sub,a.root,role+".log")
    a.errors.extend(sub.errors);a.inputs.update(sub.inputs);byline={r["_line"]:r for r in rows}
    route={posixpath.normpath(path):path for path in libraries};seen=set()
    for pair in report["pairs"]:
        entry,exit=byline[pair["entry_line"]],byline[pair["exit_line"]];canonical=pair["forward_path"]
        a.need(entry["event_type"]=="cublas_enter" and exit["event_type"]=="cublas_exit" and pair["call_id"] not in seen
               and entry["call_id"]==exit["call_id"]==pair["call_id"] and entry["api"]==exit["api"]==pair["api"]
               and entry["monotonic_ns"]==pair["enter_ns"] and exit["monotonic_ns"]==pair["exit_ns"]
               and canonical in libraries and pair["forward_sha256"]==libraries.get(canonical),"COMPUTE_PREFIX_PAIR_RAW_IDENTITY",dict(role=role,pair=pair))
        seen.add(pair["call_id"]);rawpath=entry["forward_path"]
        a.need(exit["forward_path"]==rawpath and (rawpath not in route or route.get(rawpath)==canonical),"FORWARD_ROUTE_CONFLICT",role)
        route[rawpath]=canonical;route[posixpath.normpath(rawpath)]=canonical
        a.need(pair["exit_line"]<=prefix.count(b'\n'),"COMPUTE_PREFIX_PAIR_OUTSIDE_PREFIX",role)
    a.need(len(seen)==report["completed_pairs"]>0,"COMPUTE_PREFIX_COMPLETE_PAIR_COUNT",role)
    primary=[r for r in rows if r.get("event_type")=="e5_credit" and r.get("phase")=="primary_context_verified"]
    if not a.need(len(primary)==1,"FORWARD_PROOF_PRIMARY_RECEIPT_COUNT",role):return
    primary=primary[0]
    a.need(all(primary.get(k)==v for k,v in dict(role=role,pid=identity["pid"],starttime_ticks=identity["starttime_ticks"],session_id=design["session_id"]).items())
           and primary["extra"]["primary"]==report["primary_context"]>0,"FORWARD_PROOF_PRIMARY_IDENTITY",role)
    resolves=[];covered=0
    for row in rows:
        kind=row.get("event_type")
        if kind not in ("cublas_resolve","cublas_enter","cublas_exit"):continue
        canonical=route.get(row["forward_path"],route.get(posixpath.normpath(row["forward_path"])))
        a.need(canonical in libraries,"ACTUAL_CALL_NOT_FROZEN_FORWARD_DSO",dict(role=role,path=row["forward_path"]))
        if kind=="cublas_resolve":resolves.append((row,canonical));continue
        a.need(int(row["primary_context"],16)==primary["extra"]["primary"] and row["monotonic_ns"]>=primary["monotonic_ns"],"ACTUAL_CALL_PRIMARY_RECEIPT_BINDING",role)
        if kind!="cublas_enter":continue
        matched=[r for r,path in resolves if path==canonical and r["api"]==row["api"] and r["forward_address"]==row["forward_address"] and r["monotonic_ns"]<=row["monotonic_ns"]]
        a.need(len(matched)==1,"ACTUAL_COMPUTE_UNIQUE_PRIOR_RESOLVE",dict(role=role,call_id=row["call_id"]))
        getters=("cublasLtMatmulDescGetAttribute","cublasLtMatrixLayoutGetAttribute") if row["api"]=="cublasLtMatmul" else ("cublasGetStream_v2","cublasGetPointerMode_v2")
        for name in getters:a.need(any(path==canonical and r["symbol"]==name and r["monotonic_ns"]<=row["monotonic_ns"] for r,path in resolves),"ACTUAL_COMPUTE_PREFLIGHT_GETTER_RESOLUTION",dict(role=role,getter=name))
        covered+=1
    a.observations.setdefault("external_forward_identity",{})[role]=dict(libraries=libraries,complete_trace_calls=covered,
        prefix_pairs=len(seen),scope="Exact external DSO hashes are verified by frozen controller before/after execution; its canonical route receipt is joined to raw prefix and complete final call trace. No universal hidden API coverage is inferred")


def verify_preload_only(a,d,c,cpu,samples,positive_path,positive_sha):
    a.need(c["status"]=="PASS_CPU_PRELOAD_PROBE" and c["workload_status"]=="NOT_STARTED_EXPECTED" and c["resource_status"]=="PASS"
           and c["exit_codes"]==dict(A=-15,B=-15,C=-15),"CPU_PROBE_EXPECTED_TERMINATION")
    gate=a.js("cpu-preload-gate.json")
    a.need(gate["schema"]=="e5-cpu-preload-gate-v1" and gate["status"]=="PASS" and gate["session_id"]==d["session_id"]
           and basename(gate["root"])==a.root.name and gate["cleanup"]==c["cleanup"] and gate["formal_cases"]==0,
           "CPU_PROBE_CONTROLLER_GATE_BINDING")
    for key in ("profile_sha256","input_freeze_sha256","source_manifest_sha256","build_manifest_sha256","binary_sha256"):
        a.need(gate[key]==d[key],"CPU_PROBE_CONTROLLER_GATE_IDENTITY",key)
    a.need(gate["worker_sha256"]==d["script_sha256"]["worker"] and gate["controller_sha256"]==d["script_sha256"]["controller"],"CPU_PROBE_GATE_SCRIPTS")
    identities=c["cleanup"]["owned_worker_identities"]
    a.need(set(identities)==set(cpu) and all(all(identities[r][k]==cpu[r][k] for k in ("pid","starttime_ticks")) for r in cpu)
           and c["cleanup"]["owned_daemon_identities"]=={} and c["cleanup"]["probe_expected_termination"] is True,"CPU_PROBE_EXIT_IDENTITY")
    a.need(not a.path("cohort-config.json").exists() and not a.path("daemon.trace.log").exists(),"CPU_PROBE_CONFIG_OR_DAEMON_APPEARED")
    p=load_module("e5_protocol_audit_v3.py")
    for role in cpu:
        a.need(not a.path(role+".gpu-allow.json").exists() and not a.path(role+"/first-cuda.json").exists(),"CPU_PROBE_GPU_PERMISSION_OR_CALL",role)
        pa=p.Audit();rows=p.read_events(pa,a.root,role+".log")
        a.errors.extend(pa.errors);a.inputs.update(pa.inputs)
        a.need(sum(x.get("event")=="cpu_ready" for x in rows)==1,"CPU_PROBE_READY_EVENT_DENOMINATOR",role)
        a.need(not any(x.get("event_type") in ("e5_initialization","allocation_map","e5_credit","e5_sidecar")
                       or str(x.get("event_type","")).startswith(("hybrid_api_","cublas_")) for x in rows),"CPU_PROBE_GPU_BACKEND_EVENT",role)
    query=a.js("cpu-preload-gpu-processes.json")
    stdout=a.raw("cpu-preload-gpu-processes.stdout.log").decode();a.raw("cpu-preload-gpu-processes.stderr.log")
    parsed=[int(x.strip()) for x in stdout.splitlines() if x.strip()]
    a.need(query["exit_code"]==0 and 0<=query["end_ns"]-query["start_ns"]<=3*NS and query["compute_pids"]==parsed
           and set(query["owned_pids"])=={x["pid"] for x in cpu.values()} and not set(parsed)&set(query["owned_pids"]),"CPU_PROBE_FRESH_REPORTED_PID_ABSENCE")
    positive_control(a,positive_path,positive_sha)
    a.need(any(s["phase"]=="all_cpu_ready" for s in samples),"CPU_PROBE_ALL_READY_RESOURCE_SAMPLE")
    a.observations["preload_scope"]="Exact frozen worker CPU preload and instrumented sidecar initialization paths; reported process visibility has a known-live positive control. No universal hidden-library initialization proof"


def scenario(a,design,protocol_report,profile):
    windows=protocol_report.get("details",{}).get("scene_observations",[])
    requests=a.jl("A/requests.jsonl");arrival=a.js("C-arrival.json")
    if design["strategy"]=="wait":
        admit=next(a.root.joinpath("operations").glob("*-admit_c/response.json"))
        end=raw_json(admit)["completed_monotonic_ns"];start=arrival["emitted_ns"]
        windows=[dict(action="wait_to_C_admission",positive_copy_host_window_ns=None,window_ns=[start,end],
                      pending_request_ids=[r["request_id"] for r in requests if r["emitted_ns"]<end and r["done_ns"]>start])]
    policy=profile.get("scene_policy")
    missing=[]
    if policy:
        required=policy["required_pending_windows"][design["strategy"]]
        for action in required:
            match=[w for w in windows if w["action"]==action]
            if len(match)!=1 or not match[0]["pending_request_ids"]:missing.append(dict(code="A_PENDING_WINDOW_NOT_COVERED",action=action))
        maximum=policy.get("max_C_emission_lateness_ns")
        if maximum is not None and arrival["emitted_ns"]-arrival["scheduled_ns"]>maximum:missing.append(dict(code="C_EMISSION_LATENESS_NOT_COVERED"))
    elif design["phase"]=="formal":a.absent("FORMAL_SCENE_POLICY_NOT_FROZEN")
    a.observations["scenario"]=dict(status="NOT_COVERED" if missing else "COVERED" if policy else "OBSERVED_ONLY",windows=windows,
        missing=missing,C_emission_lateness_ns=arrival["emitted_ns"]-arrival["scheduled_ns"],policy=policy,
        measurement_scope="Actual emitted-to-response pending intervals; host copy RPC envelopes, not hardware DMA overlap")
    return missing


def audit_case(root,*,expected_freeze_sha256,reference_roots=None,positive_control_path=None,positive_control_sha256=None,
               preload_root=None,build_snapshot_root=None,formal_manifest_path=None,budget_gate_path=None):
    a=Audit(root);phase=None;scene_missing=[];formal_eligible=False
    try:
        # Record an actual execution FAIL before later provenance artifacts are
        # opened. Early resource aborts legitimately lack GPU/worker receipts;
        # keep those missing items while preserving the observed failed attempt.
        if a.path("completion.json").is_file():
            early=a.js("completion.json");phase=early.get("phase")
            if early.get("status")=="FAIL":
                a.need(False,"OBSERVED_EXECUTION_FAILURE",dict(phase=phase,error=early.get("error"),
                    resource_status=early.get("resource_status"),workload_status=early.get("workload_status")))
        d,c,f,profile=provenance(a,expected_freeze_sha256,build_snapshot_root);phase=d["phase"]
        a.need(phase in ("cpu_preload","calibration","pilot","formal"),"UNKNOWN_CASE_PHASE")
        # Record an observed execution failure before optional later evidence is
        # opened. An early aborted case must not turn into mere missing evidence.
        if phase!="cpu_preload":
            a.need(c["status"]=="PASS_EXECUTION_PENDING_INDEPENDENT_COHORT_AUDIT" and c["workload_status"]=="PASS"
                   and c["resource_status"]=="PASS" and c["exit_codes"]==dict(A=0,B=0,C=0),"COHORT_EXECUTION_COMPLETION")
        config=None if phase=="cpu_preload" else a.js("cohort-config.json")
        cpu=cpu_and_launch(a,d,config);samples=resource_stream(a,d,cpu)
        clean=c["cleanup"]
        a.need(clean["status"]=="PASS" and clean["registered_clients_empty"] is True and clean["shm_name_exists"] is False
               and clean["exit_codes"]==c["exit_codes"],"ACTUAL_EXIT_CLEANUP_GATE")
        if phase=="cpu_preload":
            verify_preload_only(a,d,c,cpu,samples,positive_control_path,positive_control_sha256)
            restore=load_module('e5_restore_schedule_audit_v2.py').audit_case(a.root)
            a.merge(restore,'restore_schedule');a.inputs.update(restore['inputs_sha256'])
        else:
            preload_gate=a.js("cpu-preload-gate.json")
            a.need(f["preload_gate_sha256"]==a.inputs["cpu-preload-gate.json"] and preload_gate["status"]=="PASS"
                   and preload_gate["controller_sha256"]==d["script_sha256"]["controller"] and preload_gate["worker_sha256"]==d["script_sha256"]["worker"]
                   and preload_gate["source_manifest_sha256"]==d["source_manifest_sha256"] and preload_gate["build_manifest_sha256"]==d["build_manifest_sha256"]
                   and preload_gate["profile_sha256"]==d["profile_sha256"] and preload_gate["binary_sha256"]==d["binary_sha256"],"BOUND_PRELOAD_GATE")
            pr=locate_bound_root(preload_gate["root"],a.root.parent,preload_root)
            if raw_json(pr/"design.json").get("phase")!="cpu_preload":
                raise ValueError("Preload dependency is not a CPU-only probe")
            preload=audit_case(pr,expected_freeze_sha256=preload_gate["input_freeze_sha256"],positive_control_path=positive_control_path,
                positive_control_sha256=positive_control_sha256,build_snapshot_root=build_snapshot_root)
            a.merge(preload,"preload")
            a.need(preload["phase"]=="cpu_preload","PRELOAD_RECURSION_TARGET_NOT_PROBE")
            if "forward_library_sha256" in d:a.need(raw_json(pr/"design.json")["forward_library_sha256"]==d["forward_library_sha256"],"PRELOAD_FORWARD_LIBRARY_PROFILE_MATCH")
            protocol=load_module("e5_protocol_audit_v3.py").audit_case(a.root);a.merge(protocol,"protocol")
            role_checker=load_module("e5_role_audit_v3.py")
            for role,reference in d["references"].items():
                compute_trace(a,role,cpu[role])
                forward_trace_proof(a,role,cpu[role],d)
                rr=locate_bound_root(reference["root"],a.root.parent,(reference_roots or {}).get(role))
                result=role_checker.audit_role_numerics(a.root,role,rr,expected_reference_audit_sha256=reference["audit_sha256"])
                a.merge(result,"numerical_"+role)
                saved=a.js("numerical-audits/"+role+".json")
                a.need(saved["status"]=="PASS" and saved["schema"]=="e5-role-numerical-audit-v3" and saved["checker_sha256"]==DEPENDENCIES["e5_role_audit_v3.py"]
                       and saved["reference_audit_sha256"]==reference["audit_sha256"],"CONTROLLER_NUMERICAL_GATE",role)
                timing=a.js("numerical-audits/"+role+".timing.json");exit_row=a.js("exits/"+role+".json")
                a.chain([exit_row["child_reaped_observed_ns"],timing["start_ns"],timing["end_ns"]],"POST_EXIT_NUMERICAL_TIMING")
                if role=="C":
                    response=raw_json(next(a.root.joinpath("operations").glob("*-c_released/command.json")))
                    a.chain([timing["end_ns"],response["start_ns"]],"C_NUMERICAL_PASS_BEFORE_CORE_RELEASE_AUTHORITY")
            scene_missing=scenario(a,d,protocol,profile)
            restore=load_module('e5_restore_schedule_audit_v2.py').audit_case(a.root,protocol)
            a.merge(restore,'restore_schedule');a.inputs.update(restore['inputs_sha256'])
            for item in restore['scene_missing']:
                if item not in scene_missing:scene_missing.append(item)
            a.observations['restore_schedule']=restore['details']
            if scene_missing:
                a.observations['scenario']['status']='NOT_COVERED'
                a.observations['scenario']['missing']=scene_missing
            if phase=="formal":
                manifest=a.js('formal-manifest.json');gates=a.js('preformal-gates.json');receipt=a.js('raw-validation-receipt.json')
                if formal_manifest_path is not None:a.need(sha_file(formal_manifest_path)==a.inputs['formal-manifest.json'],'EXPLICIT_FORMAL_MANIFEST_DIFFERS')
                if budget_gate_path is not None:a.need(sha_file(budget_gate_path)==a.inputs['preformal-gates.json'],'EXPLICIT_FORMAL_LEAF_GATE_DIFFERS')
                a.need(d['formal_manifest_sha256']==f['formal_manifest_sha256']==a.inputs['formal-manifest.json']
                       and d['formal_gates_sha256']==f['formal_gates_sha256']==a.inputs['preformal-gates.json']
                       and d['raw_validation_receipt_sha256']==a.inputs['raw-validation-receipt.json']
                       and d['formal_raw_adapter_sha256']==f['formal_raw_adapter_sha256'],'FORMAL_RAW_METADATA_COPY_BINDING')
                try:
                    proof=load_module('e5_formal_metadata_audit_v2.py').validate(manifest,gates,receipt,d,f,profile,
                        manifest_sha256=a.inputs['formal-manifest.json'],gates_sha256=a.inputs['preformal-gates.json'],
                        receipt_sha256=a.inputs['raw-validation-receipt.json'],profile_sha256=d['profile_sha256'],
                        case_basename=a.root.name,whole_checker_sha256=sha_file(__file__))
                    a.observations['formal_metadata']=proof
                except ValueError as exc:a.need(False,'FORMAL_SINGLE_SIX_PILOT_LEAF_METADATA_GATE',str(exc))
            else:a.observations["pressure_gate"]="This calibration/pilot is not formal-eligible; all six fixed final-profile hard/scene/budget proofs remain a separate aggregate gate"
    except (OSError,ValueError,KeyError,TypeError,IndexError,StopIteration) as exc:
        a.absent("MISSING_OR_MALFORMED_WHOLE_CASE_EVIDENCE",repr(exc))
    status="FAIL" if a.errors else "INCOMPLETE_EVIDENCE" if a.missing else "NOT_COVERED" if scene_missing else "PASS"
    formal_eligible=phase=="formal" and status=="PASS"
    return dict(schema="e5-whole-case-independent-audit-v10",status=status,phase=phase,formal_eligible=formal_eligible,
                executed_hard_gates_passed=not a.errors and not a.missing,
                safety_and_numerics_passed=phase in ("calibration","pilot","formal") and not a.errors and not a.missing,
                scope="CPU_PRELOAD_ONLY" if phase=="cpu_preload" else "THREE_ROLE_COHORT",
                errors=a.errors,missing=a.missing,scene_missing=scene_missing,
                gates=a.gates,observations=a.observations,inputs_sha256=a.inputs,checker_sha256=sha_file(__file__),dependency_sha256=DEPENDENCIES,
                interpretation="All executed hard gates are separate from scene coverage and pressure proof. No stable P95/P99 or hardware DMA-overlap claim")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("root",type=Path);p.add_argument("--input-freeze-sha256",required=True)
    p.add_argument("--positive-control",type=Path);p.add_argument("--positive-control-sha256");p.add_argument("--preload-root",type=Path)
    p.add_argument("--build-snapshot-root",type=Path);p.add_argument("--formal-manifest",type=Path);p.add_argument("--budget-gate",type=Path);p.add_argument("--output",type=Path,required=True)
    args=p.parse_args();report=audit_case(args.root,expected_freeze_sha256=args.input_freeze_sha256,positive_control_path=args.positive_control,
        positive_control_sha256=args.positive_control_sha256,preload_root=args.preload_root,build_snapshot_root=args.build_snapshot_root,
        formal_manifest_path=args.formal_manifest,budget_gate_path=args.budget_gate)
    args.output.write_text(json.dumps(report,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
    print(json.dumps({k:report[k] for k in ("status","phase","formal_eligible","errors","missing","scene_missing")},ensure_ascii=False))
    raise SystemExit(0 if report["status"]=="PASS" else 1)
