"""Presentation-only views of immutable final phase-audit JSON; no runtime calls."""
import hashlib,json,sys
from pathlib import Path
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np

ROOT=Path('/home/biubiu/nixie-experiments/wsl-completion-20261024')
SOURCE=ROOT/'analysis/final-cohort-phases-v2/index.json'
OUT=ROOT/'analysis/phase-readout-final-v2';OUT.mkdir(exist_ok=False)
read=lambda p:json.loads(p.read_text())
sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
r=read(SOURCE);groups=r['groups'];figures=[]
plt.rcParams.update({'font.size':10,'pdf.fonttype':42,'axes.spines.top':False,'axes.spines.right':False})
colors=['#b7c9e2','#326b9e','#e4b369']
phases=['initialization_first_step_hold','steady_training','evaluation_hash_output_tail']
phase_labels=['Initialization / first step / hold','Steady training','Evaluation / full-state hash / output']
def save(fig,name):
    for ext in ['png','pdf']:
        p=OUT/(name+'.'+ext);fig.savefig(p,dpi=180);figures.append(dict(path=str(p),sha256=sha(p)))
    plt.close(fig)
def metric(g,key):return g['metric_summary'].get(key,{}).get('mean')
policies=['native-concurrent','native-admission','temporal-tuned','hybrid-tuned']
labels={'native-concurrent':'Native concurrent','native-admission':'Native admission','temporal-tuned':'Nixie Temporal','hybrid-tuned':'Nixie Hybrid'}
capacity=[]
for width in [8192,10240]:
    for policy in policies:
        found=[g for g in groups if g['group']['kind']=='capacity' and g['group']['width']==width and g['group']['policy']==policy]
        assert len(found)==1;capacity+=found
fig,axes=plt.subplots(1,2,figsize=(13.5,7.8),sharey=True)
y=np.arange(len(capacity));names=[f"W{g['group']['width']}  {labels[g['group']['policy']]}\n{g['successful_runs']}/{g['attempted_runs']} eligible" for g in capacity]
for panel,(ax,suffix) in enumerate(zip(axes,['','_targeted_stop_control_exposure_union_s'])):
    bottom=np.zeros(len(capacity))
    for phase,label,color in zip(phases,phase_labels,colors):
        key='worker_'+phase+('_s' if not suffix else suffix)
        vals=np.array([metric(g,key) or 0 for g in capacity]);ax.barh(y,vals,left=bottom,height=.66,label=label,color=color);bottom+=vals
    for i,g in enumerate(capacity):
        if not g['successful_runs']:ax.text(.3,i,'3 safety refusals; no duration',va='center',fontsize=9,color='#8c4235')
        elif panel==1 and bottom[i]==0:ax.text(.03,i,'0 Nixie Stop controls',va='center',fontsize=8,color='#555555')
    ax.set_xlim(left=0);ax.grid(axis='x',alpha=.2);ax.set_axisbelow(True)
axes[0].set_yticks(y,names);axes[0].invert_yaxis()
axes[0].set_xlabel('Mean seconds per worker (equal run weights)');axes[1].set_xlabel('Observed host Stop-control seconds per worker')
axes[0].set_title('Training phases');axes[1].set_title('Stop-control exposure inside those phases')
axes[0].legend(loc='upper right',fontsize=8)
fig.suptitle('Capacity phase audit: 21 completed runs, 3 safety refusals',fontsize=15,y=.98)
fig.text(.03,.025,'Per-worker time starts at initialization, excluding earlier launch/admission wait. Tail markers do not separate evaluation from hashing.\nStop-control envelopes are host observations, not causal GPU blocked time. W12288 pilots failed monitoring preconditions and are excluded.',fontsize=9)
fig.subplots_adjust(left=.2,right=.985,top=.89,bottom=.14,wspace=.16)
save(fig,'capacity-phases-final')

fg=[]
for arrival in ['uniform','burst']:
    for policy in ['native-llm-solo','native-admission']:
        found=[g for g in groups if g['group']['kind']=='mixed' and g['group']['requests']==24 and g['group']['arrival']==arrival and g['group']['policy']==policy and g['group']['phase']=='mixed-native']
        assert len(found)==1;fg+=found
fig,(ax,notes)=plt.subplots(1,2,figsize=(12.5,5.6),gridspec_kw={'width_ratios':[1.5,1]})
y=np.arange(4);queue=np.array([metric(g,'foreground_queue_ms') for g in fg]);service=np.array([metric(g,'foreground_service_to_first_token_ms') for g in fg])
ax.barh(y,queue,color=colors[0],label='Arrival to service (queue)');ax.barh(y,service,left=queue,color=colors[1],label='Service to first token')
ax.set_yticks(y,[f"{g['group']['arrival'].title()} / "+('Foreground only' if g['group']['policy']=='native-llm-solo' else 'Native admission')+'\n3/3 runs' for g in fg]);ax.invert_yaxis();ax.set_xlim(0,460)
for i,value in enumerate(queue+service):ax.text(value+5,i,f'{value:.2f}',va='center',fontsize=9)
ax.set_xlabel('Mean host time to first token (ms)');ax.grid(axis='x',alpha=.2);ax.set_axisbelow(True);ax.legend(loc='upper right',fontsize=9)
notes.axis('off');notes.text(0,.95,'Scope and unavailable comparisons',fontsize=12,weight='bold',va='top')
notes.text(0,.83,'12 completed Native runs; 24 requests each.\nRequest means are averaged equally by run.\nThese are means, not pooled tail quantiles.\n\nForeground-only and two-training-job admission\nare different workloads, not a speedup pair.\n\nNo eligible Nixie mixed phase exists.\nThe 24-request Hybrid phase is INCONCLUSIVE;\n48-request pilot and equal-priority diagnostics\nremain separate and excluded from this figure.\n\nNative active-set absence is UNMEASURED.\nNo Nixie Stop-control comparison is inferred\nfrom absent Native instrumentation.',va='top',fontsize=10,linespacing=1.45)
fig.suptitle('Foreground phase audit: the completed 24-request Native cohort',fontsize=14,y=.98)
fig.text(.03,.025,'Host timing includes instrumentation and logits hashing. Queue and service-to-first-token intervals are disjoint; no simultaneous GPU execution is inferred.',fontsize=9)
fig.subplots_adjust(left=.2,right=.98,top=.88,bottom=.14,wspace=.25)
save(fig,'foreground-phases-final')

case_names=['mixed-052829-lifetime-audit.json','mixed-053707-lifetime-audit.json','mixed-054643-lifetime-audit.json']
cases=[read(ROOT/'review'/n) for n in case_names]
sys.path.insert(0,str(Path(__file__).resolve().parent.parent/'scripts'))
from validate_backend_order import rows
fig,axes=plt.subplots(3,1,figsize=(12.5,8.8),sharex=True)
captions=['24 requests / batch training: no joint window','48 requests / batch training: no joint window','48 requests / equal priority: diagnostic joint window only']
for ax,c,caption in zip(axes,cases,captions):
    epoch=c['epoch_ns'];relative=lambda t:(t-epoch)/1e9
    ll=(relative(c['foreground_ready_ns']),relative(c['foreground_complete_ns']))
    ax.barh(2,ll[1]-ll[0],left=ll[0],height=.27,color='#326b9e',label='Foreground ready-to-complete')
    folder=ROOT/'mixed-capacity-runs'/c['run_id'];events,bad=rows(folder/'llm.log');assert not bad
    req=[e for e in events if e.get('event')=='request_done']
    ax.broken_barh([(relative(e['service_start_ns']),(e['done_ns']-e['service_start_ns'])/1e9) for e in req],(1.62,.12),facecolors='#19364f')
    for i,w in enumerate(c['workers']):
        start=relative(w['full_state_observed_ns']);end=relative(w['complete_ns']);init=relative(w['initialize_ns'])
        ax.barh(1-i,start-init,left=init,height=.3,color='#e7e9ed')
        ax.barh(1-i,end-start,left=start,height=.3,color='#45956d')
    if c['all_three_lifetimes_overlap_ns']:
        left=max(w['full_state_observed_ns'] for w in c['workers']);right=min(w['complete_ns'] for w in c['workers'])
        window=read(folder/'active-request-state-window.json');assert window['status']=='PASS' and window['state_interval_ns']==[left,right]
        ax.axvspan(relative(left),relative(right),color='#d9ae48',alpha=.22)
        ax.text(relative(right)+.5,.6,f"10.618 s joint lifetime\n{len(window['overlapping_request_ids'])} request service intervals",fontsize=9)
    ax.set_yticks([2,1,0],['Foreground','Train 0','Train 1']);ax.set_ylim(-.6,2.55);ax.set_title(caption,loc='left',fontsize=11);ax.set_xlim(-1,63);ax.grid(axis='x',alpha=.2);ax.set_axisbelow(True)
axes[-1].set_xlabel('Seconds since fixed arrival epoch')
fig.suptitle('Observed logical state lifetimes and actual foreground request service',fontsize=14,y=.985)
fig.text(.07,.03,'Blue: foreground lifetime; dark ticks: actual request service. Gray: initialization before a complete training state; green: full-state lifetime.\nEqual-priority Hybrid is a single attribution probe, excluded from performance. Its Temporal partner failed the unchanged RAM safety floor.\nEarlier failed phases remain unchanged. Logical coexistence and host service do not establish simultaneous GPU execution.',fontsize=9)
fig.subplots_adjust(left=.1,right=.985,top=.92,bottom=.145,hspace=.38)
save(fig,'mixed-lifetimes-attribution-final')

receipt=dict(status='PRESENTATION_ONLY',source_index_sha256=sha(SOURCE),renderer_sha256=sha(Path(__file__)),
    input_lifecycle_sha256={n:sha(ROOT/'review'/n) for n in case_names},figures=figures,
    scope='Frozen batch data unchanged. Only layout/readability and explicit unavailable-evidence annotations. Diagnostic timing excluded from all performance means.')
(OUT/'presentation-receipt.json').write_text(json.dumps(receipt,indent=2)+'\n')
print(json.dumps(receipt))
