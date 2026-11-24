"""CPU-only evidence-directory index. Never alters raw results or pools cohorts.

Selections are explicit design mappings or fixed conventional report filenames,
never the newest/best PASS. All alternative validation reports remain indexed.
"""
import argparse,csv,hashlib,json,os
from collections import Counter,defaultdict
from pathlib import Path

CONVENTIONAL = {'capacity-runs':'independent-capacity-validation.json',
                'mixed-capacity-runs':'independent-mixed-validation.json',
                'cache-capacity-runs':'independent-cache-capacity-validation.json'}
SKIP = {'target','.git','__pycache__','tools','reference','scripts','scripts-history','scripts-snapshot','source-final'}
SOURCE_NAMES = ['results.json','result.json','outcome.json','completion.json','preflight-refusal.json']
FIELDS = ['family','purpose','record_level','root_run_relative_path','run_id','relative_path','source_result','source_status',
          'source_exit_codes_json','selected_report','selected_report_status','selection_reason',
          'all_validation_reports_json','build_identity_sha256','worker_sha256','llm_worker_sha256',
          'monitor_cohort','monitor_provider','monitor_identity_sha256',
          'other_identity_hashes_json','metadata_sha256','source_result_sha256','policy','backend',
          'width','steps','seed','read_errors_json']


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def selections(designs):
    selected={}
    for design in designs:
        data=read(design)
        for group in data.get('groups',[]):
            for run in group.get('runs',[]):
                identity=run['run_id']; filename=run.get('validation')
                if not filename:continue
                if Path(filename).name!=filename:raise ValueError('selection must name one report within its run')
                if identity in selected and selected[identity]['file']!=filename:raise ValueError('conflicting explicit report selection '+identity)
                selected[identity]=dict(file=filename,design=str(design),group=group.get('name'),role=group.get('role'))
    return selected


def classify(family,folder,meta):
    if family=='capacity-runs':
        policy=meta.get('policy','')
        if 'gate' in policy or 'gate' in folder.name:return 'safety_correctness_gate'
        if 'tun' in policy or 'tun' in folder.name:return 'tuning'
        if meta.get('jobs')==1:return 'solo_calibration_or_screening'
        return 'capacity_characterization'
    return {'mixed-capacity-runs':'foreground_background_characterization',
            'cache-capacity-runs':'application_cooperative_serial_compute_control',
            'real-app-runs':'application_correctness_or_exit_diagnostic',
            'cupti-runs':'profiling_diagnostic','overlap-runs':'instrumented_device_diagnostic',
            'mps-runs':'platform_probe','baseline-original':'original_baseline_build_probe',
            'builds':'build_or_cpu_validation'}.get(family,'diagnostic_or_cpu_artifact')


def hashes(value,prefix=''):
    found={}
    if isinstance(value,dict):
        for key,child in value.items():
            label=prefix+'.'+key if prefix else key
            if isinstance(child,str) and len(child)==64 and all(c in '0123456789abcdef' for c in child.lower()) and ('sha' in key.lower() or 'hash' in key.lower()):found[label]=child
            elif isinstance(child,(dict,list)):found.update(hashes(child,label))
    elif isinstance(value,list):
        for index,child in enumerate(value):found.update(hashes(child,prefix+f'[{index}]'))
    return found


def inventory(root,selected=None):
    root=Path(root); selected=selected or {}; folders=set()
    for location,dirs,files in os.walk(root):
        dirs[:]=[name for name in dirs if name not in SKIP and not name.startswith('source-')]
        folder=Path(location)
        if any(name in files for name in SOURCE_NAMES):folders.add(folder)
        if 'summary.json' in files and folder.parent.name=='three-job-capacity-series':folders.add(folder)
    # Failed early launch directories must remain visible even without results.
    for family in root.iterdir():
        if family.is_dir() and family.name.endswith('-runs'):
            folders.update(p for p in family.iterdir() if p.is_dir())
    rows=[]
    for folder in sorted(folders):
        relative=folder.relative_to(root);family=relative.parts[0] if relative.parts else 'root';errors=[]
        meta={};result={};source=None
        metadata=folder/'metadata.json'
        if metadata.exists():
            try:meta=read(metadata)
            except Exception as error:errors.append('metadata: '+repr(error))
        names=SOURCE_NAMES+(['summary.json'] if folder.parent.name=='three-job-capacity-series' else [])
        candidates=[folder/name for name in names if (folder/name).is_file()]
        if len(candidates)>1:errors.append('multiple source-result filenames; results.json is primary, both raw files retained')
        if candidates:
            source=candidates[0]
            try:result=read(source)
            except Exception as error:errors.append('source: '+repr(error))
        if not isinstance(meta,dict):errors.append('metadata is not an object');meta={}
        if not isinstance(result,dict):errors.append('source result is not an object');result={}
        reports=[]
        for path in sorted(folder.glob('*.json')):
            if path.name=='metadata.json' or path.name in SOURCE_NAMES:continue
            if not any(x in path.name for x in ('valid','independent','audit','comparison')):continue
            try:
                report=read(path)
                if isinstance(report,dict):reports.append(dict(file=path.name,status=report.get('status','NO_TOP_LEVEL_STATUS'),sha256=digest(path)))
            except Exception as error:reports.append(dict(file=path.name,status='UNREADABLE',error=repr(error)))
        choice=selected.get(folder.name)
        filename=choice['file'] if choice else CONVENTIONAL.get(family)
        selection_reason=('explicit design: '+choice['design']+' group='+str(choice['group'])) if choice else ('fixed conventional filename; never chosen by status' if filename else 'no independent report selected for this family')
        report_status='UNSELECTED';selected_path=''
        if filename:
            selected_path=str(relative/filename)
            report_status='MISSING_SELECTED_REPORT'
            found=next((x for x in reports if x['file']==filename),None)
            if found:report_status=found['status']
        build=meta.get('build',result.get('build'))
        identities=hashes(dict(metadata=meta,source=result))
        monitor={};monitor_hash='';monitor_path=folder/'monitor-identity.json'
        if monitor_path.exists():
            monitor_hash=digest(monitor_path)
            try:
                monitor=read(monitor_path)
                if not isinstance(monitor,dict):raise ValueError('monitor identity is not an object')
                identities.update(hashes(monitor,'monitor'))
            except Exception as error:errors.append('monitor: '+repr(error));monitor={}
        level=('cohort_completion' if source and source.name in ('completion.json','summary.json') else
               'preflight_refusal' if source and source.name=='preflight-refusal.json' else
               'component_result' if family.endswith('-runs') and len(relative.parts)>2 else 'run_or_diagnostic_root')
        root_run=Path(*relative.parts[:2]) if family.endswith('-runs') else relative
        row=dict(family=family,purpose=classify(family,folder,meta),record_level=level,root_run_relative_path=str(root_run),run_id=folder.name,relative_path=str(relative),
                 monitor_cohort=monitor.get('cohort',''),monitor_provider=monitor.get('provider',''),monitor_identity_sha256=monitor_hash,
                 source_result=str(source.relative_to(root)) if source else '',source_status=result.get('status','INCOMPLETE_NO_RESULT' if not source else 'NO_TOP_LEVEL_STATUS'),
                 source_exit_codes_json=json.dumps(result.get('all_exit_codes',result.get('exit_codes',result.get('exit_code',result.get('returncode')))),sort_keys=True),
                 selected_report=selected_path,selected_report_status=report_status,selection_reason=selection_reason,
                 all_validation_reports_json=json.dumps(reports,sort_keys=True),
                 build_identity_sha256=hashlib.sha256(json.dumps(build,sort_keys=True).encode()).hexdigest() if build else '',
                 worker_sha256=meta.get('worker_sha256',result.get('worker_sha256','')),
                 llm_worker_sha256=meta.get('llm_worker_sha256',result.get('llm_worker_sha256','')),
                 other_identity_hashes_json=json.dumps(identities,sort_keys=True),
                 metadata_sha256=digest(metadata) if metadata.exists() else '',source_result_sha256=digest(source) if source else '',
                 policy=meta.get('policy',''),backend=meta.get('backend',result.get('backend','')),
                 width=meta.get('width',''),steps=meta.get('steps',''),seed=meta.get('seed',''),read_errors_json=json.dumps(errors))
        if choice:row['purpose']='explicit_'+str(choice.get('role'))
        rows.append(row)
    return rows


def write_index(root,output,designs=()):
    root,output=Path(root),Path(output)
    if output.resolve()==root.resolve():raise ValueError('output must be a CSV path')
    rows=inventory(root,selections(designs))
    with output.open('w',newline='',encoding='utf-8') as stream:
        writer=csv.DictWriter(stream,fieldnames=FIELDS);writer.writeheader();writer.writerows(rows)
    groups=defaultdict(Counter)
    for row in rows:groups[(row['family'],row['purpose'],row['record_level'])][row['source_status']]+=1
    report=dict(schema='evidence-directory-index-v1',root=str(root),csv=str(output),csv_sha256=digest(output),
                selected_designs=[dict(path=str(p),sha256=digest(p)) for p in designs],
                directory_count=len(rows),family_status_counts=[dict(family=f,purpose=p,record_level=l,status_counts=dict(c)) for (f,p,l),c in sorted(groups.items())],
                scope='Directory index only. No pooled PASS count across performance, correctness, expected refusal, diagnostics or profiling. A source PASS is never promoted by this index.',
                identity_note='Missing build/worker hashes remain blank; current global build-manifest is deliberately not substituted into older runs.',
                report_selection_note='Explicit design mapping or fixed filename only, never latest/newest/best PASS. All alternative report statuses remain in CSV.',
                incomplete_note='Run directories without result/results/outcome remain indexed. Parent launch outcomes and nested worker components have separate record_level and root_run_relative_path; directory_count is not independent experiment count.')
    output.with_suffix('.json').write_text(json.dumps(report,indent=2)+'\n')
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--design',type=Path,action='append',default=[])
    args=parser.parse_args();report=write_index(args.root,args.output,args.design)
    print(json.dumps(dict(directory_count=report['directory_count'],csv_sha256=report['csv_sha256'])))
