"""Meaningful raw comparator negatives on isolated hardlink fixtures.

Original Native artifacts are never written. Every changed fixture path is
unlinked before its replacement is written. Large unmodified files are linked,
and all input hashes are checked again after the tests. CPU only.
"""
import copy
import json
import os
from pathlib import Path
import struct
import tempfile

import e5_role_audit as checker

BASE=Path(__file__).resolve().parent
NATIVE={"A":BASE/"e5-native-a-w4096-r1-steady-01","B":BASE/"e5-native-b-w4096-r1-01","C":BASE/"e5-native-c-w4096-r1-01"}


def load(path): return json.loads(path.read_text())


def replace(path, value):
    # No in-place writes through a hardlink: remove this fixture name first.
    resolved=path.resolve()
    if not resolved.is_relative_to(BASE/"cpu-role-fixtures"):
        raise RuntimeError("Refuse to replace a file outside the fixture directory")
    if path.exists():path.unlink()
    if isinstance(value,bytes):path.write_bytes(value)
    else:path.write_text(json.dumps(value)+"\n")


def replace_lines(path, rows):replace(path,("".join(json.dumps(x)+"\n" for x in rows)).encode())


def lines(path):return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


def replace_event(root,role,old,new):
    path=root/(role+".log");out=[];count=0
    for line in path.read_text().splitlines():
        if line.startswith("{") and json.loads(line)==old:
            out.append(json.dumps(new));count+=1
        else:out.append(line)
    if count!=1:raise RuntimeError("Expected one matching original worker event")
    replace(path,("\n".join(out)+"\n").encode())


def link_tree(source,target):
    for path in source.rglob("*"):
        relative=path.relative_to(source);dest=target/relative
        if path.is_dir():dest.mkdir(exist_ok=True)
        elif path.is_file():dest.parent.mkdir(parents=True,exist_ok=True);os.link(path,dest)


def changed_loss(root):
    path=root/"B/steps.jsonl";rows=lines(path);old=copy.deepcopy(rows[10]);rows[10]["loss"]+=.125
    replace_lines(path,rows);replace_event(root,"B",old,rows[10])
    losses=load(root/"B/losses.json");losses[10]=rows[10]["loss"];replace(root/"B/losses.json",losses)
    loss_sha=checker.hashlib.sha256(json.dumps(losses).encode()).hexdigest()
    for filename in ("computation-result.json","result.json"):
        value=load(root/"B"/filename);value["loss_sha256"]=loss_sha;replace(root/"B"/filename,value)
    finish=load(root/"B/finish-ready.json");old=copy.deepcopy(finish);finish["result"]["loss_sha256"]=loss_sha
    replace(root/"B/finish-ready.json",finish);replace_event(root,"B",old,finish)


def changed_checkpoint(root):
    path=root/"B/final.checkpoint.json";row=load(path);old=copy.deepcopy(row)
    row["tensors"][0]["sha256"]="0"*64
    replace(path,row);replace_event(root,"B",old,row)


def changed_target(root):
    path=root/"C/eval-targets.bin";raw=bytearray(path.read_bytes());value=struct.unpack_from("<q",raw)[0]
    struct.pack_into("<q",raw,0,(value+1)%10);replace(path,bytes(raw))


def missing_record(root):
    path=root/"B/steps.jsonl";rows=lines(path);replace_lines(path,rows[:-1])


def changed_logit(root):
    path=root/"A/request-0000.json";row=load(path);old_row=copy.deepcopy(row)
    token=row["token_records"][0];old_token=copy.deepcopy(token)
    raw_path=root/row["raw_logits_file"];raw=bytearray(raw_path.read_bytes())
    changed_token=(token["token_id"]+1)%token["shape"][-1]
    struct.pack_into("<f",raw,token["raw_offset"]+4*changed_token,1e20)
    token["token_id"]=changed_token
    token["full_logits_sha256"]=checker.hashlib.sha256(raw[token["raw_offset"]:token["raw_offset"]+token["raw_bytes"]]).hexdigest()
    row["generated_token_ids"][0]=changed_token;row["raw_logits_sha256"]=checker.hashlib.sha256(raw).hexdigest()
    replace(raw_path,bytes(raw));replace(path,row)
    rows=lines(root/"A/requests.jsonl");rows[0]=row;replace_lines(root/"A/requests.jsonl",rows)
    replace_event(root,"A",old_token,token);replace_event(root,"A",old_row,row)


def run():
    base=BASE/"cpu-role-fixtures";base.mkdir(exist_ok=True)
    receipts=[]
    # One exact full A pass, rather than repeated large fixture generation.
    ref=NATIVE["A"];approval=checker.sha_file(ref/"independent-native-audit-v1.json")
    report=checker.audit_role_numerics(ref,"A",ref,expected_reference_audit_sha256=approval)
    receipts.append(dict(test="A exact Native self-compatibility",status="PASS" if report["status"]=="PASS" else "FAIL",errors=report["errors"]))
    cases=[("wrong Native approval hash","B",None,"REFERENCE_APPROVAL_HASH_CHANGED"),
           ("tampered full state checkpoint","B",changed_checkpoint,"STATE_CHECKPOINT_DIFFERS_FROM_NATIVE: final"),
           ("coherently changed training loss","B",changed_loss,"TRAINING_ALL_64_STEPS_DIFFER_FROM_NATIVE"),
           ("tampered raw evaluation target","C",changed_target,"RAW_ROLE_ARTIFACT_DIFFERS_FROM_NATIVE: eval-targets.bin"),
           ("missing training step record","B",missing_record,"TRAINING_64_TOTAL_STEP_DENOMINATOR"),
           ("coherently changed logit and greedy token","A",changed_logit,"A_ALL_TOKENS_AND_FULL_LOGITS_DIFFER_FROM_NATIVE")]
    for label,role,mutate,expected in cases:
        with tempfile.TemporaryDirectory(prefix="role-audit-",dir=base) as name:
            target=Path(name).resolve()
            if target.parent!=base.resolve():raise RuntimeError("Unexpected fixture cleanup target")
            source=NATIVE[role];link_tree(source,target)
            approval=checker.sha_file(source/"independent-native-audit-v1.json")
            if mutate:mutate(target)
            else:approval="0"*64
            report=checker.audit_role_numerics(target,role,source,expected_reference_audit_sha256=approval)
            ok=report["status"]=="FAIL" and expected in report["errors"]
            receipts.append(dict(test=label,status="PASS" if ok else "FAIL",expected_rejection=expected,errors=report["errors"]))
    integrity=[]
    for role,source in NATIVE.items():
        report=load(source/"independent-native-audit-v1.json")
        changed=[name for name,expected in report["inputs_sha256"].items() if checker.sha_file(source/name)!=expected]
        integrity.append(dict(role=role,status="PASS" if not changed else "FAIL",changed=changed))
    result=dict(schema="e5-role-comparator-negative-audit-v1",status="PASS" if all(x["status"]=="PASS" for x in receipts+integrity) else "FAIL",
                tests=receipts,original_reference_integrity=integrity,role_checker_sha256=checker.sha_file(checker.__file__),
                frozen_native_checker_sha256=checker.NATIVE_CHECKER_SHA,GPU_or_WSL_executed=False,
                fixture_method="Read-only hardlinks, unlink-before-replace for altered candidate artifacts, bounded temporary directories cleaned")
    (BASE/"e5-role-comparator-negative-audit.json").write_text(json.dumps(result,indent=2)+"\n")
    print(json.dumps(result,indent=2));return result["status"]=="PASS"


if __name__=="__main__":raise SystemExit(0 if run() else 1)
