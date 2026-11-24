"""Bounded native pilots with externally recorded arrivals and independent restarts."""
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
import hashlib,json,os,random,shutil,subprocess,time,sys,statistics
ROOT=Path('/home/biubiu/nixie-experiments/gap-study-20261023');MIRROR=Path(__file__).resolve().parent.parent
APPS=ROOT/'apps';PY=APPS/'venv/bin/python';WORKER=Path(__file__).with_name('real_app_worker.py')
ENV={k:v for k,v in os.environ.items() if not k.startswith('NIXIE_') and k!='LD_PRELOAD'}
ENV.update(LD_LIBRARY_PATH='/usr/lib/wsl/lib',CUBLAS_WORKSPACE_CONFIG=':4096:8',TOKENIZERS_PARALLELISM='false',
    HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',PYTHONDONTWRITEBYTECODE='1',OMP_NUM_THREADS='1',OPENBLAS_NUM_THREADS='1')
def save(p,v):p.parent.mkdir(parents=True,exist_ok=True);p.write_text(json.dumps(v,indent=2,ensure_ascii=False)+'\n')
def stamp():return datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y%m%d-%H%M%S-%f')
def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def setup():
    # Windows public HTTPS succeeded after WSL DNS failed. Preserve both receipts.
    for sub in ('models','data'):shutil.copytree(MIRROR/'apps'/sub,APPS/sub,dirs_exist_ok=True)
    meta=json.loads((MIRROR/'apps/setup/pythia-hub-api.json').read_text());rev=meta['sha'];model=APPS/'models/pythia-14m'/rev
    assets=[]
    for f in sorted(model.iterdir()):
        entry=next(x for x in meta['siblings'] if x['rfilename']==f.name);sha=digest(f);expected=entry.get('lfs',{}).get('sha256')
        if expected:assert sha==expected
        assets.append(dict(file=f.name,bytes=f.stat().st_size,sha256=sha,hub_lfs_sha256=expected))
    manifest=dict(model_id='EleutherAI/pythia-14m',revision=rev,license=meta['cardData']['license'],model_dir=str(model),assets=assets,
        scope='Small real application feasibility pilot; not representative physical-capacity pressure')
    save(APPS/'model-manifest.json',manifest);save(MIRROR/'apps/model-manifest.json',manifest)
    data=dict(dataset='MNIST',source='torchvision v0.24.0 official resource mirror and MD5 verified in Windows download receipts',
        files=[dict(file=f.name,sha256=digest(f),bytes=f.stat().st_size) for f in sorted((APPS/'data/mnist').iterdir())])
    save(APPS/'data-manifest.json',data);save(MIRROR/'apps/data-manifest.json',data)
    subprocess.run([str(PY),'-m','py_compile',str(WORKER)],check=True,env=ENV)
    r=subprocess.run([str(PY),'-c','from transformers import GPTNeoXForCausalLM,AutoTokenizer; import torch; print(torch.__version__)'],env=ENV,capture_output=True,text=True,timeout=60)
    (MIRROR/'apps/setup/real-app-import.log').write_text(r.stdout+r.stderr);assert r.returncode==0,r.stderr
    save(MIRROR/'apps/setup/setup-recovery.json',dict(status='PASS',method='Windows HTTPS public assets, hash-verified WSL copy',date=stamp(),original_dns_failure_retained=True))
def resource():
    cmd=['nvidia-smi','--query-gpu=uuid,memory.total,memory.used,memory.free,utilization.gpu','--format=csv,noheader,nounits']
    r=subprocess.run(cmd,capture_output=True,text=True,timeout=5,env=ENV);assert r.returncode==0
    fields=r.stdout.strip().split(',');mem=dict(line.split(':',1) for line in Path('/proc/meminfo').read_text().splitlines())
    out=dict(monotonic_ns=time.monotonic_ns(),wall_ns=time.time_ns(),gpu_uuid=fields[0].strip(),total_mib=int(fields[1]),used_mib=int(fields[2]),free_mib=int(fields[3]),utilization_percent=fields[4].strip(),mem_available_kib=int(mem['MemAvailable'].split()[0]))
    assert out['free_mib']>=1024 and out['mem_available_kib']>=768*1024,'Resource floor reached'
    return out
def case(mode,seed,requests=24,steps=4096):
    d=ROOT/'real-app-runs'/f'{stamp()}-{mode}-seed{seed}';d.mkdir(parents=True)
    kinds=['llm','train'] if mode=='pair' else ['train'] if mode in ('train-solo','train-resume') else ['llm']
    initial=resource();meta=dict(schema_version='native-real-app-pilot-v1',run_id=d.name,mode=mode,seed=seed,date_timezone='Asia/Shanghai',
        evidence_status='RUNNING',backend='native',nixie=False,mps=False,physical_pressure=False,source_sha256=digest(WORKER),
        model=json.loads((APPS/'model-manifest.json').read_text()),data=json.loads((APPS/'data-manifest.json').read_text()),
        initial_resources=initial,steps=steps,requests=requests if 'llm' in kinds else 0,arrival_process='External controller; timestamp before JSONL write; queued FIFO; fixed random seed',
        arrival_rate_requests_s=4,output_tokens=16,training='MNIST MLP 784-256-128-10, Adam .001, batch128, deterministic; separate train-resume correctness cohort reloads halfway',
        scope='Uninstrumented native feasibility and state-correctness pilot. No application safety claim under Nixie.',slo=SLO)
    save(d/'metadata.json',meta);children=[];logs=[];records=[];arrivals=[]
    rng=random.Random(seed);offset=0
    for i in range(requests):
        if i:offset+=rng.expovariate(4)
        arrivals.append(dict(request_id=i,prompt_id=rng.randrange(4),offset_ns=int(offset*1e9)))
    save(d/'arrival-design.json',arrivals)
    try:
        for kind in kinds:
            argv=[str(PY),'-u',str(WORKER),'--kind',kind,'--run-dir',str(d),'--assets',str(APPS),'--seed',str(seed),'--steps',str(steps)]
            if mode=='train-resume' and kind=='train':argv+=['--resume-half']
            log=(d/f'{kind}.log').open('w');logs.append(log);proc=subprocess.Popen(argv,stdout=log,stderr=subprocess.STDOUT,env=ENV,start_new_session=True)
            children.append((kind,proc,argv));print('REAL_START '+d.name+' '+kind,flush=True)
        deadline=time.monotonic()+90
        while not all((d/(k+'.ready.json')).exists() for k in kinds):
            if any(p.poll() is not None for k,p,cmd in children):raise RuntimeError('Worker failed before ready')
            if time.monotonic()>deadline:raise TimeoutError('ready timeout')
            time.sleep(.05)
        go=time.monotonic_ns();save(d/'go.json',dict(monotonic_ns=go,requests=requests))
        next_sample=0;index=0;deadline=time.monotonic()+120
        with (d/'arrivals.jsonl').open('w') as f:
            while any(p.poll() is None for k,p,cmd in children):
                now=time.monotonic_ns()
                while 'llm' in kinds and index<len(arrivals) and now>=go+arrivals[index]['offset_ns']:
                    a=arrivals[index];event=dict(request_id=a['request_id'],prompt_id=a['prompt_id'],arrival_ns=time.monotonic_ns(),scheduled_ns=go+a['offset_ns'])
                    f.write(json.dumps(event)+'\n');f.flush();index+=1
                if time.monotonic()>=next_sample:
                    records.append(resource());next_sample=time.monotonic()+1
                if time.monotonic()>deadline:raise TimeoutError('application deadline exceeded')
                if any(p.poll() not in (None,0) for k,p,cmd in children):raise RuntimeError('application failed')
                time.sleep(.001)
        codes={k:p.wait() for k,p,cmd in children};assert all(x==0 for x in codes.values())
        result=dict(status='PASS',exit_codes=codes,resources=records,commands={k:cmd for k,p,cmd in children})
        for k in kinds:result[k]=json.loads((d/(k+'.result.json')).read_text())
        if 'llm' in result:
            rr=result['llm']['requests'];assert len(rr)==requests and len({x['request_id'] for x in rr})==requests
            result['llm']['slo_denominator']=requests
            result['llm']['slo_met']={name:sum(x['ttft_ms']<=lim for x in rr) for name,lim in SLO.items()}
        meta.update(evidence_status='MEASURED',status='PASS')
    except Exception as error:
        result=dict(status='FAIL',error=repr(error));meta.update(status='FAIL',evidence_status='MEASURED_FAILED')
        for k,p,cmd in children:
            if p.poll() is None:p.terminate()
        for k,p,cmd in children:
            try:p.wait(timeout=5)
            except subprocess.TimeoutExpired:p.kill();p.wait()
    finally:
        for f in logs:f.close()
        result['exit_codes']={k:p.poll() for k,p,cmd in children};save(d/'results.json',result);save(d/'metadata.json',meta)
        shutil.copytree(d,MIRROR/'real-app-runs'/d.name,dirs_exist_ok=True)
    print('REAL_RESULT '+json.dumps(dict(path=str(d),status=result['status'],exit_codes=result['exit_codes'])),flush=True)
    if result['status']!='PASS':raise RuntimeError(result)
    return d,result
SLO={}
if __name__=='__main__':
    setup()
    _,cal=case('calibration',17,requests=12)
    v=sorted(x['ttft_ms'] for x in cal['llm']['requests']);p95=v[int(.95*(len(v)-1))]
    SLO={'relative_2x_calibration_p95_ms':2*p95,'relative_4x_calibration_p95_ms':4*p95}
    design=dict(status='FROZEN_BEFORE_EVALUATION',calibration_seed=17,evaluation_seeds=[20,21,22],slo=SLO,calibration_percentile_method='lower order statistic floor(.95*(n-1))',
        requests_per_eval_run=24,note='Pilot only; 12-request SLO calibration and 24 requests/run are insufficient for stable P99')
    save(ROOT/'configs/real-app-design.json',design);save(MIRROR/'configs/real-app-design.json',design)
    summary=[]
    for seed in (20,21,22):
        order=['llm-solo','train-solo','pair','train-resume'];random.Random(seed+100).shuffle(order);rr={}
        for mode in order:
            d,r=case(mode,seed);rr[mode]=(d,r)
        solo=rr['train-solo'][1]['train'];pair=rr['pair'][1]['train']
        tokens=lambda r:{x['request_id']:x['generated_token_ids'] for x in r['llm']['requests']}
        resumed=rr['train-resume'][1]['train']
        check=dict(seed=seed,train_full_model_optimizer_state_identical=solo['final_state_sha256']==pair['final_state_sha256']==resumed['final_state_sha256'],
            llm_all_generated_tokens_identical=tokens(rr['llm-solo'][1])==tokens(rr['pair'][1]),checkpoint_restored=resumed['resumed_half'],
            run_ids={k:v[0].name for k,v in rr.items()})
        summary.append(check);save(ROOT/'real-app-validation.json',summary);save(MIRROR/'real-app-validation.json',summary)
        assert all(check[k] for k in ['train_full_model_optimizer_state_identical','llm_all_generated_tokens_identical','checkpoint_restored']),check
    print('REAL_APPLICATION_PILOT_PASS seeds=3',flush=True)
