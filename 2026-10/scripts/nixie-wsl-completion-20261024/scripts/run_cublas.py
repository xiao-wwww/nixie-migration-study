"""Bounded opt-in cuBLAS coverage and application correctness; preserve every attempt."""
import argparse,json,os,random,signal,subprocess,sys,time,traceback
from pathlib import Path
import launcher as h
import run_hybrid as hybrid
from validate_cublas_trace import validate as validate_calls
from validate_cublas_completion import validate_with_completion_exceptions
from validate_shutdown_cancellation import validate_shutdown_cancellations
from validate_hybrid import read_events,validate_real_app_protocol

APPS=Path('/home/biubiu/nixie-experiments/gap-study-20261023/apps')
PY=str(APPS/'venv/bin/python')

def environment(backend,coverage=True):
    env=h.ENV.copy()
    env.update(CUBLAS_WORKSPACE_CONFIG=':4096:8',TOKENIZERS_PARALLELISM='false',HF_HUB_OFFLINE='1',
        TRANSFORMERS_OFFLINE='1',PYTHONDONTWRITEBYTECODE='1',OMP_NUM_THREADS='1',OPENBLAS_NUM_THREADS='1')
    if backend=='native':
        env={k:v for k,v in env.items() if not k.startswith('NIXIE_') and k!='LD_PRELOAD'}
    else:
        env['NIXIE_EVENT_TRACE']='1'
        if coverage:env['NIXIE_CUBLAS_COVERAGE']='1'
        else:env.pop('NIXIE_CUBLAS_COVERAGE',None)
    return env

def capture_daemon():
    config=json.loads((h.ROOT/'current-daemon.json').read_text())
    paths=[(Path(config['trace_path']),'daemon.trace.log'),(Path(config['stdout_path']),'daemon.stdout.log')]
    return config,[(p,n,p.stat().st_size) for p,n in paths if p.is_file()]

def finish_daemon(d,offsets):
    time.sleep(.2)
    for p,name,offset in offsets:
        with p.open('rb') as f:f.seek(offset);(d/name).write_bytes(f.read())
    h.command(d,'status-after',[h.NIXIE,'status','-v'],required=False)
    h.command(d,'processes-after',[h.NIXIE,'status','process','--json'],required=False)

def probe(backend='nixie',coverage=True,script='gemm_probe.py',extra=()):
    d=h.ROOT/'diagnostics'/(h.stamp()+'-'+script.removesuffix('.py')+'-'+backend+('-no-optin' if not coverage else ''))
    d.mkdir(parents=True);config,offsets=capture_daemon();env=environment(backend,coverage)
    env.update(LD_DEBUG='bindings',LD_DEBUG_OUTPUT=str(d/'ld-bindings'))
    argv=[h.PYTHON,'-u',str(h.SCRIPTS/script),*extra]
    if backend=='nixie':argv=[h.NIXIE,'run',*argv]
    result=dict(backend=backend,coverage=coverage,resources_before=h.resources(),daemon=config)
    try:
        rc,_=h.command(d,'task',argv,timeout=70,env=env,required=False)
        result.update(exit_code=rc,status='PASS' if rc==0 else 'FAIL')
    finally:
        finish_daemon(d,offsets)
        lines=[]
        for p in d.glob('ld-bindings.*'):
            for line in p.read_text(errors='replace').splitlines():
                if 'libtorch_cuda.so' in line and ('cublas' in line or 'cudaLaunch' in line):lines.append(line)
        (d/'torch-cuda-bindings.log').write_text('\n'.join(lines)+'\n')
        negative=script=='cublas_negative_fixture.py'
        result['call_validation']=validate_calls(d,log_names=['task.log'],allow_empty=backend=='native' or negative,
            allow_reject_statuses=[15] if not coverage or negative else [])
        if negative:
            rows=records(d/'task.log');checks=[r for r in rows if r.get('event_type')=='negative_begin']
            assert len(checks)==1
            if checks[0]['case']!='graph_launch':
                matches=[r for r in rows if r.get('event_type')=='cublas_reject' and r.get('reason')==checks[0]['expected_reason'] and r.get('status')==checks[0]['expected_status']]
                result['actual_rejection_reason_verified']=len(matches)==1
                if len(matches)!=1:result['status']='FAIL'
        if result['call_validation']['status']!='PASS':result['status']='FAIL'
        h.save_json(d/'results.json',result);h.mirror(d)
    print('PROBE '+json.dumps(dict(path=str(d),**result)),flush=True);return d,result

def records(path):
    out=[]
    for line in path.read_text(errors='replace').splitlines():
        if line.startswith('{'):
            try:out.append(json.loads(line))
            except json.JSONDecodeError:pass
    return out

def app_case(backend,seed=20,steps=4096,requests=24,resume=False,pressure=False):
    d=h.ROOT/'real-app-runs'/(h.stamp()+f'-{backend}-seed{seed}'+('-resume' if resume else '')+('-pressure100' if pressure else ''))
    d.mkdir(parents=True);config,offsets=capture_daemon();env=environment(backend)
    meta=dict(cohort='CUBLAS_CORRECTNESS_INSTRUMENTED_NOT_PERFORMANCE',backend=backend,seed=seed,steps=steps,requests=requests,
        resume_half=resume,pressure_mib=100 if pressure else 0,daemon=config,resources_before=h.resources(),model=json.loads((APPS/'model-manifest.json').read_text()),
        dataset=json.loads((APPS/'data-manifest.json').read_text()),autograd_multithreading=False,physical_pressure=False,
        worker_sha256=h.hashlib.sha256((h.SCRIPTS/'real_app_worker.py').read_bytes()).hexdigest(),
        build=json.loads((h.ROOT/'build-manifest.json').read_text()))
    h.save_json(d/'metadata.json',meta);h.command(d,'git-diff',['git','diff','--no-ext-diff','HEAD'])
    rng=random.Random(seed);offset=0;arrivals=[]
    for i in range(requests):
        if i:offset+=rng.expovariate(4)
        arrivals.append(dict(request_id=i,prompt_id=rng.randrange(4),offset_ns=int(offset*1e9)))
    h.save_json(d/'arrival-design.json',arrivals)
    kinds=['llm','train']+(['pressure'] if pressure else [])
    children=[];files=[];sampler=None;result=dict(status='FAIL',errors=[]);samples=[]
    try:
        sf=(d/'sampler.log').open('w');files.append(sf)
        sampler=subprocess.Popen([sys.executable,str(h.SCRIPTS/'sampler.py'),'--run-dir',str(d),'--nixie',h.NIXIE,
            '--interval','.5','--max-seconds','180'],env=h.ENV,stdout=sf,stderr=subprocess.STDOUT,start_new_session=True)
        for kind in kinds:
            argv=[PY,'-u',str(h.SCRIPTS/'real_app_worker.py'),'--kind',kind,'--run-dir',str(d),'--assets',str(APPS),
                '--seed',str(seed),'--steps',str(steps),'--backend',backend]
            if resume and kind=='train':argv+=['--resume-half']
            if kind=='pressure':argv=[h.PYTHON,'-u',str(h.SCRIPTS/'raw_pressure_worker.py'),'--run-dir',str(d)]
            if backend=='nixie':argv=[h.NIXIE,'run',*argv]
            f=(d/(kind+'.log')).open('w');files.append(f)
            children.append((kind,subprocess.Popen(argv,cwd=h.REPO,env=env,stdout=f,stderr=subprocess.STDOUT,start_new_session=True),argv))
        h.save_json(d/'launch-commands.json',{k:argv for k,p,argv in children})
        deadline=time.monotonic()+90
        while not all((d/(k+'.ready.json')).exists() for k,p,argv in children):
            if any(p.poll() is not None for k,p,argv in children):raise RuntimeError('Worker failed before ready')
            if time.monotonic()>deadline:raise TimeoutError('Ready timeout')
            time.sleep(.05)
        if backend=='nixie':
            for k,p,argv in children:
                ready=json.loads((d/(k+'.ready.json')).read_text())
                h.command(d,'priority-'+k,[h.NIXIE,'priority','set','--pid',str(ready['pid']),'interactive'])
        go=time.monotonic_ns();h.save_json(d/'go.json',dict(monotonic_ns=go,requests=requests));result['start_ns']=go
        deadline=time.monotonic()+150;next_sample=0;index=0
        with (d/'arrivals.jsonl').open('w') as f:
            while any(p.poll() is None for k,p,argv in children):
                if pressure and all(p.poll() is not None for k,p,argv in children if k!='pressure'):(d/'release-pressure').touch()
                now=time.monotonic_ns()
                while index<len(arrivals) and now>=go+arrivals[index]['offset_ns']:
                    a=arrivals[index];f.write(json.dumps(dict(request_id=a['request_id'],prompt_id=a['prompt_id'],arrival_ns=time.monotonic_ns(),scheduled_ns=go+a['offset_ns']))+'\n');f.flush();index+=1
                if time.monotonic()>next_sample:samples.append(dict(monotonic_ns=time.monotonic_ns(),**h.resources()));next_sample=time.monotonic()+2
                if time.monotonic()>deadline:raise TimeoutError('Application completion timeout')
                if any(p.poll() not in (None,0) for k,p,argv in children):raise RuntimeError('Application failed')
                time.sleep(.003)
        result['end_ns']=time.monotonic_ns()
        for k,p,argv in children:
            assert p.wait()==0
            value=json.loads((d/(k+'.result.json')).read_text());assert value['success'];result[k]=value
        assert result['train']['steps']==steps and result['train']['effective_samples']==steps*128
        assert result['llm']['completed']==requests
        assert {r['request_id'] for r in result['llm']['requests']}==set(range(requests))
        result['status']='PASS'
    except BaseException as e:
        result['errors'].append(repr(e));(d/'launcher-error.log').write_text(traceback.format_exc())
    finally:
        for k,p,argv in children:
            if p.poll() is None:
                os.killpg(p.pid,signal.SIGTERM)
                try:p.wait(timeout=8)
                except subprocess.TimeoutExpired:result['errors'].append('Unresponsive owned task '+str(p.pid))
        result['exit_codes']={k:p.poll() for k,p,argv in children};result['resources']=samples
        (d/'sampler.stop').touch()
        if sampler:
            try:result['sampler_exit_code']=sampler.wait(timeout=12)
            except subprocess.TimeoutExpired:os.killpg(sampler.pid,signal.SIGTERM);sampler.wait(timeout=5)
        for f in files:f.close()
        finish_daemon(d,offsets)
        if backend=='nixie':
            result['call_validation']=validate_calls(d,log_names=['llm.log','train.log'],require_quiescence=True)
            if all(k in result for k in ['llm','train']):
                result['protocol_validation']=validate_real_app_protocol(
                    daemon_events=read_events(d/'daemon.stdout.log'),
                    task_records_by_pid={result[k]['pid']:records(d/(k+'.log')) for k in kinds},
                    completed_by_pid={result[k]['pid']:result[k] for k in kinds},backend='nixie',
                    budget_bytes=config['global_residency_budget_bytes'],max_active=config['hybrid_max_active'],
                    measurement_start_ns=result['start_ns'],measurement_end_ns=result['end_ns'])
                if result['protocol_validation']['status']!='PASS':
                    result['status']='FAIL';result['errors']+=result['protocol_validation']['errors']
                elif result['call_validation']['status']!='PASS':
                    result['strict_call_validation']=result['call_validation']
                    result['call_validation']=validate_shutdown_cancellations(d,
                        exit_codes_by_pid={result[k]['pid']:result['exit_codes'][k] for k in kinds},
                        log_names=[k+'.log' for k in kinds]+['daemon.trace.log'])
                    approved=set(result['call_validation']['strict_report']['errors'])-set(result['call_validation']['errors'])
                    remaining=(set(result['strict_call_validation']['errors'])-approved)|set(result['call_validation']['errors'])
                    result['call_validation']['errors']=sorted(remaining)
                    if remaining:result['call_validation']['status']='FAIL'
            if result['call_validation']['status']!='PASS':result['status']='FAIL';result['errors']+=result['call_validation']['errors']
        h.save_json(d/'results.json',result);h.mirror(d)
    print('APP '+json.dumps(dict(path=str(d),status=result['status'],exit_codes=result['exit_codes'],errors=result['errors'])),flush=True)
    return d,result

def numerical_checks(native,test):
    nd,n=native;td,t=test
    llm=lambda r:{x['request_id']:(x['generated_token_ids'],x['full_logits_sha256_each_token']) for x in r['llm']['requests']}
    checks=dict(full_model_adam_state_identical=n['train']['final_state_sha256']==t['train']['final_state_sha256'],
        initial_training_state_identical=n['train']['initial_state_sha256']==t['train']['initial_state_sha256'],
        all_token_ids_and_full_logits_identical=llm(n)==llm(t),training_accuracy_identical=n['train']['test_accuracy']==t['train']['test_accuracy'])
    losses=lambda d:[(r['step'],r['loss']) for r in records(d/'train.log') if r.get('event')=='optimizer_step']
    checks['every_training_loss_identical']=losses(nd)==losses(td) and len(losses(td))==t['train']['steps']
    return dict(native=str(nd),test=str(td),checks=checks,status='PASS' if all(checks.values()) else 'FAIL',
        source_run_status=t['status'],scope='Numerical equivalence only; independent from protocol/call/exit gates')

def compare(native,test):
    assert native[1]['status']==test[1]['status']=='PASS'
    td,t=test;report=numerical_checks(native,test)
    h.save_json(td/'native-comparison.json',report);h.mirror(td);print('COMPARE '+json.dumps(report),flush=True);return report

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('phase',choices=['probe','negative','direct','app-smoke','apps']);a=p.parse_args()
    h.ROOT.mkdir(parents=True,exist_ok=True)
    try:
        hybrid.start(512,True)
        if a.phase=='probe':
            _,r=probe();assert r['status']=='PASS' and r['call_validation']['status']=='PASS'
        elif a.phase=='negative':
            for case in ['missing_optin','device_scalar','second_thread','stream_capture','graph_launch']:
                _,r=probe(script='cublas_negative_fixture.py',extra=['--case',case]);assert r['status']=='PASS' and r['call_validation']['status']=='PASS'
        elif a.phase=='direct':
            for backend in ['native','nixie']:
                _,r=probe(backend=backend,script='cublas_direct_positive.py',extra=['--backend',backend]);assert r['status']=='PASS' and r['call_validation']['status']=='PASS'
            hybrid.start(None,False,True)
            _,r=probe();assert r['status']=='PASS' and r['call_validation']['status']=='PASS'
        else:
            for seed in ([20] if a.phase=='app-smoke' else [20,21,22]):
                args=dict(seed=seed,steps=512 if a.phase=='app-smoke' else 4096,requests=4 if a.phase=='app-smoke' else 24)
                n=app_case('native',**args);assert n[1]['status']=='PASS'
                t=app_case('nixie',**args);assert compare(n,t)['status']=='PASS'
    finally:
        hybrid.start(None,False,False)
