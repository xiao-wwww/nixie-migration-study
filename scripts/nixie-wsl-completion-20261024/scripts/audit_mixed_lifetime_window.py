"""CPU-only observed lifetime/phase audit; never changes original validation."""
import argparse,hashlib,json
from pathlib import Path
from validate_backend_order import rows

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('folder',type=Path);p.add_argument('--output',required=True,type=Path);a=p.parse_args()
    read=lambda name:json.loads((a.folder/name).read_text())
    meta=read('metadata.json');result=read('results.json');validation=read('independent-mixed-validation.json');epoch=meta['arrival_ns']
    logs={};errors=[]
    for name in ['llm.log',*sorted(p.name for p in a.folder.glob('train*.log'))]:
        logs[name],bad=rows(a.folder/name)
        if bad:errors.append(name+': malformed '+str(bad))
    def one(records,event):
        found=[r for r in records if r.get('event')==event]
        if len(found)!=1:raise ValueError(event+' expected once, found '+str(len(found)))
        return found[0]
    llm_ready=one(logs['llm.log'],'ready')['monotonic_ns'];llm_end=one(logs['llm.log'],'complete')['monotonic_ns'];workers=[]
    for name,events in logs.items():
        if name=='llm.log':continue
        init=one(events,'initialize')['monotonic_ns'];complete=one(events,'complete');release=[e for e in events if e.get('event')=='first_step_released']
        manifest=[e for e in events if e.get('event')=='storage_manifest' and e.get('phase')=='after_first_optimizer_step']
        if len(manifest)!=1:raise ValueError('Expected one full-state manifest')
        steps=[e for e in events if e.get('event')=='optimizer_step'];boundary=release[0]['monotonic_ns'] if release else steps[0]['monotonic_ns']
        state=manifest[0]['monotonic_ns'];done=complete['monotonic_ns'];train_end=complete['end_ns']
        workers.append(dict(job=name.removesuffix('.log'),pid=complete['pid'],initialize_ns=init,full_state_observed_ns=state,
            first_step_release_ns=release[0]['monotonic_ns'] if release else None,training_end_ns=train_end,complete_ns=done,
            phase_seconds=dict(initialization_first_step_hold=(boundary-init)/1e9,steady_training=(train_end-boundary)/1e9,evaluation_hash_output_tail=(done-train_end)/1e9),
            full_state_relative_to_arrival_s=(state-epoch)/1e9,full_state_after_llm_complete_s=(state-llm_end)/1e9))
    left=max(w['full_state_observed_ns'] for w in workers);right=min(w['complete_ns'] for w in workers)
    request_done=[r for r in logs['llm.log'] if r.get('event')=='request_done']
    out=dict(run_id=a.folder.name,source_status=result['status'],independent_status=validation['status'],missing_evidence=validation.get('missing_evidence'),errors=errors,
        epoch_ns=epoch,foreground_ready_ns=llm_ready,foreground_complete_ns=llm_end,foreground_resident_observed_s=(llm_end-llm_ready)/1e9,
        arrival_pattern=meta['arrival_pattern'],interval_ms=meta['interval_ms'],requests=meta['requests'],
        planned_last_arrival_offset_s=max(e['offset_ns'] for e in read('arrival-design.json'))/1e9,
        workers=workers,two_complete_training_states_overlap_ns=max(0,right-left),
        all_three_lifetimes_overlap_ns=max(0,min(right,llm_end)-max(left,llm_ready)),
        requests_intersecting_two_complete_training_states=sum(r['arrival_ns']<right and r['done_ns']>left for r in request_done),
        scope='Logical observed full-state lifetime, not physical simultaneous GPU residency or executing-kernel overlap. Evaluation/full-state hash/output tail stays unsplit. Old source/validator status is preserved.',
        input_hashes={name:hashlib.sha256((a.folder/name).read_bytes()).hexdigest() for name in ['metadata.json','results.json','independent-mixed-validation.json','arrival-design.json',*logs]})
    with a.output.open('x') as f:json.dump(out,f,indent=2);f.write('\n')
    print(json.dumps({k:out[k] for k in ['source_status','independent_status','foreground_resident_observed_s','two_complete_training_states_overlap_ns','all_three_lifetimes_overlap_ns','requests_intersecting_two_complete_training_states','workers']}))

if __name__=='__main__':main()
