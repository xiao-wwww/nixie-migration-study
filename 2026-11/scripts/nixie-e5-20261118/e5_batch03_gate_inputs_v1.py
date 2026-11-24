"""Bind six completed batch03 pilots, or freeze their independently replayed leaf.

No workloads or GPU operations. Never replaces a pilot or changes parameters.
Preparing a spec requires all six whole/startup reports to PASS. Leaf creation
additionally requires the frozen raw adapter's full six-pilot replay to PASS.
"""
import argparse, copy, hashlib, importlib.util, json, os, re, sys
from pathlib import Path
HERE=Path(__file__).resolve().parent
PLAN='e5-final6-pilot-batch03-plan-v1.json'
PLAN_SHA='3b389ae9e5569dcf97fd5cd4a909a79680c25deaf949880b73d1d8b3fd522276'
RAW='e5_preformal_raw_audit_v5.py'
RAW_SHA='e7bb45cc0effe5162d480b7ce12e295016bc8f54f00d4a55463d4e3ee6622012'
BUILDER='e5_formal_manifest_builder_v2g.py'
BUILDER_SHA='de3f3abd3ce8084558d3874c81cbd7399bcacd3a42c65a5c61bfe0204a8bdf06'
WHOLE_SHA='cf40e49094f97ba9a19126dfe2a50de721f7e4db04f39dc2223799eae06dd676'
STARTUP_SHA='f2e55f3d44044ba4bb974b36d7ab0a4d6a67d48c5d6e865d137cc5e02a6dcc2e'
AMENDMENT='e5-final6-audit-amendment-v1.json'
AMENDMENT_SHA='e80b1ee32398a369985060ae041802966aec65e2fbb830fd805cf22ea648fa47'

def need(ok,message):
    if not ok:raise ValueError(message)
def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda:f.read(1024**2),b''):h.update(chunk)
    return h.hexdigest()
def js(path):return json.loads(Path(path).read_text(encoding='utf-8-sig'))
def local(path):
    return Path(str(path)[5].upper()+':/'+str(path)[7:]) if os.name=='nt' and re.match(r'^/mnt/[a-z]/',str(path)) else Path(path)
def runtime(path):
    value=Path(path).resolve().as_posix()
    return '/mnt/'+value[0].lower()+value[2:] if re.match(r'^[A-Za-z]:/',value) else value
def binding(path):return dict(path=runtime(path),sha256=sha(path))
def save_new(path,value):
    with Path(path).open('x',encoding='utf-8') as f:json.dump(value,f,indent=2);f.write('\n')
def persist_embedded(path,value):
    if path.exists():need(js(path)==value,'A prior extracted independent report differs')
    else:save_new(path,value)
    return dict(file=path.name,sha256=sha(path))
def module(name,digest):
    p=HERE/name;need(sha(p)==digest,'Frozen implementation changed: '+name)
    s=importlib.util.spec_from_file_location('batch03_'+p.stem,p);v=importlib.util.module_from_spec(s);sys.modules[s.name]=v;s.loader.exec_module(v);return v
def pass_report(path,checker):
    report=js(path)
    need(report['status']=='PASS' and report['checker_sha256']==checker and not report['errors'] and not report['missing'],'Required independent report is not PASS: '+str(path))
    return report

def prepare_spec(output):
    need(not Path(output).exists(),'Previous spec preserved')
    need(sha(HERE/PLAN)==PLAN_SHA and sha(HERE/AMENDMENT)==AMENDMENT_SHA,'Frozen plan/amendment changed')
    plan=js(HERE/PLAN);r=plan['runtime_identity']
    need(plan['batch_id']=='batch03' and len(plan['cases'])==6,'Exact original batch03 plan required')
    identity=dict(controller_sha256=r['script_sha256']['controller'],worker_sha256=r['script_sha256']['worker'],script_sha256=r['script_sha256'],
        build_manifest_sha256=r['build_manifest_sha256'],source_manifest_sha256=r['source_manifest_sha256'],binary_sha256=r['binary_sha256'])
    profiles={a:binding(HERE/f'e5-candidate-profile-{a}-v1.json') for a in ('steady','burst')}
    preloads={}
    for a in profiles:
        p=HERE/f'e5-cohort-cpu-preload-v5-{a}-01'
        gate=js(p/'cpu-preload-gate.json')
        need(gate['status']=='PASS','Original CPU preload gate is not PASS')
        preloads[a]=dict(mirror_root=runtime(p),gate_sha256=sha(p/'cpu-preload-gate.json'),input_freeze_sha256=gate['input_freeze_sha256'])
    rows=[]
    for cell in plan['cases']:
        row={k:cell[k] for k in ('case_id','execution_case_id','batch_id','repeat','arrival','strategy','root')}
        root=HERE/Path(cell['root']).name;design=js(root/'design.json')
        whole_path=root/'independent-cohort-audit-v10.json';whole=pass_report(whole_path,WHOLE_SHA)
        need(whole['phase']=='pilot' and whole['safety_and_numerics_passed'] is True and not whole['scene_missing']
             and whole['observations']['scenario']['status']=='COVERED','A scene miss or incomplete workload cannot be bound')
        start=root/'independent-startup-audit-v7.json';pass_report(start,STARTUP_SHA)
        row.update(mirror_root=runtime(root),input_freeze_sha256=design['input_freeze_sha256'],
            preload_mirror_root=preloads[row['arrival']]['mirror_root'],whole_report=dict(file=whole_path.name,sha256=sha(whole_path)),
            startup_report=dict(file=start.name,sha256=sha(start)),
            protocol_report=persist_embedded(root/'independent-protocol-audit-v3.json',whole['gates']['protocol']),
            restore_report=persist_embedded(root/'independent-restore-schedule-audit-v2.json',whole['gates']['restore_schedule']))
        waits=sorted(HERE.glob(root.name+'-host-wait-*.jsonl'))
        need(bool(waits),'External host waiting evidence missing')
        row['host_admission']=dict(launch=binding(HERE/(root.name+'-launch-v1.json')),
            outer_launch=binding(HERE/(root.name+'-outer-launch-v1.jsonl')),wait_attempts=[binding(p) for p in waits])
        rows.append(row)
    spec=dict(schema='e5-preformal-raw-input-v5',status='FROZEN_ORIGINAL_PILOT_EVIDENCE_BINDINGS',formal_launch_authorized=False,batch_id='batch03',
        prior_batches_preserved=plan['prior_batches_preserved'],external_host_admission_policy=plan['external_host_admission_policy'],
        pilot_plan=binding(HERE/PLAN),audit_amendment=binding(HERE/AMENDMENT),identity=identity,profiles=profiles,
        selection=binding(HERE/'budget-selection-w1024-v1.json'),positive_control=binding(HERE/'nvml-process-namespace-positive-control-v1.json'),
        build_snapshot_root=runtime(HERE/'build-e5-01'),preloads=preloads,pilots=rows,creator_sha256=sha(__file__))
    save_new(output,spec);return binding(output)

def freeze_leaf(spec_path,receipt_path,output):
    need(not Path(output).exists(),'Previous leaf preserved')
    raw=module(RAW,RAW_SHA);builder=module(BUILDER,BUILDER_SHA)
    spec=js(spec_path);receipt=pass_report(receipt_path,RAW_SHA)
    need(receipt['schema']=='e5-preformal-raw-validation-v1' and receipt['formal_budget_eligible'] is True
         and receipt['expected_pilots']==receipt['verified_pilots']==6 and receipt['spec_sha256']==sha(spec_path), 'Complete exact-spec raw replay required')
    need(receipt['pilot_plan']==spec['pilot_plan']==binding(HERE/PLAN) and receipt['batch_id']=='batch03','Raw receipt differs from original batch03')
    need(receipt['identity']==spec['identity'] and receipt['profile_sha256']==raw.PROFILES,'Runtime/profile identity differs')
    need(sha(local(receipt['raw_inputs_manifest']['path']))==receipt['raw_inputs_manifest']['sha256'],'Raw inputs manifest changed')
    profiles={};loaded={}
    for a,original in spec['profiles'].items():
        loaded[a]=js(local(original['path']));need(sha(local(original['path']))==original['sha256'],'Profile changed')
        profiles[a]=dict(original,**receipt['preload_bindings'][a],reference_audits_by_repeat={str(i):builder.references(loaded[a],i,a) for i in (1,2,3)})
    rows=[]
    for original,proved in zip(spec['pilots'],receipt['pilot_bindings']):
        need(all(original[k]==proved[k] for k in ('case_id','execution_case_id','batch_id','repeat','arrival','strategy','root')),'Pilot attempt identity changed')
        path=local(original['mirror_root'])/original['whole_report']['file']
        need(sha(path)==original['whole_report']['sha256']==proved['whole_report_sha256'],'Pilot whole report changed')
        row={k:proved[k] for k in ('case_id','execution_case_id','batch_id','repeat','arrival','strategy','root')}
        row.update(binding(path),status='PASS',checker_sha256=WHOLE_SHA);rows.append(row)
    receipt_binding=dict(binding(receipt_path),status='PASS',checker_sha256=RAW_SHA)
    leaf=dict(schema='e5-preformal-gates-v1',status='PASS',formal_launch_authorized=False,batch_id='batch03',pilot_plan=binding(HERE/PLAN),
        prior_batches_preserved=receipt['prior_batches_preserved'],external_host_admission_policy=receipt['external_host_admission_policy'],host_admission_bindings=receipt['host_admission_bindings'],
        identity=receipt['identity'],profiles=profiles,pilot_bindings=receipt['pilot_bindings'],selection_sha256=receipt['selection_sha256'],budget_summary=receipt['budget_summary'],
        raw_rehash_policy='once_before_gate_freeze_and_full_batch_end',raw_validation_receipt=receipt_binding,
        budget=dict(receipt_binding,scope='All six raw budget rows and fixed margin arithmetic'),
        startup_order=dict(receipt_binding,scope='Fresh independent startup replay of all six original pilots'),
        correctness_pilots=rows,scene_pilots=copy.deepcopy(rows),creator_sha256=sha(__file__))
    # Check joins and budget admission with actual metadata before writing a PASS.
    builder.validate_leaf_receipt_join(leaf,receipt,WHOLE_SHA)
    builder.validate_pilot_report_join(rows,leaf['scene_pilots'],receipt['pilot_bindings'],WHOLE_SHA)
    builder.no_manifest_cycle(leaf)
    builder.validate_batch03_join(leaf,receipt)
    for value in profiles.values():builder.validate_preload_binding(value,receipt['identity'],WHOLE_SHA)
    for value in rows:builder.validate_evidence_binding(value)
    builder.validate_evidence_binding(receipt_binding)
    # Reuse the actual frozen runtime's bounded budget/receipt admission on
    # equivalent local paths; this never authorizes or launches a GPU case.
    formal=module('e5_formal_admission_v1.py',receipt['identity']['script_sha256']['formal_admission'])
    local_gate=copy.deepcopy(leaf);local_gate['raw_validation_receipt']['path']=str(Path(receipt_path).resolve())
    formal.verify_prior_raw_validation(dict(external_bindings=dict(raw_validation_checker_sha256=RAW_SHA,
        components=dict(whole_case_checker=dict(sha256=WHOLE_SHA)))),local_gate,
        dict(formal_raw_adapter_sha256=RAW_SHA),loaded)
    save_new(output,leaf)
    return binding(output)

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='mode',required=True)
    s=sub.add_parser('prepare-spec');s.add_argument('--output',required=True)
    s=sub.add_parser('freeze-leaf');s.add_argument('--spec',required=True);s.add_argument('--receipt',required=True);s.add_argument('--output',required=True)
    a=p.parse_args();result=prepare_spec(a.output) if a.mode=='prepare-spec' else freeze_leaf(a.spec,a.receipt,a.output)
    print(json.dumps(result))
