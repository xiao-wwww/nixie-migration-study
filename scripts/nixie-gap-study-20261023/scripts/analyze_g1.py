"""Derive screening contrasts and server transcript intervals without pooling hosts."""
from pathlib import Path
import csv,json,statistics,re,hashlib,argparse
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
ROOT=Path(__file__).resolve().parent.parent
arg=argparse.ArgumentParser();arg.add_argument('--cohort',choices=['screen','clean'],default='screen');args=arg.parse_args()
OUT=ROOT/'analysis' if args.cohort=='screen' else ROOT/'analysis/clean';OUT.mkdir(exist_ok=True,parents=True)
def save(name,obj): (OUT/name).write_text(json.dumps(obj,indent=2,ensure_ascii=False)+'\n')
def csvwrite(name,rows):
    with (OUT/name).open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
rows=[]
for p in sorted((ROOT/'runs').iterdir()):
    if ('-g1clean-' in p.name)!=(args.cohort=='clean'):continue
    m=json.loads((p/'metadata.json').read_text());c=m.get('gap_factor_config')
    if not c:continue
    r=json.loads((p/'results.json').read_text());v=r['hybrid_validation']
    go=r['go_monotonic_ns'];end=max(x['monotonic_ns'] for x in r['task_results'])
    samples=[json.loads(x) for x in (p/'samples.jsonl').read_text().splitlines() if x.startswith('{')]
    first=min(x['wall_time_ns'] for x in samples);last=max(x['wall_time_ns'] for x in samples)
    setup=json.loads((ROOT/'apps/setup/setup-state.json').read_text())
    overlap=max(0,min(last,setup['end_wall_ns'])-max(first,setup['start_wall_ns']))
    rows.append(dict(run_id=p.name,**c,status=r['status'],makespan_s=(end-go)/1e9,
        migration_bytes_all=sum(v['migration_bytes_by_direction'].values()),whole_group_stops=v['quiescence_evidence']['whole_group_stops'],
        max_active_permissions=v['max_active_permissions'],two_cpu_permissions_s=v['two_active_cpu_permission_ns']/1e9,
        min_physical_free_mib=min(g['free_bytes'] for s in samples for g in s.get('gpus',[]))/2**20,
        max_registered_processes=max((d['procs'] for s in samples for d in s.get('nixie_status',{}).get('devices',[])),default=0),
        cpu_setup_overlap_s=overlap/1e9,device_overlap_status='UNMEASURED',physical_pressure=False))
assert len(rows)==30 and all(x['status']=='PASS' for x in rows)
csvwrite('attribution_runs.csv',rows)
groups={}
for r in rows:groups.setdefault((r['policy'],r['cap_mib'],r['sleep_ms']),[]).append(r)
summary=[]
for (policy,cap,sleep),rr in sorted(groups.items()):
    times=[r['makespan_s'] for r in rr]
    summary.append(dict(policy=policy,cap_mib=cap,sleep_ms=sleep,n=len(rr),median_s=statistics.median(times),min_s=min(times),max_s=max(times),
        median_migration_mib=statistics.median(r['migration_bytes_all']/2**20 for r in rr),runs_overlapping_cpu_setup=sum(r['cpu_setup_overlap_s']>0 for r in rr)))
csvwrite('attribution_summary.csv',summary)
lookup={(x['policy'],x['cap_mib'],x['sleep_ms']):x for x in summary}
contrasts=[]
for cap in (288,512):
    for sleep in (0,5):
        t=lookup[('temporal',cap,sleep)];h=lookup[('hybrid',cap,sleep)]
        contrasts.append(dict(cap_mib=cap,sleep_ms=sleep,temporal_median_s=t['median_s'],hybrid_median_s=h['median_s'],
            hybrid_makespan_reduction_percent=100*(1-h['median_s']/t['median_s']),
            temporal_copy_mib=t['median_migration_mib'],hybrid_copy_mib=h['median_migration_mib']))
csvwrite('attribution_contrasts.csv',contrasts)
fig,axes=plt.subplots(1,2,figsize=(10,4),sharey=True)
for ax,sleep in zip(axes,(0,5)):
    keys=[('native',None,sleep),('temporal',512,sleep),('hybrid',512,sleep),('temporal',288,sleep),('hybrid',288,sleep)]
    for i,k in enumerate(keys):
        vals=[x['makespan_s'] for x in groups[k]];med=statistics.median(vals)
        ax.bar(i,med,color=['#888888','#497cb5','#3a9b80','#497cb5','#3a9b80'][i],alpha=.8)
        ax.plot([i-.08,i,i+.08],vals,'k.',markersize=4)
    ax.set_xticks(range(5),['Native','T 512','H 512','T 288','H 288'],rotation=30)
    ax.set_title(f'Requested host sleep {sleep} ms');ax.set_ylabel('GO to final correctness completion (s)')
fig.suptitle(f'WSL {args.cohort}: 3 independent runs / cell; managed budgets in MiB')
fig.text(.5,.01,'T: 1 permit; H: 2 permits. Kernel overlap unmeasured. CPU setup overlap disclosed in CSV.',ha='center',fontsize=8)
fig.tight_layout(rect=[0,.04,1,.94])
for ext in ('png','pdf'):fig.savefig(OUT/f'attribution.{ext}',dpi=160)
plt.close(fig)
# The server exports contain text pasted by the user; no access to the .nsys-rep is implied.
raw=json.loads((ROOT/'server-checkpoint1/thread-export.json').read_text())
thread=json.loads(raw['content'][0]['text']);texts=[]
for turn in thread['turns']:
    for item in turn['items']:
        if item['type']=='userMessage':
            texts.extend(c['text'] for c in item.get('content',[]) if c.get('type')=='text')
trace=next(t for t in texts if 'CUDA GPU Trace' in t)
kernels=[]
for line in trace.splitlines():
    mm=re.match(r'\s*([\d,]+)\s+([\d,]+)\s+.*(process_[ab])\(',line)
    if mm:
        start,duration=(int(mm[i].replace(',','')) for i in (1,2))
        kernels.append(dict(kernel=mm[3],start_ns=start,duration_ns=duration,end_ns=start+duration,evidence_level='USER_PASTED_NSYS_TRACE'))
assert len(kernels)==12
csvwrite('server_checkpoint1_kernel_intervals.csv',kernels)
def union(rr):
    out=[]
    for a,b in sorted(rr):
        if out and a<=out[-1][1]:out[-1][1]=max(out[-1][1],b)
        else:out.append([a,b])
    return out
a=union([(k['start_ns'],k['end_ns']) for k in kernels if k['kernel']=='process_a'])
b=union([(k['start_ns'],k['end_ns']) for k in kernels if k['kernel']=='process_b'])
both=sum(max(0,min(y,v)-max(x,u)) for x,y in a for u,v in b)
busy=sum(y-x for x,y in union(a+b))
nomps=[405.985,247.771,725.260,488.870,298.300]
mps=[370.687,250.945,322.461,300.356,203.367]
server=dict(status='OBSERVED_IN_USER_PASTED_TRACE_RAW_REPORT_NOT_ACQUIRED',kernel_records=len(kernels),kernel_name_overlap_ns=both,
    kernel_busy_union_ns=busy,overlap_fraction_of_kernel_busy_union=both/busy,
    first_to_last_kernel_span_ns=max(k['end_ns'] for k in kernels)-min(k['start_ns'] for k in kernels),
    no_mps_elapsed_ms=nomps,mps_elapsed_ms=mps,no_mps_median_ms=statistics.median(nomps),mps_median_ms=statistics.median(mps),
    elapsed_median_reduction_percent=100*(1-statistics.median(mps)/statistics.median(nomps)),
    caveats=['Distinct kernel names are paired with two READY/DONE client logs, but raw PID/kernel mapping and source are not independently audited.',
    'Context 1 / stream 7 are shown for both names under MPS; they cannot alone identify client PID.',
    'No no-MPS device trace in received checkpoint; elapsed comparison alone does not establish concurrency.',
    'Single MPS profiled probe, not Nixie or Hybrid; no physical pressure or migration claim.',
    'Server and WSL are different hosts/GPU/software; measurements are never pooled.'])
save('server_checkpoint1_analysis.json',server)
fig,ax=plt.subplots(figsize=(10,2.7));base=min(k['start_ns'] for k in kernels)
for name,y in [('process_a',1),('process_b',0)]:
    ax.broken_barh([((k['start_ns']-base)/1e6,k['duration_ns']/1e6) for k in kernels if k['kernel']==name],(y-.25,.5),facecolors='#497cb5' if y else '#3a9b80')
ax.set_yticks([0,1],['process_b','process_a']);ax.set_xlabel('Device trace time from first kernel (ms)')
ax.set_title('Server checkpoint1: MPS, user-pasted Nsight CUDA trace')
fig.text(.5,.01,'12 kernel records. Original .nsys-rep/.sqlite and source have not been acquired. Not a Nixie result.',ha='center',fontsize=8)
fig.tight_layout(rect=[0,.05,1,1])
for ext in ('png','pdf'):fig.savefig(OUT/f'server_checkpoint1_timeline.{ext}',dpi=160)
print(json.dumps(dict(cases=len(rows),contrasts=contrasts,server=server),indent=2))
