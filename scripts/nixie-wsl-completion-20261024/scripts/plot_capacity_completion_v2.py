"""Static, exportable figures from the final explicit design and audited aggregate.

Import and data preparation are lightweight CPU-only. matplotlib is imported
only by render(), which must run after all GPU timing cohorts have ended.
"""
import argparse
from collections import Counter,defaultdict
import hashlib
import json
import math
from pathlib import Path
import statistics

CAPACITY_POLICIES=['native-concurrent','native-admission','temporal-tuned','hybrid-tuned']
MIXED_POLICIES=['native-llm-solo','native-admission','temporal','hybrid']
COMPARISONS={'CAPACITY_V2_SUPPORTED':None,'MIXED_REQUEST24_V1':24,'MIXED_WINDOW48_V1':48}
LABELS={'native-concurrent':'Native concurrent','native-admission':'Native FIFO',
        'temporal-tuned':'Nixie Temporal','hybrid-tuned':'Nixie Hybrid',
        'native-llm-solo':'Foreground only','temporal':'Nixie Temporal','hybrid':'Nixie Hybrid'}
COLORS={'native-concurrent':'#6A5ACD','native-admission':'#2B6CB0','temporal-tuned':'#CB6B27',
        'hybrid-tuned':'#198566','native-llm-solo':'#747A83','temporal':'#CB6B27','hybrid':'#198566'}


def read(path):return json.loads(Path(path).read_text(encoding='utf-8-sig'))
def receipt(path):
    path=Path(path)
    return dict(path=str(path),sha256=hashlib.sha256(path.read_bytes()).hexdigest(),bytes=path.stat().st_size)
def finite(value):return type(value) in (int,float) and math.isfinite(value)


def planned_items(plan):
    if 'planned_order' in plan:return plan['planned_order']
    if plan.get('cohort_status')!='NOT_STARTED':raise ValueError('Started plotting cohort lacks explicit planned order')
    phase=plan['phase']
    if phase.startswith('mixed'):
        policies=MIXED_POLICIES[:2] if phase=='mixed-native' else MIXED_POLICIES[2:]
        result=[dict(arrival=a,policy=p,repeat=r) for a in ('uniform','burst') for p in policies for r in range(3)]
    else:
        policies=CAPACITY_POLICIES[:2] if phase=='native' else CAPACITY_POLICIES[2:]
        result=[dict(width=w,policy=p,seed=s) for w in plan['requested_widths'] for p in policies for s in (41,43,45)]
    if len(result)!=plan['planned_attempts']:raise ValueError('Unexecuted cohort denominator differs from reduced-scope design')
    return result


def payload(design,aggregate,comparison_set):
    if comparison_set not in COMPARISONS:raise ValueError('An explicit supported comparison set is required')
    requests=COMPARISONS[comparison_set]
    if design.get('errors') or aggregate.get('errors'):
        raise ValueError('Refusing figures from a design/aggregate with input-integrity errors')
    designs={g['name']:g for g in design['groups']};rows={r['run_id']:r for r in aggregate['runs']}
    buckets={};cohorts=[];identities=defaultdict(set)
    for group in aggregate['groups']:
        plan=designs[group['name']]
        if plan.get('comparison_set')!=comparison_set:continue
        if plan.get('monitor_cohort')!='PERSISTENT_NVML_V2' or plan.get('phase') not in ('native','nixie','mixed-native','mixed-nixie'):continue
        if group.get('errors') or plan.get('errors'):
            raise ValueError('Relevant plotting cohort contains unresolved evidence errors')
        phase=plan['phase'];mixed=phase.startswith('mixed');kind='mixed' if mixed else 'capacity'
        configurations={}
        for config_cell in group.get('configuration_cells',[]):
            signature=json.dumps(config_cell['configuration'],sort_keys=True)
            for run_id in config_cell['run_ids']:
                if run_id in configurations:raise ValueError('Run belongs to multiple aggregate configuration cells')
                configurations[run_id]=(signature,config_cell['configuration'])
        status=group.get('cohort_status');allowed=(status=='PASS' and group.get('performance_summary_allowed') is True)
        cohorts.append(dict(name=group['name'],phase=phase,status=status,planned=group['planned_attempts'],
            attempted=group['requested_attempts'],unexecuted=group.get('unexecuted_plan_count',0),performance_allowed=allowed))
        for item in planned_items(plan):
            axis=item.get('arrival') if mixed else item.get('width');policy=item['policy']
            key=(kind,str(axis),policy)
            cell=buckets.setdefault(key,dict(kind=kind,axis=axis,policy=policy,planned=0,points=[],status_counts=Counter(),censored_pass=0,cohorts=[],configuration=None))
            cell['planned']+=1
            if group['name'] not in cell['cohorts']:cell['cohorts'].append(group['name'])
        for entry in group['entries']:
            row=rows[entry['run_id']];axis=row.get('arrival_pattern') if mixed else row['width'];key=(kind,str(axis),row['policy'])
            if key not in buckets:raise ValueError('Attempt is absent from predeclared plot cell: '+str(key))
            cell=buckets[key];cell['status_counts'][entry['source_status']]+=1
            eligible=allowed and entry.get('eligible') is True
            if entry['source_status']=='PASS' and not eligible:cell['censored_pass']+=1
            if not eligible:continue
            if row['run_id'] not in configurations:raise ValueError('Eligible run lacks an aggregate configuration cell')
            signature,configuration=configurations[row['run_id']]
            if cell['configuration'] is not None and json.dumps(cell['configuration'],sort_keys=True)!=signature:
                raise ValueError('Plot cell would merge distinct aggregate configurations: '+str(key))
            cell['configuration']=configuration
            if (row.get('steps'),row.get('batch'))!=((32 if mixed else 64),128):
                raise ValueError('Plot workload steps/batch differ from frozen scope')
            expected_jobs=0 if mixed and row['policy']=='native-llm-solo' else 2
            if row.get('jobs')!=expected_jobs:raise ValueError('Plot training-job count differs from workload label')
            if mixed and (row.get('interval_ms')!={'uniform':1000,'burst':4000}.get(axis) or row.get('seed')!=20):
                raise ValueError('Mixed arrival interval or fixed background seed changed')
            if not mixed and (row.get('width') not in (8192,10240) or row.get('seed') not in (41,43,45)):
                raise ValueError('Capacity plot cannot import unmeasured high width or nonfinal seed')
            monitor=row.get('monitor_identity') or {}
            if monitor.get('cohort')!='PERSISTENT_NVML_V2' or not row.get('monitor_identity_sha256'):
                raise ValueError('Eligible run lacks the required monitor identity')
            if not row.get('build_identity_sha256') or not row.get('worker_sha256'):
                raise ValueError('Eligible comparison lacks build/worker identity')
            identities[kind].add((row['monitor_identity_sha256'],row['build_identity_sha256'],
                row['worker_sha256'],row.get('llm_worker_sha256') or 'NO_FOREGROUND_WORKER'))
            point=dict(run_id=row['run_id'],seed=row.get('seed'),makespan_s=entry.get('application_makespan_s'),
                       validation=entry.get('validation_receipt'),worker_sha256=row.get('worker_sha256'),
                       monitor_identity_sha256=row['monitor_identity_sha256'],build_identity_sha256=row.get('build_identity_sha256'))
            if not finite(point['makespan_s']):raise ValueError('Eligible run lacks finite full application makespan')
            if mixed:
                latencies=(entry.get('foreground') or {}).get('latency_ms',{})
                for metric in ('ttft_ms','tpot_ms','queue_ms'):
                    value=latencies.get(metric,{}).get('p95')
                    if not finite(value):raise ValueError('Missing per-run p95 '+metric)
                    point[metric]=value
                point['requests']=row.get('requests');point['interval_ms']=row.get('interval_ms')
                if point['requests']!=requests:raise ValueError('Mixed request count differs from explicitly selected comparison set')
            cell['points'].append(point)
    for kind,versions in identities.items():
        if len(versions)>1:raise ValueError('Refusing to pool different monitor/build/worker identities in '+kind+' comparison')
    cells=[]
    for key,cell in sorted(buckets.items()):
        attempted=sum(cell['status_counts'].values())
        if attempted>cell['planned']:raise ValueError('More attempts than declared plot cell budget')
        cell['unexecuted']=cell['planned']-attempted;cell['status_counts']=dict(cell['status_counts'])
        cell['eligible']=len(cell['points']);cell['medians']={metric:statistics.median([p[metric] for p in cell['points']])
            for metric in (('makespan_s','ttft_ms','tpot_ms','queue_ms') if cell['kind']=='mixed' else ('makespan_s',)) if cell['points']}
        cells.append(cell)
    return dict(schema='capacity-figures-v2-explicit-comparison',comparison_set=comparison_set,requests_per_run=requests,
        cohorts=cohorts,cells=cells,identity_groups={k:sorted(v) for k,v in identities.items()},
        blocked_width=12288,blocked_reason='BLOCKED_MONITOR_PRECONDITION; no interpolation or capacity claim',
        capacity_scope='Two real training jobs; 64 steps each, disjoint final seed pairs 41/42, 43/44, 45/46; all startup/queue/hold/evaluation/hash overhead included.',
        mixed_scope=f'Fresh-process repeats of fixed arrival/data. Background seeds 20/21 overlap tuning, not a fully held-out training test. Per-run p95 uses {requests} requests; no pooled tail or P99/significance claim.',
        budget_scope='Native free-minus-1GiB admission and Nixie 4096MiB managed VMM budget are not the same physical hard cap.',
        cache_scope='Old cache-control timings excluded. Cache cooperation with serial compute is a separate mechanism control.',
        foreground_only_scope='Foreground-only runs have no training jobs and are a latency reference, not a same-total-workload speedup baseline.')


def tally(cell):
    if cell is None:return 'not planned'
    parts=[f"{cell['eligible']}/{cell['planned']} plotted"]
    for status,label in [('NOT_RUN_SAFETY','refused'),('FAIL','failed')]:
        if cell['status_counts'].get(status):parts.append(str(cell['status_counts'][status])+' '+label)
    if cell['censored_pass']:parts.append(str(cell['censored_pass'])+' excluded source PASS')
    if cell['unexecuted']:parts.append(str(cell['unexecuted'])+' unexecuted')
    return ', '.join(parts)


def draw_points(ax,x,cell,metric,color):
    if not cell or not cell['points']:return
    points=cell['points'];offsets=[(i-(len(points)-1)/2)*.045 for i in range(len(points))]
    ax.scatter([x+v for v in offsets],[p[metric] for p in points],s=35,c=color,alpha=.83,zorder=3)
    median=cell['medians'][metric];ax.plot([x-.085,x+.085],[median,median],c=color,lw=3,zorder=4)


def render(data,output):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D
    output=Path(output);output.mkdir(parents=True,exist_ok=False)
    plt.rcParams.update({'font.family':'DejaVu Sans','font.size':10,'axes.spines.top':False,'axes.spines.right':False,
                         'pdf.fonttype':42,'figure.facecolor':'white','axes.grid':False})
    cells={(c['kind'],str(c['axis']),c['policy']):c for c in data['cells']}
    files=[]
    def save(fig,stem):
        for extension in ('png','pdf'):
            path=output/(stem+'.'+extension);fig.savefig(path,dpi=180,bbox_inches='tight');files.append(receipt(path))
        plt.close(fig)
    if data['comparison_set']=='CAPACITY_V2_SUPPORTED':
        fig,ax=plt.subplots(figsize=(12,7.7));fig.subplots_adjust(bottom=.42,top=.81)
        offsets=[-.27,-.09,.09,.27]
        for x,width in enumerate((8192,10240)):
            for offset,policy in zip(offsets,CAPACITY_POLICIES):
                draw_points(ax,x+offset,cells.get(('capacity',str(width),policy)),'makespan_s',COLORS[policy])
        ax.axvspan(1.63,2.37,color='#ECEFF2',zorder=0)
        ax.text(2,.53,'BLOCKED\nmonitor precondition\nnot measured',ha='center',va='center',transform=ax.get_xaxis_transform(),color='#5C6570')
        ax.set_xlim(-.5,2.5);ax.set_ylim(bottom=0);ax.set_xticks([0,1,2],['W8192','W10240','W12288'])
        ax.set_ylabel('Arrival to all work completed (seconds)');ax.grid(axis='y',color='#E7EAEE',zorder=0)
        fig.suptitle('WSL capacity control: all completed seed pairs and median',x=.125,y=.98,ha='left',weight='bold',fontsize=14)
        handles=[Line2D([0],[0],marker='o',linestyle='-',color=COLORS[p],label=LABELS[p]) for p in CAPACITY_POLICIES]
        fig.legend(handles=handles,loc='upper center',bbox_to_anchor=(.52,.92),ncol=4,frameon=False)
        table_rows=[[LABELS[p]]+[tally(cells.get(('capacity',str(w),p))) for w in (8192,10240)] for p in CAPACITY_POLICIES]
        table=ax.table(cellText=table_rows,colLabels=['Policy','W8192 denominator','W10240 denominator'],bbox=[0,-.68,1,.50],cellLoc='left')
        table.auto_set_font_size(False);table.set_fontsize(8.8)
        fig.text(.07,.025,'PERSISTENT_NVML_V2 only. Dots: all eligible pairs; horizontal marks: median. Refusal is not measured OOM.\nAll startup, queue, hold, evaluation and hashing included. Native admission and Nixie managed budgets differ.',fontsize=9,color='#4A5560')
        save(fig,'capacity-v2-completion')
    blocked_mixed=data['comparison_set']=='MIXED_WINDOW48_V1' and not any(c['points'] for c in data['cells'])
    if blocked_mixed:
        fig,ax=plt.subplots(figsize=(11,5.5));ax.axis('off')
        ax.set_title('48-request mixed comparison: precondition not met',loc='left',weight='bold',pad=20)
        ax.text(0,.86,'BLOCKED_WINDOW_PRECONDITION',transform=ax.transAxes,weight='bold',fontsize=14,color='#8C4328')
        ax.text(0,.72,'Fixed-horizon pilot did not observe request service while both full training states were live.\nNo formal timing points were executed; no performance curves are inferred.',transform=ax.transAxes,fontsize=11)
        values=[[LABELS[p]]+[tally(cells.get(('mixed',a,p))) for a in ('uniform','burst')] for p in MIXED_POLICIES]
        table=ax.table(cellText=values,colLabels=['Policy','Uniform arrivals','Burst arrivals'],bbox=[0,.18,1,.42],cellLoc='left')
        table.auto_set_font_size(False);table.set_fontsize(10)
        ax.text(0,.02,'MIXED_WINDOW48_V1: 24 prospective formal points retained as blocked.\nPilot and later priority diagnostic are separate, non-performance cohorts.',transform=ax.transAxes,fontsize=10,color='#4A5560')
        save(fig,'mixed-window48-blocked')
    for pattern in (() if data['comparison_set']=='CAPACITY_V2_SUPPORTED' or blocked_mixed else ('uniform','burst')):
        fig,axes=plt.subplots(2,2,figsize=(12,8.5));fig.subplots_adjust(bottom=.24,top=.84,hspace=.65,wspace=.29)
        metrics=[('ttft_ms','Per-run foreground TTFT p95 (ms)'),('tpot_ms','Per-run foreground TPOT p95 (ms)'),
                 ('queue_ms','Per-run foreground queue p95 (ms)'),('makespan_s','Arrival to all work completed (s)')]
        for ax,(metric,label) in zip(axes.flat,metrics):
            for x,policy in enumerate(MIXED_POLICIES):
                cell=cells.get(('mixed',pattern,policy));draw_points(ax,x,cell,metric,COLORS[policy])
                ax.text(x,-.20,tally(cell).replace(', ','\n').replace('excluded source PASS','excluded\nsource PASS'),transform=ax.get_xaxis_transform(),ha='center',va='top',fontsize=7.7)
            values=[p[metric] for policy in MIXED_POLICIES for p in (cells.get(('mixed',pattern,policy)) or {}).get('points',[])]
            ax.set_xticks(range(4),[LABELS[p].replace(' ','\n',1) for p in MIXED_POLICIES]);ax.set_ylim(0,max(values)*1.12 if values and max(values)>0 else 1)
            ax.set_ylabel(label);ax.grid(axis='y',color='#E7EAEE');ax.set_xlim(-.5,3.5)
        fig.suptitle('WSL foreground + two real training jobs: '+pattern+' arrivals',x=.07,ha='left',weight='bold',fontsize=14)
        fig.text(.07,.88,f"{data['comparison_set']}: run points + median; each p95 uses {data['requests_per_run']} requests.",fontsize=10)
        fig.text(.07,.035,'PERSISTENT_NVML_V2 only. Fixed background seeds 20/21 overlap tuning: exploratory, not fully held-out.\nForeground-only has no training and is a latency reference. Full makespan includes all training, queue and evaluation/hash work.\nExcluded source PASS did not pass independent/phase coverage gates.\nNo P99, significance, stable-tail, or physical-capacity advantage claim.',fontsize=9,color='#4A5560')
        save(fig,'mixed-v2-'+pattern)
    (output/'figure-data.json').write_text(json.dumps(data,indent=2)+'\n')
    files.append(receipt(output/'figure-data.json'))
    (output/'figure-manifest.json').write_text(json.dumps(dict(files=files,render_script=receipt(Path(__file__))),indent=2)+'\n')
    return files


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--design',type=Path,required=True)
    parser.add_argument('--aggregate',type=Path,required=True);parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--comparison-set',choices=list(COMPARISONS),required=True)
    args=parser.parse_args();data=payload(read(args.design),read(args.aggregate),args.comparison_set)
    data['input_receipts']=[receipt(args.design),receipt(args.aggregate)]
    print(json.dumps(dict(files=render(data,args.output))))
