"""CPU-only completed-role numerical audit against a frozen E5 Native reference.

Callable before the whole three-role case has finished.  A PASS concerns raw
numerical evidence only: it does not authorize C exit, B restore, admission,
protocol acceptance or resource acceptance.  Those are separate controller and
whole-case gates.  The Native auditor remains unchanged and hash-pinned.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import importlib.util
import json
from pathlib import Path
import struct

HERE = Path(__file__).resolve().parent
NATIVE_CHECKER_SHA = "71b9d2993c5b1367e4924189fdf566f9113297fe90951b55357a1cfc4e2bdfcb"
NATIVE_V1_SHA = "549fd85ed0d4d8fdd20e81eb5432f50c10b446ce876884976eafc599f8ffdcdf"
OLD_WORKER_SHA = "0dfb48ac2c423dc00f12896226adae0f225d1f26800a03d3e6ad5867f9e48648"
NEW_WORKER_SHA = "890bf7eb8fd03fed0ac261ee742bd20bf3c36a005f45dbf91b6f94b88ee89d72"


def sha_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024**2), b""):
            digest.update(block)
    return digest.hexdigest()


def load_native_checker():
    path = HERE / "e5_native_audit_v3.py"
    if sha_file(path) != NATIVE_CHECKER_SHA:
        raise ValueError("Frozen Native raw checker hash changed")
    spec = importlib.util.spec_from_file_location("e5_frozen_native_raw", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def checkpoint_value(row):
    """Numerical fields only; timestamps/addresses are not numerical inputs."""
    return dict(completed_steps=row["completed_steps"],model_optimizer_sha256=row["model_optimizer_sha256"],
                gradient_sha256=row["gradient_sha256"],tensors=row["tensors"],scalar_state=row["scalar_state"],
                rng={k:dict(bytes=v["bytes"],sha256=v["sha256"]) for k,v in row["rng"].items()},
                data_order_sha256=row["data_order_sha256"],data_cursor=row["data_cursor"])


def audit_role_numerics(root, role, reference_root, *, expected_reference_audit_sha256, reference_audit_filename=None):
    n = load_native_checker()
    a, ref = n.Audit(root), n.Audit(reference_root)
    reference_report = None
    try:
        a.need(role in ("A","B","C"), "UNKNOWN_ROLE")
        design = a.js("design.json")
        # Native verifier accepts a role-specific view of the same frozen inputs.
        view = dict(design, role=role)
        result, profile = a.js(f"{role}/result.json"), a.js(f"{role}/numerical-profile.json")
        cpu = a.js(f"{role}/cpu-ready.json")
        computation, finish = a.js(f"{role}/computation-result.json"), a.js(f"{role}/finish-ready.json")
        owned = dict(pid=cpu["pid"],starttime_ticks=cpu["starttime_ticks"])
        a.need(result["status"] == "PASS" and result["role"] == role and result["session_id"] == design["session_id"]
               and result["pid"] == owned["pid"] and result["starttime_ticks"] == owned["starttime_ticks"], "ROLE_RESULT_IDENTITY")
        a.need(finish["result"] == computation and all(result.get(k) == v for k,v in computation.items()), "ROLE_COMPUTATION_RESULT_BINDING")
        profile_sha = a.inputs[f"{role}/numerical-profile.json"]
        a.need(cpu["numerical_profile_sha256"] == result["numerical_profile_sha256"] == profile_sha, "ROLE_NUMERICAL_PROFILE_BINDING")
        records=[]
        for line in a.raw(role+".log").decode("utf-8",errors="replace").splitlines():
            if line.startswith("{"):
                row=json.loads(line)
                if row.get("role") == role and "event" in row:
                    records.append(row)
        index=Counter(n.canonical(row) for row in records)
        def event_check(row,label):
            a.identity(row,view,owned,label)
            a.need(index[n.canonical(row)] == 1, "ROLE_RAW_EVENT_MISSING_OR_DUPLICATE: "+label)
        for label,row in (("CPU ready",cpu),("finish ready",finish)):
            event_check(row,label)
        epoch=a.js("measure-go.json")["epoch_ns"]
        if role=="A":n.audit_A(a,view,result,profile,epoch,event_check)
        else:n.audit_training(a,view,result,profile,epoch,event_check)

        filename=reference_audit_filename or design.get("references",{}).get(role,{}).get("audit_file")
        a.need(filename in ("independent-native-audit-v1.json","independent-native-audit-v3.json"),"EXPLICIT_SAFE_REFERENCE_AUDIT_FILENAME_REQUIRED")
        if filename not in ("independent-native-audit-v1.json","independent-native-audit-v3.json"):
            raise ValueError("Reference audit_file must be an explicit approved basename")
        reference_report=ref.js(filename)
        a.need(n.is_sha(expected_reference_audit_sha256)
               and ref.inputs[filename] == expected_reference_audit_sha256, "REFERENCE_APPROVAL_HASH_CHANGED")
        expected_schema="e5-native-independent-audit-v3" if filename.endswith("v3.json") else "e5-native-independent-audit-v1"
        expected_checker=NATIVE_CHECKER_SHA if filename.endswith("v3.json") else NATIVE_V1_SHA
        a.need(reference_report.get("schema")==expected_schema and reference_report.get("status")=="PASS"
               and reference_report.get("reference_eligible") is True and reference_report.get("role")==role
               and reference_report.get("errors")==[] and reference_report.get("missing")==[]
               and reference_report.get("checker_sha256")==expected_checker, "REFERENCE_NOT_ELIGIBLE")
        for relative, expected_hash in reference_report["inputs_sha256"].items():
            a.need(sha_file(ref.path(relative)) == expected_hash, "REFERENCE_INPUT_CHANGED: "+relative)
        native_profile=ref.js(f"{role}/numerical-profile.json")
        native_result=ref.js(f"{role}/result.json")
        native_design=ref.js("design.json")
        a.need(design["script_sha256"]["worker"]==NEW_WORKER_SHA,"CANDIDATE_V3_WORKER_IDENTITY")
        if expected_checker==NATIVE_V1_SHA:
            a.need(role=="A" and native_design["script_sha256"]["worker"]==OLD_WORKER_SHA,"OLD_NATIVE_ALLOWED_ONLY_UNCHANGED_A")
            a.need(design["training"]["width"]==1024 and native_design["training"]["width"]==4096,"A_EQUIVALENCE_EXACT_WIDTH_COHORT_PAIR")
            binding=design["native_A_equivalence"]
            a.need(binding["file"]=="native-A-equivalence-gate.json","EXPLICIT_A_EQUIVALENCE_GATE_FILENAME")
            gate=a.js(binding["file"])
            a.need(a.inputs[binding["file"]]==binding["sha256"] and gate["schema"]=="e5-native-A-worker-equivalence-gate-v2"
                   and gate["status"]=="PASS" and gate["errors"]==[] and gate["role"]=="A"
                   and gate["candidate_worker_sha256"]==NEW_WORKER_SHA and gate["reference_worker_sha256"]==OLD_WORKER_SHA,"A_EQUIVALENCE_GATE_BINDING")
            old=ref.raw("scripts-snapshot/e5_app_worker.py");new=a.raw("scripts-snapshot/e5_app_worker_v3.py")
            a.need(n.digest(old)==OLD_WORKER_SHA and n.digest(new)==NEW_WORKER_SHA
                   and old.count(b"width not in (4096,6144,8192)")==1
                   and old.replace(b"width not in (4096,6144,8192)",b"width not in (1024,2048,4096,6144,8192)",1)==new,
                   "A_EXACT_SOLE_ADMISSION_LITERAL_CHANGE")
            selected=[row for row in gate["approved_references"] if row["repeat"]==design["repeat"] and row["arrival"]==design["A"]["arrival"]]
            a.need(len(selected)==1 and selected[0]["audit_file"]==filename and selected[0]["audit_sha256"]==expected_reference_audit_sha256
                   and selected[0]["numerical_profile_sha256"]==ref.inputs["A/numerical-profile.json"]
                   and native_design["A"]["arrival"]==design["A"]["arrival"],"EXACT_A_MODE_SEED_APPROVAL_EQUIVALENCE")
            a.details["old_A_reference_reuse"]="Only exact numerical truth under hash-bound sole width-admission-literal equivalence; old timing/memory are not current-cohort measurements"
        else:
            a.need(native_design["script_sha256"]["worker"]==NEW_WORKER_SHA,"NEW_NATIVE_WORKER_IDENTITY")
            if role!="A":a.need(native_design["training"]["width"]==design["training"]["width"],"NEW_TRAINING_NATIVE_WIDTH_IDENTITY")
        a.need(profile==native_profile, "ROLE_NUMERICAL_PROFILE_DIFFERS_FROM_NATIVE")
        a.need(design["seeds"][role] == native_profile["seed"] == result["seed"], "ROLE_NATIVE_SEED_MISMATCH")
        if role=="A":
            actual, expected = a.jl("A/requests.jsonl"), ref.jl("A/requests.jsonl")
            def numerical_request(row):
                return dict(request_id=row["request_id"],prompt_id=row["prompt_id"],input_token_ids=row["input_token_ids"],
                            generated_token_ids=row["generated_token_ids"],raw_logits_bytes=row["raw_logits_bytes"],
                            raw_logits_sha256=row["raw_logits_sha256"],
                            tokens=[{k:t[k] for k in ("token_index","token_id","dtype","shape","raw_offset","raw_bytes","full_logits_sha256")} for t in row["token_records"]])
            a.need([numerical_request(x) for x in actual] == [numerical_request(x) for x in expected], "A_ALL_TOKENS_AND_FULL_LOGITS_DIFFER_FROM_NATIVE")
            matched=dict(requests=48,tokens=768,full_logits_exact=True)
        else:
            actual,expected=a.jl(f"{role}/steps.jsonl"),ref.jl(f"{role}/steps.jsonl")
            fields=("step","samples","loss","batch_input_sha256","batch_target_sha256","batch_indices_sha256")
            a.need([{k:r[k] for k in fields} for r in actual] == [{k:r[k] for k in fields} for r in expected], "TRAINING_ALL_64_STEPS_DIFFER_FROM_NATIVE")
            phases=["initial","final"]+(["pre-epoch","post-release-before-compute"] if role=="B" else [])
            for phase in phases:
                a.need(checkpoint_value(a.js(f"{role}/{phase}.checkpoint.json")) == checkpoint_value(ref.js(f"{role}/{phase}.checkpoint.json")), "STATE_CHECKPOINT_DIFFERS_FROM_NATIVE: "+phase)
            for filename in ("eval-predictions.bin","eval-targets.bin","data-order.bin"):
                a.need(a.inputs.get(f"{role}/{filename}") == sha_file(ref.path(f"{role}/{filename}")), "RAW_ROLE_ARTIFACT_DIFFERS_FROM_NATIVE: "+filename)
            for key in ("initial_state_sha256","final_state_sha256","final_gradient_sha256","loss_sha256","test_accuracy","eval_predictions_sha256","eval_targets_sha256","data_order_sha256"):
                a.need(result[key] == native_result[key], "TRAINING_RESULT_DIFFERS_FROM_NATIVE: "+key)
            matched=dict(total_steps=64,checkpoint_phases=phases,full_state_manifest_exact=True,all_losses_and_batch_hashes_exact=True)
        a.details["exact_native_comparison"] = matched
    except (OSError,ValueError,KeyError,TypeError,IndexError,OverflowError,struct.error) as exc:
        a.errors.append("MISSING_OR_MALFORMED_ROLE_EVIDENCE: "+repr(exc))
    return dict(schema="e5-role-numerical-audit-v3",status="FAIL" if a.errors else "NOT_COVERED" if a.missing else "PASS",
                role=role,scope="NUMERICAL_ROLE_ONLY",errors=a.errors,missing=a.missing,details=a.details,
                inputs_sha256=a.inputs,reference_root=str(Path(reference_root)),reference_audit_sha256=expected_reference_audit_sha256,
                frozen_native_checker_sha256=NATIVE_CHECKER_SHA,checker_sha256=sha_file(__file__),
                protocol_resource_exit_or_restore_authorization=False,
                limitations=["Model tensor payloads are not separately saved; complete tensor/scalar digests are compared exactly",
                             "A role PASS alone does not establish three-client allocation, pause, migration, release or resource safety"])


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("root",type=Path);p.add_argument("--role",choices=("A","B","C"),required=True)
    p.add_argument("--reference-root",type=Path,required=True);p.add_argument("--reference-audit-sha256",required=True);p.add_argument("--reference-audit-file",choices=("independent-native-audit-v1.json","independent-native-audit-v3.json"));p.add_argument("--output",type=Path,required=True)
    args=p.parse_args();report=audit_role_numerics(args.root,args.role,args.reference_root,expected_reference_audit_sha256=args.reference_audit_sha256,reference_audit_filename=args.reference_audit_file)
    args.output.write_text(json.dumps(report,indent=2,ensure_ascii=False,allow_nan=False)+"\n")
    print(json.dumps({k:report[k] for k in ("status","role","scope","errors","missing")}))
    raise SystemExit(0 if report["status"]=="PASS" else 1)
