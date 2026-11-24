"""Render E4 formal timing-qualified screening figures from the saved summary.

CPU only; importing this file does not render anything. Requires matplotlib.
Example: python -B plot_e4.py <batch>/paired-screening-summary.json
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
from statistics import median

KINDS=('compute','memory','intermittent')
SIZES=(16,256,1024)
MODES=('control','global','local')
LABELS={'compute':'Compute','memory':'Global-memory access','intermittent':'Intermittent'}
COLORS={'compute':'#0072B2','memory':'#D55E00','intermittent':'#009E73'}
SCHEMA='e4-paired-screening-summary-v2-timing-qualified'


def digest(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def number(value,label,nonnegative=False):
    if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value):
        raise ValueError('Missing/nonfinite numeric value: '+label)
    if nonnegative and value<0:raise ValueError('Negative duration: '+label)
    return float(value)


def prepare(summary):
    """Use the independent triplet gate; never select by performance direction."""
    if summary.get('schema')!=SCHEMA or summary.get('original_planned_cases')!=135 or summary.get('original_planned_triplets')!=45:
        raise ValueError('A formal v2 summary with the full 135-case/45-triplet denominator is required')
    cells=summary.get('cells',[])
    expected={(size,kind) for size in SIZES for kind in KINDS}
    if len(cells)!=9 or {(c.get('size_mib'),c.get('a_kind')) for c in cells}!=expected:
        raise ValueError('Exactly nine unique size/workload groups are required')
    indexed={(c['size_mib'],c['a_kind']):c for c in cells};groups=[]
    for size in SIZES:
        for kind in KINDS:
            cell=indexed[size,kind];records=cell.get('records',[])
            if cell.get('planned_triplets')!=5 or sorted(r.get('repeat') for r in records)!=[1,2,3,4,5]:
                raise ValueError('All five repeat identities must remain in each group')
            points=[];excluded=[]
            for row in sorted(records,key=lambda r:r['repeat']):
                gate=row.get('paired_qualification',{})
                statuses=row.get('status',{})
                eligible=(set(statuses)==set(MODES) and all(v=='PASS' for v in statuses.values())
                    and gate.get('status')=='PASS' and gate.get('timing_pair',{}).get('strict_timing_pair_eligible') is True)
                if row.get('complete_valid_triplet') is not eligible:
                    raise ValueError('Summary eligibility differs from its saved independent timing gate')
                if not eligible:
                    excluded.append(dict(repeat=row['repeat'],case_status=statuses,paired_status=gate.get('status')))
                    continue
                p95={m:number(row['p95_gpu_completion_ms'][m],m+' P95',True) for m in MODES}
                delta=p95['local']-p95['global']
                if not math.isclose(delta,number(row['local_minus_global_p95_ms'],'paired P95 difference'),rel_tol=1e-10,abs_tol=1e-10):
                    raise ValueError('Stored P95 difference is inconsistent with its paired values')
                by_direction=row.get('copy_phase_by_direction_ms')
                if not isinstance(by_direction,dict):raise ValueError('Directional copy-phase records are required; roundtrip/hold is never substituted')
                durations={}
                for mode in ('global','local'):
                    values=by_direction.get(mode,{})
                    if set(values)!={'evict','restore'}:raise ValueError('Qualified migrated case lacks both positive copy-phase directions')
                    durations[mode]={action:number(values[action],mode+' '+action,True) for action in ('evict','restore')}
                    if any(v<=0 for v in durations[mode].values()):raise ValueError('Migrated copy phases must be positive')
                    if not math.isclose(sum(durations[mode].values()),number(row['copy_phase_sum_ms'][mode],mode+' copy sum'),rel_tol=1e-10,abs_tol=1e-10):
                        raise ValueError('Directional phases do not add up to the saved copy-phase sum')
                if by_direction.get('control') not in ({},None):
                    raise ValueError('The no-copy control unexpectedly contains a copy-phase envelope')
                points.append(dict(repeat=row['repeat'],p95_ms=p95,local_minus_global_p95_ms=delta,copy_phase_ms=durations))
            if len(points)!=cell.get('qualified_triplets'):raise ValueError('Qualified group denominator differs')
            groups.append(dict(size_mib=size,a_kind=kind,planned=5,qualified=len(points),points=points,excluded=excluded))
    if sum(g['qualified'] for g in groups)!=summary.get('qualified_complete_triplets'):
        raise ValueError('Qualified total differs from the independently audited summary')
    return groups


def draw_latency(plt,groups,summary):
    from matplotlib.lines import Line2D
    fig,ax=plt.subplots(figsize=(11,7.1))
    all_values=[p['local_minus_global_p95_ms'] for g in groups for p in g['points']]
    bound=max([abs(x) for x in all_values]+[1.0])*1.18
    for y,group in enumerate(groups):
        values=[]
        for point in group['points']:
            value=point['local_minus_global_p95_ms'];values.append(value)
            ax.scatter(value,y+(point['repeat']-3)*.065,s=37,color=COLORS[group['a_kind']],alpha=.8,zorder=3,edgecolors='white',linewidths=.5)
        if values:ax.scatter(median(values),y,marker='D',s=61,color='black',edgecolors='white',linewidths=.7,zorder=4)
        else:ax.text(.985,y,'No qualified pairs',transform=ax.get_yaxis_transform(),ha='right',va='center',fontsize=8,color='#777777')
    ax.axvline(0,color='#555555',linewidth=1,linestyle='--')
    for y in (2.5,5.5):ax.axhline(y,color='#dddddd',linewidth=.8)
    ax.set(yticks=range(9),yticklabels=[f"{LABELS[g['a_kind']]} | B {g['size_mib']} MiB  ({g['qualified']}/5)" for g in groups],
        xlim=(-bound,bound),ylim=(8.5,-.5),xlabel='Within-repeat local minus global P95 (ms); negative favors local')
    ax.grid(axis='x',color='#e8e8e8',linewidth=.7);ax.set_axisbelow(True)
    ax.legend(handles=[Line2D([],[],linestyle='none',marker='o',color='#777777',label='Individual paired repeat'),
        Line2D([],[],linestyle='none',marker='D',color='black',label='Median of qualified pairs')],loc='upper left',bbox_to_anchor=(0,1.09),ncol=2,frameon=False,fontsize=9)
    fig.suptitle('Local versus global pause: P95 GPU-completion latency',x=.04,ha='left',fontsize=14,y=.985)
    qualified=sum(g['qualified'] for g in groups)
    fig.text(.04,.938,f"Timing-qualified pairs: {qualified}/45 | Independent audit: {summary['audit_status']} | All nine groups retained",fontsize=10)
    fig.text(.04,.064,'GPU completion = external scheduled arrival to host synchronization return; output checks occur after the observation window.',fontsize=8.5)
    fig.text(.04,.035,'Points and medians are descriptive screening results, not confidence intervals. Missing/rejected pairs remain in each n/5 denominator.',fontsize=8.5)
    fig.subplots_adjust(left=.33,right=.98,top=.85,bottom=.15)
    return fig


def draw_copy_costs(plt,groups,summary):
    from matplotlib.lines import Line2D
    fig,axes=plt.subplots(3,2,figsize=(11.4,9),sharey='row',squeeze=False)
    indexed={(g['size_mib'],g['a_kind']):g for g in groups}
    colors={'global':'#0072B2','local':'#D55E00'}
    for row,size in enumerate(SIZES):
        row_values=[]
        for col,(action,label) in enumerate((('evict','GPU to shared host memory (D2H)'),('restore','Shared host memory to GPU (H2D)'))):
            ax=axes[row,col]
            for x,kind in enumerate(KINDS):
                group=indexed[size,kind];values={m:[] for m in colors}
                for point in group['points']:
                    shift=(point['repeat']-3)*.017
                    pair=[point['copy_phase_ms'][m][action] for m in ('global','local')]
                    ax.plot([x-.17+shift,x+.17+shift],pair,color='#bbbbbb',linewidth=.65,zorder=1)
                    for offset,mode in ((-.17,'global'),(.17,'local')):
                        value=point['copy_phase_ms'][mode][action];values[mode].append(value);row_values.append(value)
                        ax.scatter(x+offset+shift,value,s=25,color=colors[mode],alpha=.8,zorder=2,edgecolors='white',linewidths=.35)
                for offset,mode in ((-.17,'global'),(.17,'local')):
                    if values[mode]:ax.plot([x+offset-.09,x+offset+.09],[median(values[mode])]*2,color=colors[mode],linewidth=2.8,zorder=3)
                if not group['qualified']:ax.text(x,.5,'n = 0',transform=ax.get_xaxis_transform(),ha='center',fontsize=9,color='#777777')
            ax.set(xticks=range(3),xticklabels=[f"{LABELS[kind]}\n({indexed[size,kind]['qualified']}/5)" for kind in KINDS],xlim=(-.5,2.5))
            ax.tick_params(axis='x',labelsize=8);ax.grid(axis='y',color='#e8e8e8',linewidth=.7);ax.set_axisbelow(True)
            if row==0:ax.set_title(label,fontsize=11,pad=11)
            if col==0:ax.set_ylabel(f'B {size} MiB\nCopy-phase host envelope (ms)',fontsize=9)
        axes[row,0].set_ylim(0,max(row_values+[1.0])*1.15)
    fig.suptitle('Victim copy-phase cost by direction; fixed hold excluded',x=.04,ha='left',fontsize=14,y=.985)
    fig.text(.04,.946,f"Same timing-qualified triplets as the latency plot | Independent audit: {summary['audit_status']}",fontsize=10)
    fig.legend(handles=[Line2D([],[],marker='o',linestyle='none',color=colors[m],label=m.capitalize()) for m in colors]
        +[Line2D([],[],color='#777777',linewidth=2.8,label='Median')],loc='upper right',bbox_to_anchor=(.97,.915),ncol=3,frameon=False,fontsize=9)
    fig.text(.04,.058,'Thin lines connect global/local values from the same repeat. Bars mark medians; n/5 counts retain unexecuted and rejected pairs.',fontsize=8.5)
    fig.text(.04,.031,'Copy-phase = daemon copy_begin to copy_end host envelope. Fixed hold, whole roundtrip and quiescence are not substituted; device DMA overlap is unknown.',fontsize=8)
    fig.subplots_adjust(left=.105,right=.98,top=.84,bottom=.12,hspace=.43,wspace=.12)
    return fig


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('summary',type=Path)
    parser.add_argument('--output-dir',type=Path)
    args=parser.parse_args()
    source=args.summary.resolve();summary=json.loads(source.read_text(encoding='utf-8-sig'));groups=prepare(summary)
    output=(args.output_dir or source.parent/'figures').resolve()
    names=[stem+'.'+suffix for stem in ('e4_latency_pair_deltas','e4_copy_phase_costs') for suffix in ('png','pdf')]
    names+=['plot-data.json','plot-manifest.json']
    if any((output/name).exists() for name in names):raise FileExistsError('Refusing to replace existing figures or plot evidence')
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    plt.rcParams.update({'font.family':'DejaVu Sans','font.size':10,'axes.spines.top':False,'axes.spines.right':False,
        'pdf.fonttype':42,'ps.fonttype':42,'savefig.facecolor':'white'})
    output.mkdir(parents=True,exist_ok=True)
    for stem,draw in (('e4_latency_pair_deltas',draw_latency),('e4_copy_phase_costs',draw_copy_costs)):
        fig=draw(plt,groups,summary)
        fig.savefig(output/(stem+'.png'),dpi=220,metadata={'Title':stem,'Description':'E4 timing-qualified paired screening; raw source SHA256 '+digest(source)})
        fig.savefig(output/(stem+'.pdf'),metadata={'Title':stem,'Subject':'Timing-qualified paired screening; source SHA256 '+digest(source),'CreationDate':None})
        plt.close(fig)
    (output/'plot-data.json').write_text(json.dumps(dict(source=str(source),source_sha256=digest(source),groups=groups),indent=2)+'\n',encoding='utf-8')
    manifest=dict(schema='e4-static-scientific-figures-v1',source=str(source),source_summary_sha256=digest(source),
        source_audit_sha256=summary['source_audit_sha256'],plot_script_sha256=digest(__file__),
        audit_status=summary['audit_status'],planned_cases=135,planned_pairs=45,qualified_pairs=sum(g['qualified'] for g in groups),
        selection='Independent PASS triplets plus strict timing gate; no performance-direction selection.',
        latency='Scheduled external arrival to host synchronization return, not output delivery.',
        copy_cost='Separate D2H/H2D copy_begin-to-copy_end host envelopes; excludes fixed hold and full roundtrip. Not device DMA timing.',
        files={name:digest(output/name) for name in names if name!='plot-manifest.json'})
    (output/'plot-manifest.json').write_text(json.dumps(manifest,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(dict(output=str(output),qualified_pairs=manifest['qualified_pairs'],files=names)))


if __name__=='__main__':main()
