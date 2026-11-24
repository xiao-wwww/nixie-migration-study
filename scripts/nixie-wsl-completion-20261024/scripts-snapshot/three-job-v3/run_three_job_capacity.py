"""Independent, root-executed three-job pilot. Import/--prepare-only is CPU-only.

The existing case, worker, sampler and NVML timeout are not edited. A temporary
physical() wrapper adds disk evidence/guards and refuses unknown GPU readings.
"""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import time
import traceback

import launcher as h
import run_capacity as capacity
from run_capacity_hostfix_gates import start_bounded, restore
from capacity_math import safety_admission
from validate_capacity import validate, compare_numerical, json_rows
from backend_order_gate import run as backend_gate

GIB=1024**3
DESIGN_NAME='capacity-three-job-pilot-design.json'
DESIGN_SHA256='1e9287d059964c7b70e841a644e4986aaae093886a416972aea9f990b8036c4d'
DEPENDENCIES=('run_three_job_capacity.py','capacity_worker.py','run_capacity.py',
              'launcher.py','sampler.py','run_capacity_hostfix_gates.py','run_hybrid.py',
              'validate_capacity.py','validate_terminal_d2h.py','validate_storage_terminal.py',
              'validate_app_storage.py','validate_shutdown_cancellation.py',
              'validate_backend_order.py','backend_order_gate.py','monitor_cohort.py','nvml_memory_probe.py',
              'monitor_cohort_v2.py','nvml_persistent_probe.py')


def read(path):return json.loads(Path(path).read_text())
def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def receipt(path):return dict(path=str(path),bytes=Path(path).stat().st_size,sha256=sha(path))
def hashes():return {name:sha(h.SCRIPTS/name) for name in DEPENDENCIES}
def write_new(path,value):
    with Path(path).open('x') as f:json.dump(value,f,indent=2)


class GuardRefusal(RuntimeError):
    """Known preflight safety refusal; never a fabricated successful run."""


def mount_for(path,mountinfo):
    """Longest actual mount prefix, with Linux mountinfo octal escapes decoded."""
    target=Path(path).resolve();matches=[]
    for line in mountinfo.splitlines():
        left,sep,right=line.partition(' - ')
        if not sep:continue
        fields=left.split();tail=right.split()
        if len(fields)<5 or len(tail)<2:continue
        mount=Path(re.sub(r'\\([0-7]{3})',lambda m:chr(int(m[1],8)),fields[4]))
        if target==mount or mount in target.parents:
            matches.append(dict(mount=str(mount),filesystem=tail[0],device=tail[1]))
    if not matches:raise RuntimeError('Cannot identify actual backing mount')
    answer=max(matches,key=lambda row:len(Path(row['mount']).parts))
    if answer['filesystem'] not in {'ext4','ext3','ext2','xfs','btrfs','f2fs','ntfs','ntfs3','fuseblk','9p','drvfs'}:
        raise GuardRefusal('Backing mount is not an explicitly recognized disk filesystem: '+answer['filesystem'])
    return answer


def disk_sample(path=Path('/tmp/nixie.pagebuffer')):
    path=Path(path).resolve();probe=path if path.exists() else path.parent
    mount=mount_for(probe,Path('/proc/self/mountinfo').read_text())
    stat=os.statvfs(probe)
    return dict(path=str(path),**mount,free_bytes=stat.f_bavail*stat.f_frsize,
                total_bytes=stat.f_blocks*stat.f_frsize,monotonic_ns=time.monotonic_ns())


def check_resources(resource,disk,launch=False):
    if type(resource.get('gpu_free_bytes')) is not int or resource['gpu_free_bytes']<1024*h.MIB:
        raise GuardRefusal('Unknown or below-floor physical GPU memory')
    if type(resource.get('mem_available_bytes')) is not int or resource['mem_available_bytes']<1536*h.MIB:
        raise GuardRefusal('Unknown or below-floor host MemAvailable')
    threshold=(12 if launch else 2)*GIB
    if type(disk.get('free_bytes')) is not int or disk['free_bytes']<threshold:
        raise GuardRefusal('Backing disk free below '+str(threshold)+' bytes')
    return dict(resource,three_job_disk=disk)


@contextmanager
def guarded_physical(log_path):
    original=capacity.physical
    with Path(log_path).open('x',buffering=1) as log:
        def guarded(launch=False):
            began=time.monotonic_ns();resource=None;disk=None
            try:
                resource=original()  # Preserves original NVML timeout and GPU/RAM floors.
                disk=disk_sample();value=check_resources(resource,disk,launch)
                log.write(json.dumps(dict(event='physical_guard',begin_ns=began,end_ns=time.monotonic_ns(),
                    launch=launch,success=True,resource=resource,disk=disk))+'\n')
                return value
            except BaseException as exc:
                log.write(json.dumps(dict(event='physical_guard',begin_ns=began,end_ns=time.monotonic_ns(),
                    launch=launch,success=False,error=repr(exc),resource=resource,disk=disk))+'\n')
                raise
        capacity.physical=guarded
        try:yield guarded
        finally:capacity.physical=original


def prepare(root):
    root=Path(root);design=read(root/DESIGN_NAME)
    if sha(root/DESIGN_NAME)!=DESIGN_SHA256:raise ValueError('Frozen design bytes changed; make a new cohort instead')
    if (design['width'],design['batch'],design['steps_per_job'],design['job_seeds'])!=(12288,128,64,[41,42,43]):
        raise ValueError('Frozen workload changed')
    if sha(h.SCRIPTS/'capacity_worker.py')!=design['worker_sha256']:raise ValueError('Original worker changed')
    references=[]
    for expected in design['original_solo_references']:
        folder=root/'capacity-runs'/expected['run_id'];meta=read(folder/'metadata.json');result=read(folder/'results.json')
        old=read(folder/expected['validation'])
        if (meta.get('backend')!='native' or meta.get('policy') not in {'solo','native-solo-screening'}
            or meta.get('jobs')!=1 or meta.get('seed')!=expected['seed'] or meta.get('steps')!=64
            or meta.get('width')!=12288 or meta.get('batch')!=128
            or meta.get('worker_sha256')!=design['worker_sha256'] or result.get('status')!='PASS'
            or old.get('status')!='PASS' or set(result.get('workers',{}))!={'train0'}
            or result.get('exit_codes')!={'train0':0}):raise ValueError('Invalid solo reference '+str(folder))
        raw=read(folder/'train0.result.json');losses=read(folder/'train0.losses.json')
        if raw!=result['workers']['train0'] or compare_numerical(raw,raw,losses,losses)['status']!='PASS':
            raise ValueError('Inconsistent original solo bytes '+str(folder))
        fresh=validate(folder,root/'capacity-runs',min_accuracy=.8)
        if fresh['status']!='PASS':raise ValueError('Fresh solo re-audit did not PASS '+str(folder))
        if result['sampled_solo_physical_increment_bytes']!=expected['physical_increment_bytes']:
            raise ValueError('Measured solo peak changed')
        references.append(dict(seed=expected['seed'],run_id=folder.name,fresh_validation=fresh,
            receipts=[receipt(folder/name) for name in ['metadata.json','results.json','train0.result.json',
                'train0.losses.json',expected['validation']]],physical_increment_bytes=expected['physical_increment_bytes']))
    if [r['seed'] for r in references]!=[41,42,43]:raise ValueError('Missing or duplicate solo seed')
    if max(r['physical_increment_bytes'] for r in references)!=design['native_admission_peak_bytes_per_job']:
        raise ValueError('Frozen admission is not measured maximum solo peak')
    return dict(design=design,design_receipt=receipt(root/DESIGN_NAME),references=references,
                scripts=hashes(),build=read(root/'build-manifest.json'))


def verify_runtime(config):
    expected=dict(global_residency_budget_bytes=4096*h.MIB,hybrid_max_active=2,quantum_ms=250,
                  shmem='2048m',hostmem='256m',hostmem_base_bytes=256*h.MIB,
                  hostmem_burst_bytes=0,hostmem_effective_bytes=256*h.MIB,research_scheduler='fifo')
    if any(config.get(k)!=v for k,v in expected.items()):raise RuntimeError('Runtime manifest mismatches frozen three-job design')
    env_expected=dict(NIXIE_RESIDENCY_BUDGET_MIB='4096',NIXIE_HYBRID_MAX_ACTIVE='2',
                      NIXIE_RESEARCH_SCHEDULER='fifo',NIXIE_RESEARCH_QUANTUM_MS='250',NIXIE_HOSTMEM_BURST_MIB='0')
    data=(Path('/proc')/str(config['daemon_pid'])/'environ').read_bytes()
    env=dict(item.split('=',1) for item in data.decode().split('\0') if '=' in item)
    selected={key:env.get(key) for key in env_expected}  # Never record unrelated environment variables.
    if selected!=env_expected:raise RuntimeError('Actual daemon environment differs from manifest')
    argv=(Path('/proc')/str(config['daemon_pid'])/'cmdline').read_bytes().decode().split('\0')
    argv=[x for x in argv if x]
    if argv!=config['argv']:raise RuntimeError('Actual daemon arguments differ from startup record')
    if '--auto-prefetch' not in argv or argv[argv.index('--auto-prefetch')+1]!='false':
        raise RuntimeError('Automatic prefetch must remain disabled')
    return dict(status='PASS',manifest=config,actual_selected_environment=selected,actual_argv=argv)


def held_state_check(folder):
    ready=[];published=[];released=[];errors=[]
    for index in range(3):
        job='train'+str(index);rows=json_rows(Path(folder)/(job+'.log'))
        events=[r for r in rows if r.get('event')=='first_step_ready']
        releases=[r for r in rows if r.get('event')=='first_step_released']
        saved=read(Path(folder)/(job+'.first-step-ready.json'))
        allow=read(Path(folder)/(job+'.continue.json'))
        if len(events)!=1 or len(releases)!=1 or events[0]!=saved or allow.get('allow') is not True:
            errors.append(job+': missing unique original hold/release evidence');continue
        ready.append(events[0]['monotonic_ns']);published.append(allow['monotonic_ns']);released.append(releases[0]['monotonic_ns'])
        if not ready[-1]<=published[-1]<=released[-1]:errors.append(job+': hold/publication/release reversed')
    overlap=min(published)-max(ready) if len(ready)==3 else 0
    if overlap<=0:errors.append('No positive interval with all three first-step states held before any continuation')
    return dict(status='FAIL' if errors else 'PASS',errors=errors,
        held_before_any_continue_ns=max(0,overlap),ready_ns=ready,continue_published_ns=published,released_ns=released,
        exact_live_training_state_bytes=7717257696,
        scope='Actual recorded state inventory plus explicit host hold; not physical GPU residency or kernel overlap')


def monitor_api(monitor):
    if monitor=='direct-nvml':
        from monitor_cohort import installed,identity
    elif monitor=='persistent-nvml':
        from monitor_cohort_v2 import installed,identity
    else:
        raise ValueError('Explicit monitor=direct-nvml or persistent-nvml is required for this separate cohort')
    return installed,identity


def run(monitor=None):
    installed,identity=monitor_api(monitor)
    prepared=prepare(h.ROOT);identifier=h.stamp()+'-three-job-capacity'
    folder=h.ROOT/'three-job-capacity-series'/identifier;folder.mkdir(parents=True)
    write_new(h.ROOT/'capacity-three-job-pilot-attempt.json',dict(series_id=identifier,path=str(folder),
        no_in_cohort_retry=True,design_sha256=prepared['design_receipt']['sha256']))
    shutil.copyfile(h.ROOT/DESIGN_NAME,folder/DESIGN_NAME)
    write_new(folder/'prepared.json',prepared)
    monitor_identity=identity()
    write_new(folder/'monitor-addendum.json',dict(original_design=prepared['design_receipt'],
        original_design_unchanged=True,monitor_identity=monitor_identity,
        explicit_selection=monitor,
        interpretation='Original workload/limits/timeout/design preserved. The explicitly selected direct or persistent NVML control provider replaces the CLI query only in this separately identified instrumentation cohort; no old timing is pooled. Root must separately establish the matching high-point monitor prerequisite before execution.'))
    rows=[];summary=dict(series_id=identifier,status='INCOMPLETE',rows=rows,planned=3,
        scope='Separate one-point feasibility cohort with additional disk/unknown-GPU guards; not pooled performance',
        prepared=receipt(folder/'prepared.json'),design=receipt(folder/DESIGN_NAME))
    touched=False
    def save():
        h.save_json(folder/'summary.json',summary);h.mirror(folder)
        h.save_json(h.ROOT/(identifier+'-summary.json'),summary)
        h.save_json(h.MIRROR/(identifier+'-summary.json'),summary)
    try:
        _,existing=h.command(folder,'initial-registered-processes',[h.NIXIE,'status','process','--json'])
        if json.loads(existing):raise RuntimeError('Existing registered processes; no daemon restart or experiment permitted')
        touched=True;normal=restore();write_new(folder/'initial-normal-daemon.json',normal)
        for number,spec in enumerate(prepared['design']['attempt_order'],1):
            stage=folder/('stage-'+str(number)+'-'+spec['policy']);stage.mkdir()
            row=dict(stage=number,policy=spec['policy'],backend=spec['backend'],status='INCOMPLETE',
                     control_path=str(stage),independent_instrumentation='physical wrapper: disk+unknown GPU guards; original NVML timeout unchanged')
            rows.append(row);save()
            if hashes()!=prepared['scripts'] or read(h.ROOT/'build-manifest.json')!=prepared['build']:
                raise RuntimeError('Source/build changed after preparation')
            if spec['backend']=='nixie':
                config=start_bounded(4096,2,250,'2048m')
                write_new(stage/'runtime-configuration.json',verify_runtime(config))
            else:write_new(stage/'runtime-configuration.json',dict(status='NATIVE_CONTROL',daemon=read(h.ROOT/'current-daemon.json')))
            path=None
            try:
                with installed(stage) as installed_identity, guarded_physical(stage/'physical-disk-guards.jsonl') as guard:
                    if installed_identity!=monitor_identity:raise RuntimeError('Monitor identity changed during series')
                    before=guard(launch=True);write_new(stage/'launch-resources.json',before)
                    if spec['policy']=='native-concurrent':
                        prediction=safety_admission(before['gpu_free_bytes'],before['mem_available_bytes'],
                            prepared['design']['native_concurrent_projection_bytes'],3*768*h.MIB)
                        write_new(stage/'expected-native-refusal.json',prediction)
                        if prediction['admit']:raise RuntimeError('Frozen conservative refusal control unexpectedly admits; do not force launch')
                    path,result=capacity.case(12288,spec['backend'],3,spec['policy'],seed=41,steps=64,
                        solo_increment=prepared['design']['native_admission_peak_bytes_per_job'],
                        cap=4096,limit=2,quantum=250,fixed_priority='interactive' if spec['backend']=='nixie' else None)
            except GuardRefusal as exc:
                # A rejection raised before case() obtains its initial resources
                # has no worker launch. Mid-case guard errors are retained by the
                # original case as source FAIL and follow the normal audit path.
                refusal=dict(status='NOT_RUN_SAFETY',reason=str(exc),requested_jobs=3,launched_jobs=0,
                    guard_log=receipt(stage/'physical-disk-guards.jsonl'),copied_bytes=0,
                    interpretation='Independent wrapper preflight refusal; no workload completion or OOM claim')
                write_new(stage/'preflight-refusal.json',refusal);row.update(status='NOT_RUN_SAFETY',wrapper_preflight=refusal)
                summary.update(status='NOT_RUN_SAFETY',stop_reason=str(exc));save();break
            row.update(path=str(path),run_id=path.name,status=result['status'],exit_codes=result.get('exit_codes',{}))
            shutil.copyfile(stage/'physical-disk-guards.jsonl',path/'three-job-physical-disk-guards.jsonl')
            shutil.copyfile(stage/'monitor-queries.jsonl',path/'three-job-monitor-queries.jsonl')
            write_new(path/'three-job-instrumentation.json',dict(series_id=identifier,script_hashes=prepared['scripts'],
                design=prepared['design_receipt'],stage_control_path=str(stage),build=prepared['build'],
                monitor_identity=monitor_identity,monitor_query_copy=receipt(path/'three-job-monitor-queries.jsonl'),
                boundary='Independent disk/unknown-GPU guards and explicit monitor identity; original case/worker/launcher/sampler files unmodified'))
            report=validate(path,h.ROOT/'capacity-runs',require_migration=spec['backend']=='nixie' and result['status']=='PASS',min_accuracy=.8)
            write_new(path/'independent-capacity-validation.json',report)
            row.update(validation_status=report['status'],validation_filename='independent-capacity-validation.json',
                       validation_sha256=sha(path/'independent-capacity-validation.json'))
            if spec['backend']=='nixie':
                backend=backend_gate(path);write_new(path/'backend-order-gate.json',backend)
                row.update(backend_order_status=backend['status'],backend_order_gate_pass=backend['gate_pass'])
                if result['status']=='PASS':
                    held=held_state_check(path);write_new(path/'independent-three-job-held-state.json',held)
                    row['held_state_status']=held['status']
            h.mirror(path);save()
            if hashes()!=prepared['scripts'] or read(h.ROOT/'build-manifest.json')!=prepared['build']:
                raise RuntimeError('Source/build changed during case; do not pool the result')
            if spec['policy']=='native-concurrent':
                if result['status']!=report['status'] or report['status']!='NOT_RUN_SAFETY':
                    raise RuntimeError('Native refusal control did not produce independently valid safety refusal')
            elif result['status']=='NOT_RUN_SAFETY' and report['status']=='NOT_RUN_SAFETY':
                summary['status']='NOT_RUN_SAFETY';summary['stop_reason']='Nixie launch safety refused; no retry';break
            elif result['status']!='PASS' or report['status']!='PASS':
                raise RuntimeError('Source or independent validation failed; do not continue pilot')
            elif spec['backend']=='nixie' and (not row['backend_order_gate_pass'] or row['held_state_status']!='PASS'):
                raise RuntimeError('Independent backend or three-way held-state gate failed')
        else:summary['status']='PASS'
    except BaseException as exc:
        summary.update(status='FAIL',error=repr(exc),traceback=traceback.format_exc())
    finally:
        if touched:
            try:write_new(folder/'final-normal-daemon.json',restore())
            except BaseException as exc:
                summary.update(status='FAIL',cleanup_error=repr(exc));(folder/'cleanup-error.log').write_text(traceback.format_exc())
        summary.update(attempted=len(rows),completed_ns=time.monotonic_ns(),
            interpretation='Native concurrent refusal remains a refusal, not OOM or correctness success; any final PASS covers completed same-workload FIFO/Nixie feasibility only')
        save()
    print(json.dumps(dict(series_id=identifier,status=summary['status'],rows=rows)),flush=True)
    return summary


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group(required=True);mode.add_argument('--execute',action='store_true');mode.add_argument('--prepare-only',action='store_true')
    parser.add_argument('--monitor',choices=['direct-nvml','persistent-nvml'])
    args=parser.parse_args()
    if args.prepare_only:
        result=prepare(h.ROOT);print(json.dumps(dict(status='CPU_READY',references=[r['run_id'] for r in result['references']],scripts=result['scripts'])))
    else:
        if args.monitor is None:parser.error('--execute requires an explicit --monitor provider')
        raise SystemExit(0 if run(args.monitor)['status'] in {'PASS','NOT_RUN_SAFETY'} else 1)
