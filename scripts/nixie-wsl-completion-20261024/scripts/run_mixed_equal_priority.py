"""Attribution-only equal-priority control; not a formal performance cohort. Original runner stays frozen. Import is CPU-only; daemon is never started here."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
import traceback

import launcher as h
from capacity_math import mlp_sizes, safety_admission
from run_cublas import APPS, PY, capture_daemon, environment, finish_daemon


def arrival_design(requests=24, pattern='uniform', interval_ms=1000):
    if type(requests) is not int or not 1 <= requests <= 96:
        raise ValueError('requests must be 1..96')
    if pattern not in {'uniform', 'burst'} or not 10 <= interval_ms <= 5000:
        raise ValueError('unsupported arrival pattern/interval')
    rows = [dict(request_id=i, prompt_id=i % 4,
                 offset_ns=int((i if pattern == 'uniform' else i // 4) * interval_ms * 1e6))
            for i in range(requests)]
    if rows[-1]['offset_ns'] > 60_000_000_000:
        raise ValueError('arrival horizon exceeds 60s within existing 90s LLM deadline')
    return rows


def publish_arrivals(folder, design, epoch, cancel, outcome):
    """Independent clock publisher; controller commands cannot shift arrivals."""
    try:
        with (folder/'arrivals.jsonl').open('x') as handle:
            for row in design:
                scheduled = epoch + row['offset_ns']
                while True:
                    remaining = (scheduled-time.monotonic_ns()) / 1e9
                    if remaining <= 0:
                        break
                    if cancel.wait(min(remaining, .01)):
                        return
                if cancel.is_set():
                    return
                emitted = time.monotonic_ns()
                # External arrival is the frozen clock, including publication
                # jitter in e2e. Actual visibility is separately retained.
                item = dict(request_id=row['request_id'], prompt_id=row['prompt_id'],
                            arrival_ns=scheduled, scheduled_ns=scheduled, emitted_ns=emitted)
                handle.write(json.dumps(item)+'\n'); handle.flush()
                outcome['emitted'] += 1
    except BaseException as exc:
        outcome['error'] = repr(exc)


def physical():
    value = h.resources()
    if value['mem_available_bytes'] < 1536*h.MIB:
        raise RuntimeError('RAM safety floor 1536MiB reached')
    return value


def should_set_batch_priority(stage, job, configured):
    # Stage 1 precedes the first layer.cuda(): the sidecar may not yet have
    # registered a CUDA client. Stage 2 follows its completed CUDA sync.
    return stage >= 2 and job not in configured


def require_training_priorities(stage, job, configured):
    if stage >= 4 and not {'llm', job}.issubset(configured):
        raise RuntimeError('Foreground and '+job+' priorities must be confirmed before its first optimizer step')


def runtime_configuration_error(policy, config, cap):
    expected_active = {'temporal':1, 'hybrid':2}.get(policy)
    if expected_active is not None and (config.get('global_residency_budget_bytes') != cap*h.MIB
                                       or config.get('hybrid_max_active') != expected_active):
        return f'CONFIGURATION_REJECTED: root must configure matching cap and max_active={expected_active}'
    return None


def case(policy='native-llm-solo', width=8192, steps=32, requests=24, seed=20,
         arrival_pattern='uniform', interval_ms=1000, solo_increment=None, cap=4096):
    if policy not in {'native-llm-solo', 'native-admission', 'temporal', 'hybrid'}:
        raise ValueError('unsupported mixed policy')
    if width not in {4096, 8192, 10240, 12288} or not 1 <= steps <= 128:
        raise ValueError('outside bounded, separately calibrated workload range')
    jobs = 0 if policy == 'native-llm-solo' else 2
    backend = 'nixie' if policy in {'temporal', 'hybrid'} else 'native'
    if jobs and (type(solo_increment) is not int or solo_increment <= 0):
        raise ValueError('mixed training requires measured Native solo_increment bytes')
    design = arrival_design(requests, arrival_pattern, interval_ms)
    d = h.ROOT/'mixed-capacity-runs'/(h.stamp()+f'-{policy}-w{width}-s{seed}-n{jobs}')
    d.mkdir(parents=True)
    cfg, offsets = capture_daemon()
    before = physical(); began = time.monotonic_ns()
    encoded_design = json.dumps(design, sort_keys=True).encode()
    meta = dict(cohort='MIXED_REAL_STATE_CAPACITY_INSTRUMENTED', policy=policy, backend=backend,
        width=width, steps=steps, batch=128, jobs=jobs, seed=seed, requests=requests,
        arrival_pattern=arrival_pattern, interval_ms=interval_ms,
        arrival_trace_sha256=hashlib.sha256(encoded_design).hexdigest(),
        resources_before=before, warmup_start_ns=began, daemon=cfg,
        gpu_floor_bytes=1024*h.MIB, ram_floor_bytes=1536*h.MIB, max_seconds=180,
        requested_demand_bytes_each=solo_increment, demand_is_measured=jobs > 0,
        managed_budget_bytes=cap*h.MIB if backend=='nixie' else None,
        worker_sha256=hashlib.sha256((h.SCRIPTS/'capacity_worker.py').read_bytes()).hexdigest(),
        llm_worker_sha256=hashlib.sha256((h.SCRIPTS/'real_app_worker.py').read_bytes()).hexdigest(),
        runner_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        data_manifest=dict(path=str(APPS/'data-manifest.json'),sha256=hashlib.sha256((APPS/'data-manifest.json').read_bytes()).hexdigest()),
        model_manifest=dict(path=str(APPS/'model-manifest.json'),sha256=hashlib.sha256((APPS/'model-manifest.json').read_bytes()).hexdigest()),
        build=json.loads((h.ROOT/'build-manifest.json').read_text()), estimates=mlp_sizes(width),
        foreground_residency='Warm loaded throughout fixed request trace; unmodified worker exits after final request. Actual lifetime is reported.',
        priority_intent=dict(llm='interactive', train0='interactive', train1='interactive'),
        baseline_admission='Foreground warm resident plus one FIFO training job; later training remains queued even if a small concurrent fit is possible. Simple conservative capacity-admission baseline.',
        scope='Instrumented correctness/feasibility; no automatic hard capacity or GPU overlap claim')
    result = dict(status='FAIL', errors=[], workers={}, exit_codes={}, all_exit_codes={}, resource_samples=[])
    h.save_json(d/'arrival-design.json',design); h.save_json(d/'metadata.json',meta)
    configuration_error = runtime_configuration_error(policy,cfg,cap)
    if configuration_error:
        result['errors'].append(configuration_error)
        h.save_json(d/'results.json',result); h.mirror(d); return d,result
    # WSL registration/HostMem resources are monitored, not assumed hard-capped
    # from CLI hostmem base. Root records the actual burst configuration.
    projected_gpu = cap*h.MIB+384*h.MIB*(jobs+1) if backend=='nixie' else 768*h.MIB
    preflight = safety_admission(before['gpu_free_bytes'],before['mem_available_bytes'],
                                 projected_gpu,768*h.MIB*(jobs+1))
    meta['preflight'] = preflight; h.save_json(d/'metadata.json',meta)
    if not preflight['admit']:
        result.update(status='NOT_RUN_SAFETY',rejected_training_requests=jobs,rejected_llm_requests=requests,
                      reason='Predeclared GPU/RAM projection failed before any process launch')
        h.save_json(d/'results.json',result); h.mirror(d); return d,result
    children = {}; files = []; sampler = None; publisher = None
    cancel = threading.Event(); publish_result = dict(emitted=0)
    priority_set = set(); seen_stages = set(); launched = 0; continued = False
    next_sample = 0; epoch = None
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

    def sample():
        nonlocal next_sample
        if time.monotonic() >= next_sample:
            result['resource_samples'].append(dict(monotonic_ns=time.monotonic_ns(),**physical()))
            check_runtime_failure()
            next_sample = time.monotonic()+.3

    def set_priority(job, pid, level):
        if backend != 'nixie' or job in priority_set:
            return
        _, output = h.command(d,'priority-'+job,[h.NIXIE,'priority','set','--pid',str(pid),level])
        if 'Priority set successfully' not in output:
            raise RuntimeError('Priority command did not confirm success for '+job)
        priority_set.add(job)

    def spawn(job):
        nonlocal launched
        physical()
        if job == 'llm':
            argv = [PY,'-u',str(h.SCRIPTS/'real_app_worker.py'),'--kind','llm',
                    '--run-dir',str(d),'--assets',str(APPS),'--seed',str(seed),'--backend',backend]
        else:
            index = int(job.removeprefix('train'))
            argv = [PY,'-u',str(h.SCRIPTS/'capacity_worker.py'),'--job',job,
                    '--run-dir',str(d),'--assets',str(APPS),'--seed',str(seed+index),
                    '--backend',backend,'--width',str(width),'--steps',str(steps),
                    '--batch','128','--staged','--evaluation-samples','2048','--wait-seconds','170']
            if backend=='nixie': argv += ['--hold-after-first-step']
        if backend=='nixie': argv=[h.NIXIE,'run',*argv]
        f=(d/(job+'.log')).open('w'); files.append(f)
        admitted=time.monotonic_ns()
        children[job]=subprocess.Popen(argv,cwd=h.REPO,env=environment(backend),stdout=f,stderr=subprocess.STDOUT,start_new_session=True)
        with (d/'launch-commands.jsonl').open('a') as out:
            out.write(json.dumps(dict(job=job,pid=children[job].pid,argv=argv,arrival_ns=began if job=='llm' else epoch,admission_ns=admitted))+'\n')
        if job!='llm': launched += 1

    try:
        f=(d/'sampler.log').open('w'); files.append(f)
        sampler=subprocess.Popen([sys.executable,str(h.SCRIPTS/'sampler.py'),'--run-dir',str(d),'--nixie',h.NIXIE,
            '--interval','.3','--max-seconds','210'],env=h.ENV,stdout=f,stderr=subprocess.STDOUT,start_new_session=True)
        h.command(d,'git-diff',['git','diff','--no-ext-diff','HEAD'])
        spawn('llm'); ready_deadline=time.monotonic()+60
        while not (d/'llm.ready.json').exists():
            sample()
            if children['llm'].poll() is not None: raise RuntimeError('LLM failed before warm ready')
            if time.monotonic()>ready_deadline: raise TimeoutError('LLM warm ready deadline')
            time.sleep(.01)
        ready=json.loads((d/'llm.ready.json').read_text()); set_priority('llm',ready['pid'],'interactive')
        after_warm=physical(); meta['resources_after_foreground_warmup']=after_warm
        meta['foreground_sampled_initial_increment_bytes']=before['gpu_free_bytes']-after_warm['gpu_free_bytes']
        epoch=time.monotonic_ns(); meta.update(arrival_ns=epoch,external_arrivals={f'train{i}':epoch for i in range(jobs)})
        h.save_json(d/'metadata.json',meta); h.save_json(d/'go.json',dict(monotonic_ns=epoch,requests=requests))
        publisher=threading.Thread(target=publish_arrivals,args=(d,design,epoch,cancel,publish_result),daemon=True)
        publisher.start(); deadline=time.monotonic()+180
        while True:
            sample()
            if publish_result.get('error'): raise RuntimeError('Arrival publisher failed: '+publish_result['error'])
            if time.monotonic()>deadline: raise TimeoutError('Mixed cohort 180s deadline')
            for job,p in list(children.items()):
                if p.poll() not in (None,0): raise RuntimeError(f'{job} exit {p.returncode}')
                if job=='llm': continue
                for path in sorted(d.glob(job+'.stage-*.request.json')):
                    if path.name in seen_stages: continue
                    req=json.loads(path.read_text())
                    if backend=='nixie':
                        if should_set_batch_priority(req['stage'],job,priority_set):
                            set_priority(job,req['pid'],'interactive')
                        require_training_priorities(req['stage'],job,priority_set)
                    res=physical()
                    check=safety_admission(res['gpu_free_bytes'],res['mem_available_bytes'],
                        req['estimated_increment_bytes'] if backend=='native' else 0,req.get('estimated_host_transient_bytes',0))
                    h.save_json(d/path.name.replace('.request.json','.allow.json'),dict(allow=check['admit'],
                        monotonic_ns=time.monotonic_ns(),physical=res,check=check,mode='staged_actual_model'))
                    seen_stages.add(path.name)
                    if not check['admit']: raise RuntimeError('Training stage refused '+job)
            if launched<jobs:
                previous=f'train{launched-1}'
                advance=launched==0 or (children[previous].poll()==0 if backend=='native' else (d/(previous+'.first-step-ready.json')).exists())
                if advance:
                    res=physical()
                    admission=safety_admission(res['gpu_free_bytes'],res['mem_available_bytes'],
                        solo_increment if backend=='native' else 0,768*h.MIB)
                    with (d/'admission-decisions.jsonl').open('a') as out:
                        out.write(json.dumps(dict(job=f'train{launched}',monotonic_ns=time.monotonic_ns(),check=admission,physical=res))+'\n')
                    if not admission['admit']:
                        raise RuntimeError('One training job cannot safely join warm foreground')
                    spawn(f'train{launched}')
            if backend=='nixie' and launched==jobs and not continued:
                if all((d/(f'train{i}.first-step-ready.json')).exists() for i in range(jobs)):
                    for i in range(jobs): h.save_json(d/(f'train{i}.continue.json'),dict(monotonic_ns=time.monotonic_ns(),allow=True))
                    continued=True
            if launched==jobs and all(p.poll() is not None for p in children.values()): break
            time.sleep(.01)
        for job,p in children.items():
            value=json.loads((d/(job+'.result.json')).read_text())
            if p.returncode!=0 or value.get('success') is not True: raise RuntimeError('Missing successful result '+job)
            if job=='llm': result['llm']=value
            else: result['workers'][job]=value
        if result['llm']['completed']!=requests or publish_result['emitted']!=requests:
            raise RuntimeError('Foreground request denominator mismatch')
        result.update(status='PASS',completed_requests=jobs,completed_llm_requests=requests)
    except BaseException as exc:
        result['errors'].append(repr(exc)); (d/'launcher-error.log').write_text(traceback.format_exc()); (d/'stop').touch()
    finally:
        cancel.set()
        if publisher: publisher.join(timeout=2)
        result['arrival_publisher']=publish_result
        for job,p in children.items():
            if p.poll() is None:
                try: p.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    os.killpg(p.pid,signal.SIGTERM)
                    try: p.wait(timeout=10)
                    except subprocess.TimeoutExpired: result['errors'].append('Unresponsive owned job '+job)
            result['all_exit_codes'][job]=p.poll()
            if job=='llm': result['llm_exit_code']=p.poll()
            else: result['exit_codes'][job]=p.poll()
        (d/'sampler.stop').touch()
        if sampler:
            try: result['sampler_exit_code']=sampler.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(sampler.pid,signal.SIGTERM); result['sampler_exit_code']=sampler.wait(timeout=5)
        for f in files: f.close()
        finish_daemon(d,offsets); result['controller_finished_ns']=time.monotonic_ns()
        if result.get('llm') and len(result['workers'])==jobs:
            result['completion_ns']=max([result['llm']['monotonic_ns']]+[w['monotonic_ns'] for w in result['workers'].values()])
            result['arrival_to_all_done_s']=(result['completion_ns']-epoch)/1e9
        result['controller_total_s']=(result['controller_finished_ns']-began)/1e9
        if result['errors']: result['status']='FAIL'
        h.save_json(d/'results.json',result); h.mirror(d)
    print('MIXED_CAPACITY '+json.dumps(dict(path=str(d),status=result['status'],exit_codes=result['all_exit_codes'],errors=result['errors'])),flush=True)
    return d,result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('policy',choices=['native-llm-solo','native-admission','temporal','hybrid'])
    parser.add_argument('--width',type=int,default=8192); parser.add_argument('--steps',type=int,default=32)
    parser.add_argument('--requests',type=int,default=24); parser.add_argument('--seed',type=int,default=20)
    parser.add_argument('--arrival-pattern',choices=['uniform','burst'],default='uniform')
    parser.add_argument('--interval-ms',type=int,default=1000); parser.add_argument('--solo-increment',type=int)
    parser.add_argument('--cap',type=int,default=4096)
    arguments=vars(parser.parse_args()); folder,result=case(**arguments)
    raise SystemExit(0 if result['status'] in {'PASS','NOT_RUN_SAFETY'} else 1)
