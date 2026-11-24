"""Reconcile the frozen 18 E5 cells and perform the required batch-end rehash.

Run only after all GPU/controller work has ended. This does not launch work,
recompute numerical comparisons, replace outcomes, or authorize new attempts.
The prior raw manifest and formal auditors' input sets are unioned by path;
each distinct payload is streamed once. Outputs are exclusively created.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import time

HERE=Path(__file__).resolve().parent
MANIFEST_SHA='5da9cf0eb9da24e721ddabd5daeb9c9997b81faa83ea73b3e6bed33ffa1ad79e'
LEAF_SHA='b0c20a6a3c037c0e36f499ca993bbfbf8b07b5487eb3fbc938b0ada622a751d2'
EXPECTED=[(1,'steady','wait'),(1,'steady','global'),(1,'steady','local'),
          (2,'burst','global'),(2,'burst','wait'),(2,'burst','local'),
          (3,'steady','local'),(3,'steady','wait'),(3,'steady','global'),
          (1,'burst','local'),(1,'burst','global'),(1,'burst','wait'),
          (2,'steady','global'),(2,'steady','local'),(2,'steady','wait'),
          (3,'burst','wait'),(3,'burst','local'),(3,'burst','global')]

def local(value):
    value=str(value)
    if os.name=='nt' and re.match(r'^/mnt/[a-z]/',value):value=value[5].upper()+':/'+value[7:]
    return Path(value).resolve()
def runtime(path):
    value=Path(path).resolve().as_posix()
    return '/mnt/'+value[0].lower()+value[2:] if re.match(r'^[A-Za-z]:/',value) else value
def is_sha(value):return isinstance(value,str) and re.fullmatch('[0-9a-f]{64}',value) is not None
def need(condition,message):
    if not condition:raise ValueError(message)
def identity(path):
    s=Path(path).stat();return s.st_size,s.st_mtime_ns,s.st_dev,s.st_ino
def canonical_json(value):return json.dumps(value,sort_keys=True,separators=(',',':')).encode()

class Inputs:
    """Keep one expected digest per absolute file and cache small metadata reads."""
    def __init__(self):self.expected={};self.cache={};self.errors=[];self.bytes_read=0
    def bind(self,path,digest=None,source='metadata',size=None):
        path=local(path);key=str(path)
        if digest is not None:need(is_sha(digest),'Invalid expected SHA: '+key)
        prior=self.expected.get(key)
        if prior:
            if digest is not None and prior['sha256'] is not None and digest!=prior['sha256']:
                raise ValueError('Contradictory frozen hashes for one file: '+key)
            if prior['sha256'] is None:prior['sha256']=digest
            if size is not None and prior['bytes'] not in (None,size):raise ValueError('Contradictory frozen file sizes: '+key)
            if prior['bytes'] is None:prior['bytes']=size
            if source not in prior['sources']:prior['sources'].append(source)
        else:self.expected[key]=dict(path=runtime(path),sha256=digest,bytes=size,sources=[source])
        return path
    def read_bytes(self,path,digest=None,source='metadata'):
        path=self.bind(path,digest,source);key=str(path)
        if key in self.cache:
            cached=self.cache[key];need(identity(path)==cached['identity'],'Metadata changed during reconciliation: '+key)
            if digest is not None:need(cached['sha256']==digest,'Frozen metadata SHA differs: '+key)
            return cached['raw']
        before=identity(path);need(before[0]<=16*1024**2,'Expected bounded metadata file: '+key)
        raw=path.read_bytes();after=identity(path);need(before==after,'Metadata changed during read: '+key)
        actual=hashlib.sha256(raw).hexdigest();self.bytes_read+=len(raw)
        if digest is not None:need(actual==digest,'Frozen metadata SHA differs: '+key)
        if self.expected[key]['sha256'] is None:self.expected[key]['sha256']=actual
        self.cache[key]=dict(raw=raw,sha256=actual,identity=after)
        return raw
    def read(self,path,digest=None,source='metadata'):
        return json.loads(self.read_bytes(path,digest,source).decode('utf-8-sig'))
    def bound(self,value,source='bound metadata'):
        return self.read(value['path'],value['sha256'],source)
    def report_inputs(self,root,report,source):
        root=local(root)
        for name,digest in report['inputs_sha256'].items():
            target=(root/name.replace('\\','/')).resolve()
            need(target.is_relative_to(root),'Audit input escapes its exact case root')
            self.bind(target,digest,source)
    def report_tree(self,root,report,source,preload_root=None):
        if 'inputs_sha256' in report:self.report_inputs(root,report,source)
        for name,child in report.get('gates',{}).items():
            if not isinstance(child,dict):continue
            if 'inputs_sha256' not in child and 'gates' not in child:continue
            child_root=preload_root if name=='preload' else root
            need(child_root is not None,'Independent preload gate needs its original preload root')
            self.report_tree(child_root,child,source+'/'+name)
    def verify_all(self):
        rows=[];started=time.monotonic()
        for number,(name,item) in enumerate(sorted(self.expected.items()),1):
            row=dict(item);path=Path(name)
            try:
                before=identity(path)
                need(item['bytes'] is None or before[0]==item['bytes'],'Frozen size differs')
                cached=self.cache.get(name)
                if cached:
                    need(before==cached['identity'],'Metadata changed after joining')
                    actual=cached['sha256'];row['read_mode']='already_hashed_metadata'
                else:
                    digest=hashlib.sha256()
                    with path.open('rb') as stream:
                        for chunk in iter(lambda:stream.read(1024**2),b''):digest.update(chunk);self.bytes_read+=len(chunk)
                    need(identity(path)==before,'File changed during final hash')
                    actual=digest.hexdigest();row['read_mode']='one_streaming_SHA256_pass'
                need(actual==item['sha256'],'Final SHA differs')
                row.update(status='PASS',actual_sha256=actual,actual_bytes=before[0])
            except Exception as exc:
                row.update(status='FAIL',error=type(exc).__name__+': '+str(exc));self.errors.append(dict(path=runtime(path),error=row['error']))
            rows.append(row)
            if number%500==0:print(json.dumps(dict(rehash_completed=number,rehash_total=len(self.expected))),flush=True)
        return dict(status='PASS' if not self.errors else 'FAIL',unique_files=len(rows),bytes_read=self.bytes_read,
                    elapsed_seconds=time.monotonic()-started,errors=self.errors,files=rows)

def inspect_case(case,manifest,leaf,raw_manifest_binding,inputs):
    cid=case['case_id'];root=local(case['mirror_root']);ledger=local(manifest['execution_ledger_root'])
    result=dict(case_id=cid,ordinal=case['ordinal'],repeat=case['repeat'],arrival=case['arrival'],strategy=case['strategy'],
                root=case['root'],mirror_root=case['mirror_root'],status='UNEXECUTED',attempted=False,errors=[],missing=[])
    claim_path=ledger/(cid+'.claim.json');receipt_path=ledger/(cid+'.result.json')
    exists=any(path.exists() for path in (root,claim_path,receipt_path));result['attempted']=exists
    completion=None;whole=None;startup=None
    try:
        launch_path=HERE/(Path(case['root']).name+'-launch-v1.json')
        if not exists and not launch_path.is_file():
            result['preparation_missing']=[runtime(launch_path)];return result
        launch=inputs.read(launch_path,source=cid+' external launch')
        need((launch['schema'],launch['phase'],launch['formal_case_id'])==('e5-explicit-launch-v1','formal',cid),'External launch identity differs')
        need((launch['case_name'],launch['arrival'],launch['strategy'],launch['repeat'])==(root.name,case['arrival'],case['strategy'],case['repeat']),'External launch substitutes a planned cell')
        need(launch['execution_ledger']=='e5-formal-execution-ledger-01','External launch ledger differs')
        for key,binding in launch['bindings'].items():
            target=(HERE/binding['file']).resolve();need(target.is_relative_to(HERE),'External launch binding escapes E5')
            inputs.bind(target,binding['sha256'],cid+' launch '+key)
        bindings=launch['bindings'];freeze_path=HERE/bindings['input_freeze']['file']
        if not exists and not freeze_path.is_file():
            result['preparation_missing']=[runtime(freeze_path)];return result
        freeze=inputs.read(freeze_path,bindings['input_freeze']['sha256'],cid+' external freeze')
        need(bindings['formal_manifest']['sha256']==MANIFEST_SHA and bindings['formal_gates']['sha256']==LEAF_SHA,'Launch manifest/leaf differs')
        need((freeze['formal_manifest_sha256'],freeze['formal_gates_sha256'],freeze['formal_case_id'],freeze['formal_raw_adapter_sha256'])==
             (MANIFEST_SHA,LEAF_SHA,cid,leaf['raw_validation_receipt']['checker_sha256']),'External freeze formal bindings differ')
        need(freeze['profile_sha256']==case['profile_sha256'] and freeze['script_sha256']==leaf['identity']['script_sha256'],'External freeze implementation/profile differs')
        need(freeze['preload_gate_sha256']==leaf['profiles'][case['arrival']]['cpu_preload']['sha256'],'External preload gate differs')
        result['external_input_freeze_sha256']=bindings['input_freeze']['sha256']
        if not exists:return result
        for path in (claim_path,receipt_path,root/'completion.json',root/'design.json',root/'independent-cohort-audit-v10.json',root/'independent-startup-audit-v7.json'):
            if not path.is_file():result['missing'].append(runtime(path))
        if (root/'completion.json').exists():completion=inputs.read(root/'completion.json',source=cid+' completion')
        if (root/'independent-cohort-audit-v10.json').exists():
            whole=inputs.read(root/'independent-cohort-audit-v10.json',source=cid+' whole audit')
            need(whole['checker_sha256']==manifest['external_bindings']['components']['whole_case_checker']['sha256'],'Whole checker differs')
            inputs.report_tree(root,whole,cid+' whole raw inputs',(HERE/bindings['preload_gate']['file']).parent)
        if (root/'independent-startup-audit-v7.json').exists():
            startup=inputs.read(root/'independent-startup-audit-v7.json',source=cid+' startup audit')
            need(startup['checker_sha256']==manifest['external_bindings']['components']['startup_checker']['sha256'],'Startup checker differs')
            inputs.report_inputs(root,startup,cid+' startup raw inputs')
        claim=inputs.read(claim_path,source=cid+' permanent claim') if claim_path.exists() else None
        receipt=inputs.read(receipt_path,source=cid+' immutable result') if receipt_path.exists() else None
        if claim:
            need(claim['schema']=='e5-formal-attempt-claim-v1' and claim['claim_never_deleted'] is True and claim['case']==case,'Permanent claim substitutes planned case')
            need(claim['manifest_sha256']==MANIFEST_SHA and claim['gates_sha256']==LEAF_SHA and claim['input_freeze_sha256']==bindings['input_freeze']['sha256'],'Permanent claim external hashes differ')
            need(claim['ledger_root']==manifest['execution_ledger_root'] and claim['profile_sha256']==case['profile_sha256'],'Permanent claim ledger/profile differs')
            need(claim['audit']['batch_end_full_raw_rehash_required'] is True and claim['audit']['raw_inputs_manifest']==raw_manifest_binding,'Claim raw-rehash obligation differs')
            args=claim['argv'];need(len(args)%2==1 and len(args[1::2])==len(set(args[1::2])),'Claim command has duplicate/malformed options')
            opts=dict(zip(args[1::2],args[2::2]))
            need(opts['--root']==case['root'] and opts['--formal-case-id']==cid and opts['--phase']=='formal' and opts['--strategy']==case['strategy'] and opts['--arrival']==case['arrival'] and opts['--repeat']==str(case['repeat']),'Claim argv differs from original cell')
        if receipt:
            need(receipt['schema']=='e5-formal-attempt-result-v1' and receipt['case_id']==cid and receipt['manifest_sha256']==MANIFEST_SHA and receipt['input_freeze_sha256']==bindings['input_freeze']['sha256'],'Result receipt external identity differs')
            need(receipt['claim']['case_id']==cid and local(receipt['claim']['path'])==claim_path,'Result receipt references another claim')
            inputs.bind(claim_path,receipt['claim']['sha256'],cid+' result claim binding')
            need(receipt['completion_path']==case['root']+'/completion.json','Result receipt points to another physical completion')
            inputs.bind(root/'completion.json',receipt['completion_sha256'],cid+' result completion binding')
            if completion:need(receipt['execution_status']==completion['status'],'Result execution status differs from completion')
        if (root/'design.json').exists():
            design=inputs.read(root/'design.json',source=cid+' design')
            need(design['phase']=='formal' and design['formal_cases']==1 and design['case_id']==cid and design['formal_case_id']==cid,'Executed design is not original formal cell')
            need(design['seeds']==case['seeds'] and design['repeat']==case['repeat'] and design['A']['arrival']==case['arrival'] and design['strategy']==case['strategy'],'Executed seed/order/arrival differs')
            need(design['input_freeze_sha256']==bindings['input_freeze']['sha256'] and design['formal_manifest_sha256']==MANIFEST_SHA and design['formal_gates_sha256']==LEAF_SHA,'Executed design external hashes differ')
            need(design['script_sha256']==leaf['identity']['script_sha256'] and design['profile_sha256']==case['profile_sha256'],'Executed runtime/profile changed')
            if claim:need(design['session_id']==claim['session_id'],'Executed session differs from permanent claim')
        outer_path=HERE/(root.name+'-outer-launch-v1.jsonl')
        if outer_path.exists():
            rows=[json.loads(line) for line in inputs.read_bytes(outer_path,source=cid+' outer launch history').decode('utf-8-sig').splitlines() if line.strip()]
            calls=[row for row in rows if row.get('launch_called') is True]
            need(len(calls)==1,'More than one or no controller launch for attempted original cell')
        else:result['missing'].append(runtime(outer_path))
    except Exception as exc:result['errors'].append(type(exc).__name__+': '+str(exc))
    if completion:result['execution_status']=completion.get('status')
    if whole:result.update(whole_status=whole.get('status'),formal_eligible=whole.get('formal_eligible'),scene_missing=whole.get('scene_missing'))
    if startup:result['startup_status']=startup.get('status')
    known_failure=(completion and (completion.get('status')=='FAIL' or completion.get('resource_status')=='FAIL' or completion.get('cleanup',{}).get('status')=='FAIL')) or (whole and whole.get('status')=='FAIL') or (startup and startup.get('status')=='FAIL')
    if result['errors'] or known_failure:result['status']='FAIL'
    elif result['missing']:result['status']='INCOMPLETE_EVIDENCE'
    elif whole and whole.get('status')=='NOT_COVERED':result['status']='NOT_COVERED'
    elif (completion and completion.get('status')=='PASS_EXECUTION_PENDING_INDEPENDENT_COHORT_AUDIT' and whole and whole.get('status')=='PASS'
          and whole.get('phase')=='formal' and whole.get('formal_eligible') is True and not whole.get('errors') and not whole.get('missing') and not whole.get('scene_missing')
          and startup and startup.get('status')=='PASS' and not startup.get('errors') and not startup.get('missing')):result['status']='PASS'
    else:result['status']='INCOMPLETE_EVIDENCE'
    return result

def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--output-dir',type=Path,required=True)
    args=parser.parse_args();output=args.output_dir.resolve();need(not output.exists(),'Existing reconciliation is preserved')
    inputs=Inputs();manifest=inputs.read(HERE/'e5-formal-manifest-v1.json',MANIFEST_SHA,'frozen original18 manifest')
    need(manifest['schema']=='e5-formal-batch-v1' and manifest['status']=='FROZEN_FORMAL_INPUTS' and manifest['formal_launch_authorized'] is True,'Authorized original manifest required')
    cases=manifest['cases'];need(len(cases)==18 and [(c['repeat'],c['arrival'],c['strategy']) for c in cases]==EXPECTED,'Original18 denominator/order differs')
    for ordinal,(case,(r,a,s)) in enumerate(zip(cases,EXPECTED),1):
        need(case['ordinal']==ordinal and case['case_id']==f'e5-formal-r{r}-{a}-{s}' and case['root']==f'/home/biubiu/nixie-experiments/e5-cohort-formal-r{r}-{a}-{s}-01' and case['seeds']==dict(A=19+r,B=19+r,C=119+r),'Original cell identity/seed/root differs')
    need(manifest['outcome_policy']['denominator']==18 and manifest['outcome_policy']['automatic_retries_allowed'] is False and manifest['outcome_policy']['replacements_allowed'] is False,'Original no-replacement policy differs')
    leaf=inputs.bound(manifest['external_bindings']['preformal_gates'],'frozen actual leaf')
    need(manifest['external_bindings']['preformal_gates']['sha256']==LEAF_SHA and leaf['status']=='PASS' and leaf['raw_rehash_policy']=='once_before_gate_freeze_and_full_batch_end','Required final raw rehash policy or leaf differs')
    receipt=inputs.bound(leaf['raw_validation_receipt'],'preformal complete raw receipt')
    need(receipt['status']=='PASS' and receipt['expected_pilots']==receipt['verified_pilots']==6 and receipt['formal_budget_eligible'] is True,'Complete real six-pilot raw receipt required')
    raw_binding=receipt['raw_inputs_manifest']
    raw=inputs.bound(raw_binding,'required batch-end raw manifest')
    need(raw['status']=='COMPLETE' and len(raw['inputs'])==raw_binding['count'],'Required prior raw manifest count differs')
    for row in raw['inputs']:inputs.bind(row['path'],row['sha256'],'prior frozen raw evidence',row['bytes'])
    for name,binding in manifest['external_bindings']['components'].items():inputs.bind(binding['path'],binding['sha256'],'frozen component '+name)
    prior=[]
    for row in leaf['prior_batches_preserved']:
        previous=inputs.bound(row['outcome'],'preserved '+row['batch_id']);prior.append(dict(binding=row,outcome=previous))
    results=[inspect_case(case,manifest,leaf,raw_binding,inputs) for case in cases]
    expected_claims={case['case_id']+'.claim.json' for case in cases};expected_results={case['case_id']+'.result.json' for case in cases}
    ledger=local(manifest['execution_ledger_root']);unexpected=[]
    if ledger.exists():
        unexpected=[runtime(path) for path in ledger.iterdir() if path.name.endswith('.claim.json') and path.name not in expected_claims or path.name.endswith('.result.json') and path.name not in expected_results]
    expected_roots={Path(case['root']).name for case in cases}
    unexpected.extend(runtime(path) for path in HERE.glob('e5-cohort-formal-*') if path.is_dir() and path.name not in expected_roots)
    verification=inputs.verify_all();counts=Counter(row['status'] for row in results)
    status='PASS' if counts['PASS']==18 and verification['status']=='PASS' and not unexpected else 'FAIL' if counts['FAIL'] or verification['status']=='FAIL' or unexpected else 'INCOMPLETE'
    report=dict(schema='e5-original18-reconciliation-v1',status=status,created_utc=datetime.now(timezone.utc).isoformat(),planned=18,
        attempted=sum(row['attempted'] for row in results),counts={name:counts[name] for name in ('PASS','FAIL','NOT_COVERED','INCOMPLETE_EVIDENCE','UNEXECUTED')},
        manifest_sha256=MANIFEST_SHA,leaf_sha256=LEAF_SHA,cases=results,unexpected_attempt_evidence=unexpected,prior_batches_preserved=prior,
        final_raw_integrity=dict(status=verification['status'],prior_manifest=raw_binding,unique_union_files=verification['unique_files'],bytes_read=verification['bytes_read'],errors=verification['errors']),
        methodology='Left join immutable claims/results and independent reports to every original formal cell. One deduplicated streaming integrity pass over the required prior raw manifest and formal audit inputs; no workload or numerical/interval replay.',
        formal_acceptance='18/18 only if all original cases PASS and all final integrity bindings match',new_execution_authorized=False,
        checker_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    output.mkdir(parents=False,exist_ok=False)
    for name,value in (('raw-integrity.json',verification),('reconciliation.json',report)):
        with (output/name).open('x',encoding='utf-8') as stream:json.dump(value,stream,indent=2);stream.write('\n')
    print(json.dumps(dict(status=status,planned=18,attempted=report['attempted'],counts=report['counts'],raw_integrity=verification['status'],output=str(output))),flush=True)
    return 0 if status=='PASS' else 1
if __name__=='__main__':raise SystemExit(main())
