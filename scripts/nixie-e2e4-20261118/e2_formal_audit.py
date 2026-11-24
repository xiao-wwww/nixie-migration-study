"""Read-only host-event gate for the revised three-process E2 cohort."""
import argparse
from collections import defaultdict
import hashlib
import json
import math
from pathlib import Path
import sys

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/'nixie-wsl-completion-20261024/scripts'))
from backend_order_gate import run as backend_gate
from validate_backend_order import rows
from overlap_probe import advance_checksum
MIB=1024**2


def load(path):
    return json.loads(Path(path).read_text())


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def audit_case(root,execution=None,require_shm_only=True):
    root=Path(root);execution=execution or load(root/'completion.json')
    design=load(root/'design.json');ready=load(root/'ready-identities.json')
    condition=design['condition'];trigger=load(root/'trigger.json')
    errors=[];missing=[];inputs={};events=[];daemon=[]
    def check(ok,message):
        if not ok:errors.append(message)
    def cover(ok,message):
        if not ok:missing.append(message)
    for path in [root/'daemon.trace.log']+[root/(role+'.log') for role in ready]:
        value,bad=rows(path);check(not bad,'Malformed event log: '+path.name)
        for event in value:event['_file']=path.name
        if path.name=='daemon.trace.log':daemon=value
        events.extend(value);inputs[path.name]=sha(path)
    def kind(event):return event.get('event_type',event.get('event'))
    def selected(name,source=events):return [e for e in source if kind(e)==name]
    check(execution.get('workload_status')=='PASS','Worker execution did not pass')
    check(execution.get('cleanup',{}).get('status')=='PASS','Owned cleanup did not pass')
    check(set(execution.get('exit_codes',{}))==set(ready) and all(v==0 for v in execution.get('exit_codes',{}).values()),'Missing/nonzero real process exit')
    backend=backend_gate(root);check(backend['gate_pass'],'Independent backend ordering gate failed')
    resource_samples=[json.loads(s) for s in (root/'resource-samples.jsonl').read_text().splitlines() if s.strip()]
    host_checks=[json.loads(s) for s in (root/'host-memory-checks.jsonl').read_text().splitlines() if s.strip()]
    check(bool(resource_samples) and bool(host_checks),'Raw resource observations missing')
    nonce_receipts={};sessions=set();last_sequence=-1;minimums=defaultdict(list)
    for receipt in host_checks:
        nonce=receipt.get('request',{}).get('nonce');response=receipt.get('response',{})
        check(isinstance(nonce,str) and nonce not in nonce_receipts,'Missing/reused host nonce')
        nonce_receipts[nonce]=receipt
        check(receipt.get('status')=='PASS' and response.get('nonce')==nonce,'Failed/mismatched host response')
        start=receipt['start_monotonic_ns'];end=receipt['finish_monotonic_ns']
        check(0<=end-start<=3_000_000_000 and receipt['deadline_monotonic_ns']==start+3_000_000_000 and receipt['response_received_monotonic_ns']<=end,'Host freshness deadline violated')
        check(receipt['available_bytes']==response.get('available_bytes') and receipt['available_bytes']>=receipt['minimum_bytes']>=1024*MIB,'Host resource floor violated')
    check(host_checks[0]['minimum_bytes']==4096*MIB and host_checks[0]['available_bytes']>=4096*MIB,'Starting Windows floor was not four GiB')
    for sample in resource_samples:
        resource=sample['resources'];windows=sample['windows'];monitor=resource.get('monitor',{})
        check(nonce_receipts.get(windows.get('request',{}).get('nonce'))==windows,'Sample host observation differs from raw nonce ledger')
        check(resource['mem_available_bytes']>=1536*MIB and resource['gpu_free_bytes']>=1024*MIB,'WSL/GPU resource floor violated')
        check(monitor.get('status')=='OK' and not monitor.get('errors') and monitor.get('gpu_uuid')=='GPU-0f63e836-56e0-8291-5916-408b84e513b7','NVML identity/status invalid')
        check(monitor.get('free_bytes')==resource['gpu_free_bytes'] and 0<=monitor['parent_end_ns']-monitor['parent_start_ns']<=3_000_000_000,'NVML receipt stale or inconsistent')
        check(monitor['seq']>last_sequence,'NVML sequence reused/reversed');last_sequence=monitor['seq'];sessions.add(monitor['session'])
        check(not sample.get('inventory_error') and sample.get('resident_managed_bytes',0)<=design['managed_mib']*MIB,'Managed inventory/ownership guard failed')
        values=dict(windows_bytes=windows['available_bytes'],wsl_bytes=resource['mem_available_bytes'],gpu_bytes=resource['gpu_free_bytes'])
        minimums['all'].append(values);minimums['phase:'+sample['phase']].append(values)
        pids={v['pid'] for v in sample.get('inventory',[])}
        for role,value in ready.items():
            if value['pid'] in pids:minimums['role_present:'+role].append(values)
    check(len(sessions)==1,'Persistent NVML session identity changed')
    resource_minima={name:{key:min(v[key] for v in values) for key in values[0]} for name,values in minimums.items()}
    a_pid=ready['A']['pid'];a=load(root/'A/result.json');requests=a.get('requests',[])
    check(a.get('status')=='PASS' and a.get('completed')==100 and len(requests)==100,'A must complete exactly 100 requests')
    check([r.get('request_id') for r in requests]==list(range(100)),'A request IDs differ')
    for request in requests:
        number=request['request_id']
        check(request.get('iterations')==1024 and request.get('mad_operations')==131072 and request.get('checksum_validated') is True and request.get('final_checksum')==advance_checksum(number+1001,131072),'A fixed arithmetic mismatch: '+str(number))
        check(request['scheduled_ns']<=request['emitted_ns']<=request['visible_ns']<=request['service_start_ns']<=request['launch_return_ns']<=request['sync_end_ns']<=request['verified_ns'],'A host timestamp order: '+str(number))
    arrivals=[load(root/'arrivals'/f'{i:03d}.json') for i in range(100)]
    epoch=arrivals[0]['scheduled_ns']
    check(all(r['request_id']==i and r['scheduled_ns']==epoch+i*10_000_000 for i,r in enumerate(arrivals)),'External arrival schedule differs')
    check(trigger['scheduled_ns']==epoch+500_000_000,'Trigger schedule differs')
    check(all(r['scheduled_ns']==arrivals[i]['scheduled_ns'] and r['emitted_ns']==arrivals[i]['emitted_ns'] for i,r in enumerate(requests)),'A arrival receipts differ from controller files')
    for role in ready:
        for name in ['ready.json','result.json']:
            inputs[role+'/'+name]=sha(root/role/name)
    b_maps={}
    if 'B' in ready:
        b_pid=ready['B']['pid'];b=load(root/'B/result.json')
        expected=[]
        for index in range(2):
            block=bytes((i+37*index+11)&255 for i in range(256))*(MIB//256)
            digest=hashlib.sha256()
            for _ in range(128):digest.update(block)
            expected.append(digest.hexdigest())
        check(b.get('status')=='PASS' and b.get('verified_bytes')==256*MIB and b.get('expected_state_sha256')==b.get('initial_state_sha256')==b.get('final_state_sha256')==expected,'B full initial/final state integrity mismatch')
        maps=[e for e in selected('allocation_map') if e.get('pid')==b_pid]
        for allocation in ready['B']['allocations']:
            left=allocation['pointer'];right=left+allocation['bytes']
            contained={e['allocation_id']:e for e in maps if left<=e['base'] and e['base']+e['bytes']<=right}
            cursor=left
            for event in sorted(contained.values(),key=lambda e:e['base']):
                check(event['base']==cursor,'B generation map gap/overlap');cursor+=event['bytes']
                b_maps[event['allocation_id']]=event['bytes']
            check(cursor==right,'Incomplete B buffer generation map')
        check(len(b_maps)==2 and sorted(b_maps.values())==[128*MIB,128*MIB],'B must have two whole 128 MiB generations')
    migrations=selected('migration_start',daemon)
    finished=[e for e in selected('migration_end',daemon) if e.get('success') is True]
    layers=defaultdict(lambda:dict(operations=0,bytes=0))
    for event in finished:
        layer=layers[event['source']+'->'+event['destination']];layer['operations']+=1;layer['bytes']+=event['bytes']
    cover(not any(e['monotonic_ns']<trigger['emitted_ns'] for e in migrations),'Migration began before the fixed trigger')
    cover(not any(e.get('pid')==a_pid for e in migrations),'A migrated; intended resident foreground condition is not covered')
    c_pid=ready['C']['pid'];c=load(root/'C/result.json')
    check(c.get('status')=='PASS' and c.get('managed_bytes')==256*MIB,'C helper did not hold the fixed payload')
    c_requests=[e for e in selected('allocation_requested') if e.get('pid')==c_pid]
    c_returns=[e for e in selected('allocation_returned') if e.get('pid')==c_pid]
    check(len(c_requests)==len(c_returns)==1 and all(e.get('bytes')==256*MIB for e in c_requests+c_returns),'C must issue one independent 256 MiB allocation')
    all_blocks=[]
    for resume in selected('launch_resume'):
        if resume.get('pid')!=a_pid or resume.get('kind')!='Kernel':continue
        start_ns=resume['monotonic_ns']-resume.get('duration_ns',0)
        if resume['monotonic_ns']<trigger['emitted_ns'] or start_ns>max(r['sync_end_ns'] for r in requests):continue
        matches=[e for e in selected('launch_block') if e.get('pid')==a_pid and e.get('kind')=='Kernel' and e['monotonic_ns']==start_ns]
        check(len(matches)==1,'Kernel resume lacks an exact unique block/duration pair')
        if len(matches)!=1:continue
        owners=[r['request_id'] for r in requests if r['emitted_ns']<=start_ns and r['service_start_ns']<=start_ns<=r['launch_return_ns'] and resume['monotonic_ns']<=r['sync_end_ns']]
        check(len(owners)==1,'Kernel block does not belong to exactly one A service call')
        all_blocks.append(dict(block=matches[0],resume=resume,blocked_request_ids=owners,
            pending_request_ids=[r['request_id'] for r in requests if max(r['emitted_ns'],start_ns)<min(r['sync_end_ns'],resume['monotonic_ns'])]))
    copies=[];chain={};blocks=[];pending=[]
    if condition!='pressure':
        cover(not migrations,'Control has migration events')
    elif c_requests and c_returns and 'B' in ready:
        c_begin=c_requests[0]['monotonic_ns'];c_end=c_returns[0]['monotonic_ns']
        cover(trigger['emitted_ns']<=c_begin<c_end,'C trigger/return ordering is unavailable')
        if require_shm_only:
            cover(not any(e.get('source') in ('hostmem','storage') or e.get('destination') in ('hostmem','storage') for e in migrations),'Extra HostMem/Storage path is outside this SHM-only cohort')
        cover(not any(e.get('pid')!=b_pid for e in migrations),'A non-B allocation migrated')
        d2h=[e for e in finished if e.get('pid')==b_pid and e.get('source')=='gpu' and e.get('destination')=='shm' and c_begin<=e['monotonic_ns']<=c_end]
        cover(len(d2h)==2 and {e['allocation_id'] for e in d2h}==set(b_maps),'C request does not contain exactly the two B D2H generations')
        for allocation,size in b_maps.items():
            out=[e for e in d2h if e['allocation_id']==allocation and e['bytes']==size]
            back=[e for e in finished if e.get('pid')==b_pid and e.get('allocation_id')==allocation and e.get('source')=='shm' and e.get('destination')=='gpu' and e['bytes']==size and e['monotonic_ns']>=load(root/'release-B.json')['monotonic_ns']]
            cover(len(out)==len(back)==1,'B whole generation lacks unique D2H/H2D: '+allocation)
            for end in out:
                same=lambda e:e.get('pid')==b_pid and e.get('allocation_id')==allocation and e.get('migration_cycle_id')==end['migration_cycle_id']
                starts=[e for e in migrations if same(e) and e.get('source')=='gpu' and e.get('destination')=='shm']
                pubs=[e for e in selected('shm_ready_publish',daemon) if same(e) and e.get('producer')=='gpu' and e.get('planned_bytes')==size]
                tokens=[e for e in selected('gpu_space_token',daemon) if same(e) and e.get('reason')=='Copied' and e.get('copy_success') is True and e.get('released_bytes')==size]
                cover(len(starts)==len(pubs)==len(tokens)==1,'Nonunique copy/publication/space-token chain: '+allocation)
                if len(starts)==len(pubs)==len(tokens)==1:
                    start=starts[0];pub=pubs[0];token=tokens[0]
                    check(start['monotonic_ns']<end['monotonic_ns']<=pub['monotonic_ns']<=token['monotonic_ns'],'Copy publication ordering violation: '+allocation)
                    check(end['duration_ns']==end['monotonic_ns']-start['monotonic_ns'],'Copy RPC duration mismatch: '+allocation)
                    copies.append(dict(start=start,end=end,publish=pub,space_token=token))
        if copies:
            first_copy=min(c['start']['monotonic_ns'] for c in copies)
            stops=[e for e in selected('hybrid_stop_start',daemon) if c_begin<=e['monotonic_ns']<first_copy and set(e.get('target_pids',[]))=={v['pid'] for v in ready.values()}]
            cover(len(stops)==1,'No unique triggered all-client stop before B copies')
            if len(stops)==1:
                stop=stops[0]
                acknowledgements=[e for e in selected('hybrid_active_set',daemon) if e.get('reason')=='all_live_stopped' and e.get('epoch')==stop['epoch']+1 and stop['monotonic_ns']<=e['monotonic_ns']<first_copy]
                cover(len(acknowledgements)==1,'Missing unique all-live-stopped acknowledgement')
                if len(acknowledgements)==1:
                    ack=acknowledgements[0];targets=set(stop['target_pids'])
                    check(ack.get('all_quiesced') is True and not ack.get('active_pids') and set(ack.get('quiesced_pids',[]))==targets and not ack.get('os_confirmed_dead_pids'),'All-live stop was not a complete live quiescence')
                    evictions=[e for e in selected('hybrid_evict_quiesced',daemon) if e.get('epoch')==ack['epoch'] and ack['monotonic_ns']<=e['monotonic_ns']<first_copy]
                    cover(len(evictions)==1 and evictions[0].get('target_pids')==[b_pid] and evictions[0].get('all_quiesced') is True,'Donor set is not uniquely B after full quiescence')
                    quiescence={}
                    for role,value in ready.items():
                        pid=value['pid'];low=stop['monotonic_ns'];high=ack['monotonic_ns']
                        begins=[e for e in selected('quiesce_begin') if e.get('pid')==pid and low<=e['monotonic_ns']<=high]
                        cover(len(begins)==1,'Missing unique quiesce begin for '+role)
                        if len(begins)!=1:continue
                        begin=begins[0];same=lambda e:e.get('pid')==pid and e.get('sequence')==begin['sequence'] and low<=e['monotonic_ns']<=high
                        drains=[e for e in selected('quiesce_leases_drained') if same(e) and e.get('active_leases')==0]
                        syncs=[e for e in selected('quiesce_cuda_stage') if same(e) and e.get('stage')=='context_synchronize' and e.get('cuda_result')==0]
                        ends=[e for e in selected('quiesce_end') if same(e) and e.get('sync_success') is True and e.get('in_flight')==0]
                        cover(len(drains)==len(syncs)==len(ends)==1,'Incomplete quiescence chain for '+role)
                        if len(drains)==len(syncs)==len(ends)==1:
                            check(begin['monotonic_ns']<=drains[0]['monotonic_ns']<=syncs[0]['monotonic_ns']<=ends[0]['monotonic_ns']<=high,'Quiescence order violation for '+role)
                            quiescence[role]=dict(begin=begin,drained=drains[0],synchronized=syncs[0],end=ends[0])
                    chain=dict(stop=stop,acknowledgement=ack,evictions=evictions,quiescence=quiescence)
                    if 'A' in quiescence:
                        closed=quiescence['A']['begin']['monotonic_ns'];copy_end=max(c['space_token']['monotonic_ns'] for c in copies)
                        # A may remain closed through later stops. Do not cut the
                        # interval at the next scheduler epoch or C's return.
                        resumes=[e for e in selected('launch_resume') if e.get('pid')==a_pid and e.get('kind')=='Kernel' and e['monotonic_ns']>=copy_end]
                        for resume in resumes:
                            start_ns=resume['monotonic_ns']-resume.get('duration_ns',0)
                            matches=[e for e in selected('launch_block') if e.get('pid')==a_pid and e.get('kind')=='Kernel' and e['monotonic_ns']==start_ns]
                            if len(matches)!=1 or not closed<=start_ns<copy_end:continue
                            end_ns=resume['monotonic_ns']
                            early_enables=[e for e in selected('hybrid_active_set',daemon) if e.get('reason')=='enable' and e.get('enabled_pid')==a_pid and closed<e['monotonic_ns']<start_ns]
                            cover(not early_enables,'A was enabled between triggering quiescence and measured block')
                            pending_ids=[r['request_id'] for r in requests if max(r['emitted_ns'],start_ns)<min(r['sync_end_ns'],end_ns) and r['service_start_ns']<=start_ns<=r['launch_return_ns']]
                            enables=[e for e in selected('hybrid_active_set',daemon) if e.get('reason')=='enable' and e.get('enabled_pid')==a_pid and copy_end<=e['monotonic_ns']<=max(r['sync_end_ns'] for r in requests if r['request_id'] in pending_ids)] if pending_ids else []
                            cover(bool(pending_ids) and len(enables)==1,'Measured kernel wait lacks pending request and unique eventual A enable')
                            blocks.append(dict(block=matches[0],resume=resume,pending_request_ids=pending_ids,eventual_enables=enables,
                                intervening_stops=[e for e in selected('hybrid_stop_start',daemon) if closed<e['monotonic_ns']<end_ns]))
                            pending.extend(pending_ids)
                        cover(len(blocks)==1 and bool(pending),'No unique actual pending A Kernel block/resume covering B reclamation')
    else:
        cover(False,'Pressure identities or C operation unavailable')
    def statistics(values):
        ordered=sorted(values)
        if not ordered:return None
        return dict(n=len(ordered),p50=ordered[math.ceil(.5*len(ordered))-1],p95=ordered[math.ceil(.95*len(ordered))-1],p99=ordered[math.ceil(.99*len(ordered))-1],max=max(ordered))
    metrics=dict(e2e_ms=statistics([(r['sync_end_ns']-r['scheduled_ns'])/1e6 for r in requests]),
        service_ms=statistics([(r['sync_end_ns']-r['service_start_ns'])/1e6 for r in requests]),
        arrival_lateness_ms=statistics([(r['emitted_ns']-r['scheduled_ns'])/1e6 for r in requests]),
        completion_gap_ms=statistics([(right['sync_end_ns']-left['sync_end_ns'])/1e6 for left,right in zip(requests,requests[1:])]),
        measured_kernel_wait_ms=[b['resume']['duration_ns']/1e6 for b in all_blocks],
        pressure_bound_kernel_wait_ms=[b['resume']['duration_ns']/1e6 for b in blocks],
        trigger_dispatch_lateness_ms=(trigger['emitted_ns']-trigger['scheduled_ns'])/1e6)
    for path in [root/'design.json',root/'ready-identities.json',root/'trigger.json',root/'resource-samples.jsonl',root/'host-memory-checks.jsonl']+list((root/'arrivals').glob('*.json'))+list(root.glob('release-*.json')):
        inputs[str(path.relative_to(root))]=sha(path)
    return dict(schema='e2-revised-formal-gate-v1',status='FAIL' if errors else 'NOT_COVERED' if missing else 'PASS',
        condition=condition,errors=errors,missing_evidence=missing,backend_order_status=backend['status'],
        shmem_only_required=require_shm_only,migration_layers=dict(layers),b_generations=b_maps,
        triggered_quiescence=chain,copy_chains=copies,actual_kernel_waits=all_blocks,pressure_bound_kernel_waits=blocks,pending_request_ids=sorted(set(pending)),
        resource_minima_bytes=resource_minima,declared_role_mib={r:dict(A=8,B=256,C=256)[r] for r in ready},
        metrics=metrics,input_sha256=inputs,auditor_sha256=sha(__file__),
        scope='Revised independent-C-helper E2 cohort. Host control/RPC/wait envelopes only, no exact DMA timing or selective-pause implementation. Performance direction is not a correctness gate.')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('--allow-extra-tiers',action='store_true',help='Read-only historical diagnosis, never the SHM-only formal cohort')
    args=parser.parse_args()
    print(json.dumps(audit_case(args.root,require_shm_only=not args.allow_extra_tiers),indent=2))
