"""Bounded actual-training capacity cohorts with physical monitors and staged admission."""
import argparse,json,os,signal,subprocess,sys,time,traceback
from pathlib import Path
import launcher as h
import run_hybrid as hybrid
from run_cublas import environment,capture_daemon,finish_daemon,records,PY,APPS
from capacity_math import mlp_sizes,safety_admission

def start_runtime(cap=4096,limit=2,quantum=250,shmem='2560m'):
    for k in ('NIXIE_RESIDENCY_BUDGET_MIB','NIXIE_RESEARCH_SCHEDULER','NIXIE_HYBRID_MAX_ACTIVE','NIXIE_RESEARCH_QUANTUM_MS'):h.ENV.pop(k,None)
    h.ENV.update(NIXIE_RESIDENCY_BUDGET_MIB=str(cap),NIXIE_RESEARCH_SCHEDULER='fifo',NIXIE_HYBRID_MAX_ACTIVE=str(limit),NIXIE_RESEARCH_QUANTUM_MS=str(quantum))
    c=h.start_daemon(shmem=shmem,hostmem='256m',event_trace=True)
    c.update(residency_budget_mib=cap,global_residency_budget_bytes=cap*h.MIB,hybrid_max_active=limit,research_scheduler='fifo',quantum_ms=quantum)
    h.save_json(h.ROOT/'current-daemon.json',c);return c

def physical():
    r=h.resources()
    if r['mem_available_bytes']<1536*h.MIB:raise RuntimeError('RAM safety floor 1536MiB reached')
    return r

def case(width,backend='native',jobs=1,policy='solo',seed=20,steps=32,solo_increment=None,cap=4096,limit=2,quantum=250,fixed_priority=None):
    if fixed_priority not in (None,'interactive','batch'):raise ValueError('invalid fixed priority')
    d=h.ROOT/'capacity-runs'/(h.stamp()+f'-{policy}-w{width}-s{seed}-n{jobs}');d.mkdir(parents=True)
    cfg,offsets=capture_daemon();before=physical();size=mlp_sizes(width)
    # Reserve estimated library/context overhead until an observed B0 is available.
    demand=solo_increment or size['estimated_peak_bytes']+768*h.MIB
    allowed=safety_admission(before['gpu_free_bytes'],before['mem_available_bytes'],next_gpu_bytes=demand*jobs,
        next_ram_bytes=768*h.MIB*jobs)
    arrival=time.monotonic_ns()
    meta=dict(cohort='REAL_STATE_CAPACITY_CHARACTERIZATION_INSTRUMENTED',width=width,seed=seed,steps=steps,batch=128,jobs=jobs,policy=policy,
        backend=backend,daemon=cfg,resources_before=before,arrival_ns=arrival,external_arrivals={f'train{i}':arrival for i in range(jobs)},
        requested_demand_bytes_each=demand,demand_is_measured=solo_increment is not None,preflight=allowed,
        gpu_floor_bytes=1024*h.MIB,ram_floor_bytes=1536*h.MIB,max_seconds=300,
        managed_budget_bytes=cap*h.MIB if backend=='nixie' else None,
        worker_sha256=h.hashlib.sha256((h.SCRIPTS/'capacity_worker.py').read_bytes()).hexdigest(),
        fixed_priority_after_first_layer=fixed_priority, sampler_sha256=h.hashlib.sha256((h.SCRIPTS/'sampler.py').read_bytes()).hexdigest(),
        runner_sha256=h.hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        data_manifest=dict(path=str(APPS/'data-manifest.json'),sha256=h.hashlib.sha256((APPS/'data-manifest.json').read_bytes()).hexdigest()),
        build=json.loads((h.ROOT/'build-manifest.json').read_text()),estimates=size,
        caveat='Sum of solo peaks is a conservative pressure proxy; WDDM/NVML samples are not continuous physical-residency proof. No forced OOM.',
        shared_inputs='MNIST immutable previous assets; same seeds per job and exact workload per width',quality_gate='Calibration: finite updates, changed state and reported accuracy; formal threshold frozen separately')
    h.save_json(d/'metadata.json',meta)
    result=dict(status='FAIL',errors=[],workers={},exit_codes={},resource_samples=[])
    if backend=='nixie':
        projection=safety_admission(before['gpu_free_bytes'],before['mem_available_bytes'],
            next_gpu_bytes=cap*h.MIB+384*h.MIB*jobs,next_ram_bytes=768*h.MIB*jobs)
        meta['nixie_physical_preflight']=dict(**projection,managed_cap_bytes=cap*h.MIB,
            per_client_nonmanaged_allowance_bytes=384*h.MIB,
            scope='Conservative allowance above measured native physical-minus-reserved delta. Not a proof against unsampled spikes; external monitors still apply.')
        h.save_json(d/'metadata.json',meta)
        if not projection['admit']:
            result.update(status='NOT_RUN_SAFETY',rejected_requests=jobs,reason='Managed cap plus measured-overhead allowance exceeds physical or RAM safety capacity')
            h.save_json(d/'results.json',result);h.mirror(d);return d,result
    if backend=='native' and policy=='native-concurrent' and not allowed['admit']:
        result.update(status='NOT_RUN_SAFETY',reason='B1 concurrent demand exceeds predeclared physical safety capacity; all arrivals remain in denominator',rejected_requests=jobs)
        h.save_json(d/'results.json',result);h.mirror(d);print('CAPACITY '+json.dumps(dict(path=str(d),status=result['status'])),flush=True);return d,result
    children={};files=[];sampler=None;launched=0;next_sample=0;stage_seen=set();continue_sent=False;priority_set=set()
    watched=[(p,offset) for p,name,offset in offsets if name=='daemon.trace.log']
    trace_path,trace_offset=watched[0] if watched else (None,0)
    trace_tail=b''
    def check_runtime_failure():
        nonlocal trace_offset,trace_tail
        if backend!='nixie' or trace_path is None:return
        with trace_path.open('rb') as stream:
            stream.seek(trace_offset);chunk=stream.read();trace_offset=stream.tell()
        lines=(trace_tail+chunk).split(b'\n');trace_tail=lines.pop()
        for raw_line in lines:
            line=raw_line.decode(errors='replace')
            if 'NIXIE_EVENT ' not in line:continue
            try:event=json.loads(line.split('NIXIE_EVENT ',1)[1])
            except ValueError:continue
            if event.get('event_type')=='hybrid_failure':
                h.save_json(d/'observed-runtime-failure.json',event)
                raise RuntimeError('Runtime failed closed: '+str(event.get('error',event.get('reason'))))
    def spawn(index):
        nonlocal launched
        physical();job=f'train{index}';argv=[PY,'-u',str(h.SCRIPTS/'capacity_worker.py'),'--run-dir',str(d),'--assets',str(APPS),
            '--job',job,'--width',str(width),'--steps',str(steps),'--seed',str(seed+index),'--backend',backend,'--staged','--evaluation-samples','2048','--wait-seconds','280']
        if jobs>1 and policy!='native-admission':argv+=['--hold-after-first-step']
        if backend=='nixie':argv=[h.NIXIE,'run',*argv]
        f=(d/(job+'.log')).open('w');files.append(f)
        children[job]=subprocess.Popen(argv,cwd=h.REPO,env=environment(backend),stdout=f,stderr=subprocess.STDOUT,start_new_session=True)
        with (d/'launch-commands.jsonl').open('a') as out:out.write(json.dumps(dict(job=job,pid=children[job].pid,argv=argv,arrival_ns=arrival,admission_ns=time.monotonic_ns()))+'\n')
        launched+=1
    try:
        f=(d/'sampler.log').open('w');files.append(f)
        sampler=subprocess.Popen([sys.executable,str(h.SCRIPTS/'sampler.py'),'--run-dir',str(d),'--nixie',h.NIXIE,'--interval','.3','--max-seconds','330'],env=h.ENV,stdout=f,stderr=subprocess.STDOUT,start_new_session=True)
        h.save_json(d/'go.json',dict(monotonic_ns=arrival))
        spawn(0);deadline=time.monotonic()+300
        while True:
            if time.monotonic()>deadline:raise TimeoutError('Capacity cohort 300s deadline')
            if time.monotonic()>next_sample:
                result['resource_samples'].append(dict(monotonic_ns=time.monotonic_ns(),**physical()));check_runtime_failure();next_sample=time.monotonic()+.3
            for job,p in list(children.items()):
                if p.poll() not in (None,0):raise RuntimeError(f'{job} exit {p.returncode}')
                for req in sorted(d.glob(job+'.stage-*.request.json')):
                    if req.name in stage_seen:continue
                    value=json.loads(req.read_text());res=physical()
                    if backend=='nixie' and fixed_priority and value['stage']>=2 and job not in priority_set:
                        _,output=h.command(d,'priority-'+job,[h.NIXIE,'priority','set','--pid',str(value['pid']),fixed_priority])
                        if 'Priority set successfully' not in output:raise RuntimeError('Priority not confirmed for '+job)
                        priority_set.add(job)
                    if backend=='nixie' and fixed_priority and value['stage']==4 and job not in priority_set:
                        raise RuntimeError('Training cannot begin before priority confirmation')
                    gpu_increment=value['estimated_increment_bytes'] if backend=='native' else 0
                    check=safety_admission(res['gpu_free_bytes'],res['mem_available_bytes'],gpu_increment,value.get('estimated_host_transient_bytes',0))
                    h.save_json(d/req.name.replace('.request.json','.allow.json'),dict(allow=check['admit'],monotonic_ns=time.monotonic_ns(),physical=res,check=check,
                        mode='native_next_stage_estimate' if backend=='native' else 'runtime_managed_cap_with_external_physical_guard'))
                    stage_seen.add(req.name)
                    if not check['admit']:raise RuntimeError('Stage refused '+job+' '+str(value['stage'])+' '+str(check))
            if launched<jobs:
                previous=f'train{launched-1}'
                advance=children[previous].poll()==0 if policy=='native-admission' else (d/(previous+'.first-step-ready.json')).exists()
                if advance:spawn(launched)
            if launched==jobs and jobs>1 and policy!='native-admission' and not continue_sent:
                if all((d/(job+'.first-step-ready.json')).exists() for job in children):
                    for job in children:h.save_json(d/(job+'.continue.json'),dict(monotonic_ns=time.monotonic_ns(),allow=True))
                    continue_sent=True
            if launched==jobs and all(p.poll() is not None for p in children.values()):break
            time.sleep(.01)
        for job,p in children.items():
            value=json.loads((d/(job+'.result.json')).read_text());assert value['success'] and value['steps']==steps
            result['workers'][job]=value
        result['status']='PASS';result['completed_requests']=len(result['workers'])
    except BaseException as exc:
        result['errors'].append(repr(exc));(d/'launcher-error.log').write_text(traceback.format_exc());(d/'stop').touch()
    finally:
        for job,p in children.items():
            if p.poll() is None:
                try:p.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    os.killpg(p.pid,signal.SIGTERM)
                    try:p.wait(timeout=10)
                    except subprocess.TimeoutExpired:result['errors'].append('Unresponsive owned job '+job)
            result['exit_codes'][job]=p.poll()
        (d/'sampler.stop').touch()
        if sampler:
            try:result['sampler_exit_code']=sampler.wait(timeout=10)
            except subprocess.TimeoutExpired:os.killpg(sampler.pid,signal.SIGTERM);result['sampler_exit_code']=sampler.wait(timeout=5)
        for f in files:f.close()
        finish_daemon(d,offsets);result['controller_finished_ns']=time.monotonic_ns()
        result['controller_total_s']=(result['controller_finished_ns']-arrival)/1e9
        if result['workers']:
            result['completion_ns']=max(w['monotonic_ns'] for w in result['workers'].values())
            result['arrival_to_all_done_s']=(result['completion_ns']-arrival)/1e9
        if result['resource_samples']:
            result['min_gpu_free_bytes']=min(x['gpu_free_bytes'] for x in result['resource_samples'])
            result['min_mem_available_bytes']=min(x['mem_available_bytes'] for x in result['resource_samples'])
            result['sampled_solo_physical_increment_bytes']=before['gpu_free_bytes']-result['min_gpu_free_bytes'] if jobs==1 else None
        h.save_json(d/'results.json',result);h.mirror(d)
    print('CAPACITY '+json.dumps(dict(path=str(d),status=result['status'],exit_codes=result['exit_codes'],errors=result['errors'],min_gpu_free_bytes=result.get('min_gpu_free_bytes'))),flush=True)
    return d,result

if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('phase',choices=['calibrate']);a=ap.parse_args()
    rows=[]
    for width in [4096,8192,12288]:
        d,r=case(width);rows.append(dict(path=str(d),width=width,status=r['status'],peak_increment=r.get('sampled_solo_physical_increment_bytes')))
        h.save_json(h.ROOT/'capacity-calibration.json',rows)
        if r['status']!='PASS':break
