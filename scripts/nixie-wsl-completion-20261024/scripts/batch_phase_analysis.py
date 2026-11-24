"""CPU-only exact completed-cohort phase audit; inputs read-only, optional PNG/PDF.

Failures/rejections stay in denominators. Success statistics require the completed
cohort, source, exact named validation, and phase evidence all to pass.
"""
import argparse,hashlib,json,math,statistics
from collections import Counter,defaultdict
from pathlib import Path
from analyze_switch_critical_path import analyze_folder,write_outputs
from analyze_foreground_stalls import audit_requests,union
from validate_backend_order import rows

PHASES=('initialization_first_step_hold','steady_training','evaluation_hash_output_tail')
EXPOSURES=('targeted_stop_control_exposure_union_ns','own_copy_envelope_exposure_union_ns')
def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def read(path):return json.loads(Path(path).read_text())

def receipt(summary,entry):
    """Read exact receipts, never choose the latest or most favorable report."""
    folder=Path(entry['path']);source=read(folder/'results.json');meta=read(folder/'metadata.json')
    errors=[];filename=entry.get('validation_filename');validation={}
    completion_path=summary.parent/'completion.json'
    completion=read(completion_path) if completion_path.exists() else {'status':'UNKNOWN'}
    design_path=summary.parent/'design.json';design=read(design_path) if design_path.exists() else {}
    formal=design.get('phase') in {'native','nixie','mixed-native','mixed-nixie'} and design.get('allow_performance',True) is True
    if not formal:errors.append('not_formal_performance_phase')
    count=len(read(summary))
    if completion.get('attempted')!=count or completion.get('planned')!=count or len(design.get('order',[]))!=count:errors.append('phase_incomplete_or_count_mismatch')
    if not filename or Path(filename).name!=filename:errors.append('missing_or_unsafe_named_validation')
    else:
        path=folder/filename
        if not path.is_file():errors.append('named_validation_missing')
        else:
            validation=read(path)
            if not entry.get('validation_sha256') or sha(path)!=entry['validation_sha256']:errors.append('named_validation_hash_mismatch')
            if entry.get('validation_status')!=validation.get('status'):errors.append('named_validation_status_mismatch')
    if entry.get('status')!=source.get('status'):errors.append('source_status_mismatch')
    ident=meta.get('monitor_identity') or {}
    if not ident or ident!=entry.get('monitor_identity'):errors.append('monitor_identity_mismatch_or_missing')
    if meta.get('backend')=='nixie' or entry.get('backend')=='nixie' or entry.get('policy') in ('temporal','hybrid'):
        gate=folder/'backend-order-gate.json'
        if not gate.exists() or read(gate).get('gate_pass') is not True:errors.append('backend_gate_not_pass')
    eligible=not errors and completion.get('status')=='PASS' and source.get('status')=='PASS' and validation.get('status')=='PASS'
    return dict(folder=folder,meta=meta,source=source,validation=validation,errors=errors,
        source_status=source.get('status','UNKNOWN'),validation_status=validation.get('status','UNKNOWN'),
        cohort_status=completion.get('status','UNKNOWN'),completion_sha256=sha(completion_path) if completion_path.exists() else None,
        monitor_identity=ident,design=design,eligible=eligible,disposition='SUCCESS_CANDIDATE' if eligible else 'SAFETY_REJECTION' if source.get('status')=='NOT_RUN_SAFETY' else 'FAILED_OR_INELIGIBLE')

def training_phases(task_records,critical):
    grouped=defaultdict(list);out=[];errors=[]
    for e in task_records:
        if e.get('kind')=='train' and type(e.get('pid')) is int:grouped[e['pid']].append(e)
    for pid,events in grouped.items():
        events.sort(key=lambda e:e.get('monotonic_ns',-1));by=lambda name:[e for e in events if e.get('event')==name]
        init,done=by('initialize'),by('complete');steps=by('optimizer_step');release=by('first_step_released');holds=by('first_step_ready')
        if not done:out.append(dict(pid=pid,status='INCOMPLETE_CENSORED',completed_steps=len(steps)));continue
        if len(init)!=1 or len(done)!=1 or not steps or len(release)>1 or (holds and not release):
            errors.append('ambiguous_or_missing_training_boundary '+str(pid));continue
        a=init[0].get('monotonic_ns');b=(release[0] if release else steps[0]).get('monotonic_ns');c=done[0].get('end_ns');d=done[0].get('monotonic_ns')
        if any(type(x) is not int for x in (a,b,c,d)) or not a<=b<=c<=d:errors.append('unordered_training_boundary '+str(pid));continue
        targeted=[(e['stop_ns'],e['control_observed_end_ns']) for e in critical['cycles'] if pid in e['target_pids']]
        own=[(e['start_ns'],e['end_ns']) for e in critical['intervals'] if e['stage'].startswith('copy_') and e.get('pid')==pid]
        segments=[dict(phase=name,start_ns=left,end_ns=right,duration_ns=right-left,
            targeted_stop_control_exposure_union_ns=union(targeted,left,right),own_copy_envelope_exposure_union_ns=union(own,left,right))
            for name,left,right in zip(PHASES,(a,b,c),(b,c,d))]
        out.append(dict(pid=pid,job=init[0].get('job'),status='COMPLETE_BOUNDARIES',observed_duration_ns=d-a,
            steady_start_reason='first_step_released' if release else 'first_optimizer_step_completed',phases=segments))
    return dict(status='INVALID_INPUT' if errors else 'DESCRIPTIVE_ONLY',workers=out,errors=errors,
        scope='Per-worker initialize-to-complete; excludes earlier arrival/launch/admission wait. Initialization includes first step and hold. Tail combines evaluation, full-state hash and output. Overlapping host Stop/copy envelopes are not causal GPU stall.')

def grouping(meta,entry,ident,kind):
    return dict(kind=kind,monitor_cohort=ident.get('cohort'),monitor_identity_sha256=hashlib.sha256(json.dumps(ident,sort_keys=True,separators=(',',':')).encode()).hexdigest(),helper_sha256=ident.get('helper_sha256'),integration_sha256=ident.get('integration_sha256'),policy=entry.get('policy',meta.get('policy')),
        backend=entry.get('backend',meta.get('backend')),width=entry.get('width',meta.get('width')),steps=meta.get('steps'),jobs=meta.get('jobs'),batch=meta.get('batch'),
        arrival=entry.get('arrival',meta.get('arrival_pattern')),interval_ms=entry.get('interval_ms',meta.get('interval_ms')),
        requests=meta.get('requests'),quantum_ms=meta.get('daemon',{}).get('quantum_ms',meta.get('quantum_ms')),worker_sha256=meta.get('worker_sha256'),
        llm_worker_sha256=meta.get('llm_worker_sha256'),build_binary_sha256=meta.get('build',{}).get('binary_sha256'),
        daemon_configuration={k:meta.get('daemon',{}).get(k) for k in ('global_residency_budget_bytes','hybrid_max_active','research_scheduler','shmem','hostmem_effective_bytes')})

def summarize(index):
    groups=defaultdict(list)
    for row in index:groups[json.dumps(row['group'],sort_keys=True)].append(row)
    out=[]
    for key,group in sorted(groups.items()):
        good=[r for r in group if r['success_statistics_eligible']]
        item=dict(group=json.loads(key),attempted_runs=len(group),successful_runs=len(good),dispositions=dict(Counter(r['disposition'] for r in group)),
            run_ids=[r['run_id'] for r in group],eligible_run_ids=[r['run_id'] for r in good],
            run_metrics=[dict(run_id=r['run_id'],**r['run_metrics']) for r in good],metric_summary={})
        keys=set().union(*(r['run_metrics'].keys() for r in good)) if good else set()
        for metric in sorted(keys):
            values=[r['run_metrics'][metric] for r in good if type(r['run_metrics'].get(metric)) in (int,float)]
            if values:item['metric_summary'][metric]=dict(n_runs=len(values),mean=statistics.fmean(values),min=min(values),max=max(values),values=values)
        out.append(item)
    return out

def analyze_one(summary,entry,output):
    r=receipt(summary,entry);folder=r['folder'];out=output/folder.name
    row=dict(run_id=folder.name,source_summary=str(summary),source_summary_sha256=sha(summary),source_path=str(folder),
        source_status=r['source_status'],named_validation_file=entry.get('validation_filename'),named_validation_status=r['validation_status'],
        named_validation_sha256=entry.get('validation_sha256'),cohort_completion_status=r['cohort_status'],cohort_completion_sha256=r['completion_sha256'],
        monitor_identity=r['monitor_identity'],receipt_errors=r['errors'],disposition=r['disposition'],success_statistics_eligible=False,run_metrics={},analysis_errors=[])
    mixed=(folder/'llm.log').exists() or r['meta'].get('requests') is not None
    row['group']=grouping(r['meta'],entry,r['monitor_identity'],'mixed' if mixed else 'capacity')
    row['group']['comparison_set']=r['design'].get('comparison_set','DIRECT_MONITOR_V2_ORIGINAL')
    row['group']['phase']=r['design'].get('phase')
    row['input_hashes']={name:sha(folder/name) for name in ('results.json','metadata.json')}
    if r['source_status']=='NOT_RUN_SAFETY':row['analysis_status']='NOT_APPLICABLE_NOT_LAUNCHED';return row
    critical=analyze_folder(folder);write_outputs(critical,out)
    row.update(analysis_status=critical['analysis_status'],critical_summary=critical['summary'],critical_path_sha256=sha(out/'critical-path.json'))
    row['analysis_errors']+=critical['errors'];task=[]
    for log in sorted(folder.glob('train*.log')):
        events,bad=rows(log);task+=events
        if bad:row['analysis_errors'].append('malformed training JSON '+log.name)
    training=training_phases(task,critical);(out/'training-phases.json').write_text(json.dumps(training,indent=2)+'\n');row['analysis_errors']+=training['errors']
    complete=[w for w in training['workers'] if w['status']=='COMPLETE_BOUNDARIES'];row.update(completed_training_workers=len(complete),observed_training_workers=len(training['workers']))
    if training['workers'] and len(complete)!=len(training['workers']):row['analysis_errors'].append('incomplete_training_phase_coverage')
    if type(r['meta'].get('jobs')) is int and len(complete)!=r['meta']['jobs']:row['analysis_errors'].append('training_worker_count_mismatch')
    if not mixed and not complete:row['analysis_errors'].append('missing_training_phase_evidence')
    for phase in PHASES:
        segments=[p for w in complete for p in w['phases'] if p['phase']==phase]
        if segments:
            row['run_metrics']['worker_'+phase+'_s']=statistics.fmean(p['duration_ns']/1e9 for p in segments)
            for metric in EXPOSURES:row['run_metrics']['worker_'+phase+'_'+metric.replace('_ns','_s')]=statistics.fmean(p[metric]/1e9 for p in segments)
    makespan=r['validation'].get('workload',{}).get('application_makespan_s')
    if type(makespan) in (int,float) and math.isfinite(makespan):row['run_metrics']['application_makespan_s']=makespan
    if mixed:
        events,bad=rows(folder/'llm.log') if (folder/'llm.log').exists() else ([],['missing llm.log']);trace=folder/'daemon.trace.log'
        daemon,bad_daemon=rows(trace) if trace.exists() else ([],[])
        foreground=audit_requests([e for e in events if e.get('event')=='request_done'],daemon,critical)
        if bad or bad_daemon:foreground['errors'].append('malformed_or_missing_foreground_input')
        if len(foreground['requests'])!=r['meta'].get('requests'):foreground['errors'].append('foreground_request_count_mismatch')
        if foreground['errors']:foreground['status']='INVALID_INPUT'
        (out/'foreground-phases.json').write_text(json.dumps(foreground,indent=2)+'\n')
        row['analysis_errors']+=foreground['errors'];row['foreground_completed_requests']=len(foreground['requests']);req=foreground['requests']
        if req:
            for metric in ('ttft_ms','queue_ms','tpot_ms','e2e_ms'):row['run_metrics']['foreground_'+metric]=statistics.fmean(q['metrics'][metric] for q in req)
            row['run_metrics']['foreground_service_to_first_token_ms']=statistics.fmean(next(p['duration_ns']/1e6 for p in q['phases'] if p['phase']=='service_to_first_token') for q in req)
            for metric in (*EXPOSURES,'absent_from_atomic_active_set_union_ns','other_pid_copy_envelope_exposure_union_ns'):
                vals=[q['ttft_phase'][metric] for q in req]
                row['run_metrics']['foreground_ttft_'+metric.replace('_ns','_ms')]=statistics.fmean(v/1e6 for v in vals) if all(v is not None for v in vals) else None
    row['success_statistics_eligible']=r['eligible'] and not row['analysis_errors']
    if row['success_statistics_eligible']:row['disposition']='ELIGIBLE_SUCCESS'
    elif r['eligible']:row['disposition']='INVALID_ANALYSIS_EVIDENCE'
    return row

def plot_report(report,output):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import numpy as np
    plt.rcParams.update({'font.size':9,'pdf.fonttype':42});saved=[]
    def mean(g,key):return g['metric_summary'].get(key,{}).get('mean',float('nan'))
    def label(g):
        k=g['group'];return f"{k['policy']}\nW{k['width']}"+(f" / {k['arrival']}" if k['arrival'] else '')+f"\n{g['successful_runs']}/{g['attempted_runs']} runs"
    partitions=sorted({(g['group']['kind'],str(g['group'].get('comparison_set')),str(g['group'].get('requests'))) for g in report['groups']})
    for kind,comparison,requests in partitions:
        groups=[g for g in report['groups'] if (g['group']['kind'],str(g['group'].get('comparison_set')),str(g['group'].get('requests')))==(kind,comparison,requests)]
        if not groups:continue
        fig,axes=plt.subplots(2,1,figsize=(max(10,len(groups)*1.1),8),sharex=True,layout='constrained')
        x=np.arange(len(groups));bottom=np.zeros(len(groups));colors=['#b7c9e2','#326b9e','#e4b369']
        if kind=='capacity':
            for phase,color in zip(PHASES,colors):
                vals=np.array([mean(g,'worker_'+phase+'_s') for g in groups]);axes[0].bar(x,vals,bottom=bottom,color=color,label=phase.replace('_',' '));bottom+=vals
            axes[0].set_ylabel('Mean observed seconds per worker');axes[0].set_title('Worker phases; earlier arrival/admission waiting excluded')
            for i,(phase,color) in enumerate(zip(PHASES,colors)):
                axes[1].bar(x+(i-1)*.24,[mean(g,'worker_'+phase+'_targeted_stop_control_exposure_union_s') for g in groups],width=.24,color=color,label=phase.replace('_',' '))
            axes[1].set_ylabel('Host Stop-control exposure (s)');axes[1].set_title('Per-worker unions within each phase; not causal GPU blocked time');stem='capacity-phases'
        else:
            for key,title,color in [('foreground_queue_ms','arrival to service (queue)',colors[0]),('foreground_service_to_first_token_ms','service to first token',colors[1])]:
                vals=np.array([mean(g,key) for g in groups]);axes[0].bar(x,vals,bottom=bottom,color=color,label=title);bottom+=vals
            axes[0].set_ylabel('Mean TTFT (ms)');axes[0].set_title('Disjoint request host phases; includes instrumentation and logits hashing')
            metrics=[('foreground_ttft_targeted_stop_control_exposure_union_ms','A-targeted Stop control','#326b9e'),('foreground_ttft_absent_from_atomic_active_set_union_ms','A absent from active set','#b65d55'),('foreground_ttft_own_copy_envelope_exposure_union_ms','A copy envelope','#e4b369')]
            for i,(key,title,color) in enumerate(metrics):axes[1].bar(x+(i-1)*.24,[mean(g,key) for g in groups],width=.24,color=color,label=title)
            axes[1].set_ylabel('TTFT-window exposure (ms)');axes[1].set_title('Overlapping host observations; do not add or interpret as GPU stall');stem='foreground-phases'
        for ax in axes:ax.grid(axis='y',alpha=.2);ax.set_axisbelow(True);ax.legend(loc='upper left',fontsize=8)
        axes[1].set_xticks(x,[label(g) for g in groups],rotation=20,ha='right')
        suffix='' if kind=='capacity' else '-requests'+requests+'-'+''.join(c.lower() if c.isalnum() else '-' for c in comparison)
        stem+=suffix
        fig.suptitle('Eligible formal runs only. Missing bars = no eligible evidence.\n'+comparison+(' / '+requests+' requests' if kind=='mixed' else ''),fontsize=10)
        for ext in ('png','pdf'):
            path=output/(stem+'.'+ext);fig.savefig(path,dpi=180);saved.append(dict(path=str(path),sha256=sha(path)))
        plt.close(fig)
    return saved

def run(summaries,output,plots=False):
    planned=[];seen=set();names=set()
    for summary in summaries:
        entries=read(summary)
        if not isinstance(entries,list):raise ValueError('Summary must be explicit list: '+str(summary))
        for entry in entries:
            key=str(Path(entry['path']).resolve())
            if key in seen:raise ValueError('Duplicate run across summaries: '+key)
            if Path(key).name in names:raise ValueError('Duplicate run name: '+key)
            if output.resolve()==Path(key) or Path(key) in output.resolve().parents:raise ValueError('Output must stay outside immutable run directories')
            names.add(Path(key).name)
            seen.add(key);planned.append((summary,entry))
    output.mkdir(parents=True,exist_ok=False);index=[analyze_one(summary,entry,output) for summary,entry in planned]
    report=dict(schema='cohort-phases-v2',status='DESCRIPTIVE_ONLY',runs=index,groups=summarize(index),
        input_summaries=[dict(path=str(s),sha256=sha(s)) for s in summaries],analyzer_sha256=sha(__file__),
        critical_parser_sha256=sha(Path(__file__).with_name('analyze_switch_critical_path.py')),
        foreground_analyzer_sha256=sha(Path(__file__).with_name('analyze_foreground_stalls.py')),
        success_rule='Formal phase only, complete matching planned/attempted/order counts, cohort completion PASS, source PASS, exact named validation/hash PASS, Nixie backend gate PASS and phase evidence valid. Pilot/diagnostic phases never enter performance. No latest-report selection or within-cohort retry.',
        aggregation='Run means equally averaged within exactly matched monitor/policy/width/steps/arrival/interval/requests/quantum groups. Values/ranges descriptive, not confidence intervals.',
        scope='Host time envelopes only; copy envelopes include waiting. Evaluation/full-state hash/output are one tail. Exposures overlap, are not additive, and do not establish causal device stall.')
    report['figures']=plot_report(report,output) if plots else []
    (output/'index.json').write_text(json.dumps(report,indent=2)+'\n');return report

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('summaries',nargs='+',type=Path);p.add_argument('--output',required=True,type=Path);p.add_argument('--plots',action='store_true')
    a=p.parse_args();report=run(a.summaries,a.output,a.plots)
    print(json.dumps(dict(status=report['status'],runs=len(report['runs']),eligible=sum(r['success_statistics_eligible'] for r in report['runs']),figures=report['figures'])))

if __name__=='__main__':main()
