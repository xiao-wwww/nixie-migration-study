"""Offline E5 managed-capacity accounting, not a protocol or formal gate.

Credit events describe post-mutation per-role ledgers. Their merged timestamps
are not globally atomic physical-memory samples. Pending credit is an upper
reservation bound, not allocated bytes. B's logical credit persists in SHM.
"""
from collections import defaultdict
import argparse
import hashlib
import itertools
import json
from pathlib import Path
import re

MIB=1024**2
ROLES=('A','B','C')
MUTATIONS={'reserve','commit','rollback','free'}
PROTOCOL_V2_SHA='ff50b342aab493708cef4ed90fe14d14204f8f7346701c0c6171db93354b6536'


def digest(path):
    value=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda:stream.read(MIB),b''):value.update(block)
    return value.hexdigest()
def integer(value,minimum=0):return type(value) is int and value>=minimum
def key(handle):return handle['idx'],handle['generation'],handle['bytes']
def event_kind(row):return row.get('event_type',row.get('event'))
def pointer(row):return {k:row.get(k) for k in ('_file','_line','monotonic_ns','role','phase')}


class Inputs:
    def __init__(self,root):self.root=Path(root).resolve();self.hashes={};self.errors=[];self.missing=[]
    def path(self,relative):
        path=(self.root/relative).resolve()
        if not path.is_relative_to(self.root):raise ValueError('Input escaped case root')
        return path
    def raw(self,relative):
        path=self.path(relative);raw=path.read_bytes();self.hashes[str(relative)]=hashlib.sha256(raw).hexdigest();return raw
    def js(self,relative,optional=False):
        if optional and not self.path(relative).is_file():return None
        return json.loads(self.raw(relative).decode('utf-8-sig'))
    def jl(self,relative,optional=False):
        if optional and not self.path(relative).is_file():return []
        return [json.loads(line) for line in self.raw(relative).decode('utf-8-sig').splitlines() if line.strip()]
    def events(self,relative):
        if not self.path(relative).is_file():self.missing.append('Missing trace '+relative);return []
        result=[]
        for number,line in enumerate(self.raw(relative).decode('utf-8').splitlines(),1):
            if 'NIXIE_EVENT ' in line:line=line.split('NIXIE_EVENT ',1)[1]
            elif not line.lstrip().startswith('{'):continue
            try:row=json.loads(line)
            except ValueError:self.errors.append('Malformed trace JSON '+relative+':'+str(number));continue
            if isinstance(row,dict) and ('event' in row or 'event_type' in row):result.append(dict(row,_file=relative,_line=number))
        return result
    def bind_report(self,report):
        for relative,expected in report.get('inputs_sha256',{}).items():
            path=self.path(relative);actual=digest(path);self.hashes[relative]=actual
            if actual!=expected:raise ValueError('Audit-bound raw input changed: '+relative)


def credit_series(events,config):
    """Extract every recorded post-mutation ledger; transaction proof is external."""
    series={role:[] for role in ROLES};lifetimes={};failures=[];metadata=[]
    for row in sorted(events,key=lambda e:(e.get('monotonic_ns',-1),e.get('_file',''),e.get('_line',0))):
        if event_kind(row)!='e5_credit':continue
        role=row['role'];identity=config['roles'][role]
        if row.get('session_id')!=config['session_id'] or row['pid']!=identity['pid'] or row['starttime_ticks']!=identity['starttime_ticks'] or not integer(row['monotonic_ns']):
            raise ValueError('Credit event identity or timestamp differs')
        phase=row['phase'];extra=row['extra']
        if phase=='primary_context_verified':metadata.append(pointer(row));continue
        if phase=='failure':failures.append(dict(event=pointer(row),reason=extra));continue
        if phase not in MUTATIONS:raise ValueError('Unknown accounting phase '+phase)
        credit=extra['credit'];allocations=credit['allocations']
        if credit['cap_bytes']!=identity['quota_bytes'] or not integer(credit['pending_bytes']) or not integer(credit['logical_committed_bytes']):
            raise ValueError('Invalid recorded credit counters')
        committed=sum(a['bytes'] for a in allocations);handles=[key(h) for a in allocations for h in a['handles']]
        if committed!=credit['logical_committed_bytes'] or any(a['bytes']!=sum(h['bytes'] for h in a['handles']) for a in allocations) or len(set(h[:2] for h in handles))!=len(handles):
            raise ValueError('Snapshot allocation/handle bytes disagree')
        if committed+credit['pending_bytes']>credit['cap_bytes']:raise ValueError('Recorded role credit exceeds quota')
        if any(not integer(h[0],1) or not integer(h[1],1) or not integer(h[2],1) or h[2]%(2*MIB) or h[2]>128*MIB for h in handles):
            raise ValueError('Invalid frozen-core generation or VMM extent')
        series[role].append(dict(monotonic_ns=row['monotonic_ns'],role=role,phase=phase,committed_bytes=committed,
            pending_bytes=credit['pending_bytes'],reservation_upper_bytes=committed+credit['pending_bytes'],
            allocations=len(allocations),handles=len(handles),raw_event=pointer(row)))
        if phase in ('reserve','free','rollback') and extra.get('success') is not True:failures.append(dict(event=pointer(row),reason='unsuccessful '+phase))
        if phase=='rollback':failures.append(dict(event=pointer(row),reason='rollback: only diagnostic accounting is eligible'))
        if phase=='commit':
            for handle in extra['handles']:
                ident=(role,handle['idx'],handle['generation'])
                if ident in lifetimes:raise ValueError('Generation committed twice')
                lifetimes[ident]=dict(bytes=handle['bytes'],commit_ns=row['monotonic_ns'],free_ns=None,commit=pointer(row),allocation_pointer=extra['pointer'])
        if phase=='free' and extra.get('success') is True:
            for handle in extra['handles']:
                ident=(role,handle['idx'],handle['generation']);previous=lifetimes.get(ident)
                if previous is None or previous['bytes']!=handle['bytes'] or previous['free_ns'] is not None:raise ValueError('Free generation absent, different or duplicated')
                previous.update(free_ns=row['monotonic_ns'],free=pointer(row))
    return series,lifetimes,failures,metadata


def merged_ledger(series):
    states={role:dict(committed_bytes=0,pending_bytes=0,reservation_upper_bytes=0) for role in ROLES};result=[]
    rows=sorted([row for group in series.values() for row in group],key=lambda r:r['monotonic_ns'])
    for timestamp,group in itertools.groupby(rows,key=lambda r:r['monotonic_ns']):
        updates=list(group)
        for row in updates:states[row['role']]={k:row[k] for k in ('committed_bytes','pending_bytes','reservation_upper_bytes')}
        result.append(dict(monotonic_ns=timestamp,roles={r:dict(v) for r,v in states.items()},events=[r['raw_event'] for r in updates]))
    return result


def peak(rows,roles,field,start=None,end=None):
    selected=[row for row in rows if (start is None or row['monotonic_ns']>=start) and (end is None or row['monotonic_ns']<=end)]
    # Carry the last recorded state into a phase boundary; do not create a new sample.
    if start is not None:
        before=[row for row in rows if row['monotonic_ns']<start]
        if before:selected=[before[-1]]+selected
    if not selected:return None
    row=max(selected,key=lambda x:sum(x['roles'][r][field] for r in roles))
    return dict(bytes=sum(row['roles'][r][field] for r in roles),observed_ledger_timestamp_ns=row['monotonic_ns'],
        components={r:row['roles'][r][field] for r in roles},events=row['events'])


def interval_union(ranges):
    result=[]
    for start,end in sorted(ranges):
        if not integer(start,1) or not integer(end,1) or start>=end:raise ValueError('Invalid storage range')
        if result and start<=result[-1][1]:result[-1][1]=max(result[-1][1],end)
        else:result.append([start,end])
    return result


def persistent_storage_bound(role,storage,events,config,lifetimes,window,release_begin):
    """Conservative rounded-handle lower bound backed by frozen worker lifetime.

    Never treat staggered dynamic A/C Probe receipts as an atomic snapshot.
    Only handles containing persistent named tensors, retained to the worker's
    authorized release, contribute. The full role numerical/protocol gates are
    prerequisites to qualifying this lifecycle-based bound.
    """
    identity=config['roles'][role];start,end=window
    if not start<end<=release_begin or storage['monotonic_ns']>start or storage['pid']!=identity['pid'] or storage['starttime_ticks']!=identity['starttime_ticks']:
        raise ValueError('No valid shared persistent-storage lifetime')
    maps={}
    for row in events:
        if event_kind(row)!='allocation_map' or row.get('pid')!=identity['pid'] or row.get('e5') is not True:continue
        match=re.fullmatch(r'(\d+)<(\d+)>',row['allocation_id'])
        if not match:raise ValueError('Allocation map lacks generation')
        handle=(int(match[1]),int(match[2]));lifetime=lifetimes.get((role,*handle))
        if not lifetime or lifetime['bytes']!=row['bytes']:raise ValueError('Map/credit extent mismatch')
        if lifetime['commit_ns']<=storage['monotonic_ns'] and row['monotonic_ns']<=storage['monotonic_ns'] and lifetime['free_ns'] is not None and lifetime['free_ns']>=release_begin:
            if handle in maps:raise ValueError('Duplicate map for persistent generation')
            maps[handle]=dict(base=row['base'],bytes=row['bytes'],lifetime=lifetime,map_event=pointer(row))
    selected={};coverage=[]
    for tensor in storage['storages']:
        left=tensor['pointer'];right=left+tensor['bytes'];cursor=left;matches=[]
        for handle,mapping in sorted(maps.items(),key=lambda item:item[1]['base']):
            lo=max(left,mapping['base']);hi=min(right,mapping['base']+mapping['bytes'])
            if lo>=hi:continue
            if lo!=cursor:raise ValueError('Persistent tensor map has a gap or overlap')
            cursor=hi;selected[handle]=mapping;matches.append(dict(idx=handle[0],generation=handle[1],bytes=mapping['bytes']))
        if cursor!=right:raise ValueError('Named tensor lacks retained complete managed coverage: '+tensor['name'])
        coverage.append(dict(name=tensor['name'],pointer=left,bytes=tensor['bytes'],handles=matches))
    if not selected:raise ValueError('No persistent named GPU state mapped')
    intervals=interval_union([(t['pointer'],t['pointer']+t['bytes']) for t in storage['storages']])
    return dict(role=role,shared_interval_ns=[start,end],storage_manifest_ns=storage['monotonic_ns'],release_begin_ns=release_begin,
        named_tensor_unique_storage_bytes=sum(b-a for a,b in intervals),persistent_rounded_handle_lower_bytes=sum(x['bytes'] for x in selected.values()),
        handles=[dict(idx=k[0],generation=k[1],**v) for k,v in sorted(selected.items())],tensor_coverage=coverage,
        proof_scope='Frozen worker persistent named GPU tensors until authorized release, exact generation maps and complete credit/free trace. This lower bound excludes unnamed dynamic buffers and is not a globally atomic Probe sum.')


def feasible_interval(pair_upper,abc_lower,margin,b_payload,configured_cap):
    if not all(integer(x,1) for x in (pair_upper,abc_lower,b_payload,configured_cap)) or not integer(margin):raise ValueError('Invalid accounting interval input')
    low=pair_upper+margin;high=abc_lower-1
    first_mib=(low+MIB-1)//MIB;last_mib=high//MIB
    deficit=max(0,abc_lower-configured_cap)
    return dict(lower_inclusive_bytes=low,upper_inclusive_bytes=high,declared_margin_bytes=margin,
        integer_MiB_lower=first_mib,integer_MiB_upper=last_mib,nonempty_byte_interval=low<=high,nonempty_integer_MiB_interval=first_mib<=last_mib,
        configured_cap_bytes=configured_cap,configured_cap_in_conservative_interval=low<=configured_cap<=high,
        configured_cap_counterfactual_deficit_lower_bytes=deficit,
        B_sufficient_for_proven_deficit=0<deficit<=b_payload,
        selection_rule='Root must choose and externally freeze a cap before formal. This report never auto-selects or authorizes a run.')


def analyze_case(root,margin_bytes,protocol_report=None,expected_protocol_sha256=None):
    a=Inputs(root);root=a.root;details={};qualifiers=[];qualified=False
    try:
        design=a.js('design.json');completion=a.js('completion.json');config=a.js('cohort-config.json')
        details['case_execution_status']=completion.get('status')
        if design['schema']!='e5-cohort-case-v1' or design['phase'] not in ('calibration','pilot'):raise ValueError('Only new-core E5 calibration/pilot accounting is supported')
        if config['session_id']!=design['session_id'] or config['managed_budget_bytes']!=design['managed_mib']*MIB:raise ValueError('Design/core accounting identity differs')
        events=[]
        for name in ('A.log','B.log','C.log','daemon.trace.log'):events.extend(a.events(name))
        series,lifetimes,failures,metadata=credit_series(events,config);timeline=merged_ledger(series)
        details['ledger_timeline']=timeline
        details['ledger_semantics']='Per-role post-mutation logical credit observations merged by host monotonic timestamp. Not an atomic physical-residency trace; B credit remains committed while in SHM. Pending bytes are reserved upper bounds, not actual allocation.'
        details['accounting_failures']=failures;details['primary_context_metadata']=metadata
        role_peaks={}
        for role in ROLES:
            role_peaks[role]={field:max((r[field] for r in series[role]),default=0) for field in ('committed_bytes','pending_bytes','reservation_upper_bytes')}
            role_peaks[role].update(quota_bytes=config['roles'][role]['quota_bytes'],events=len(series[role]))
            role_peaks[role]['last_recorded_ledger']=series[role][-1] if series[role] else None
        details['role_lifecycle_peaks']=role_peaks
        operations={}
        for path in sorted((root/'operations').glob('*/response.json')):
            response=a.js(str(path.relative_to(root)));command=a.js(str((path.parent/'command.json').relative_to(root)))
            operations[response['action']]=dict(response=response,command=command)
        def begin(action):return operations[action]['command']['start_ns']
        def done(action):return operations[action]['response']['completed_monotonic_ns']
        epoch=a.js('measure-go.json',True)
        first_A=a.js('A/first-cuda.json',True);Bexit=a.js('exits/B.json',True)
        windows={}
        if first_A and 'arrival' in operations:windows['AB']=(first_A['call_start_ns'],begin('arrival'),('A','B'))
        if 'admit_c' in operations and 'c_released' in operations:windows['AC']=(done('admit_c'),done('c_released'),('A','C'))
        if 'restore_b' in operations and Bexit:windows['AB_restore']=(begin('restore_b'),Bexit['child_exit_observed_ns'],('A','B'))
        details['pair_stage_observations']={name:dict(interval_ns=[left,right],roles=list(roles),
            observed_combined_committed_ledger_peak=peak(timeline,roles,'committed_bytes',left,right),
            observed_combined_reservation_envelope_peak=peak(timeline,roles,'reservation_upper_bytes',left,right),
            warning='Recorded accounting curve, not proof of exact global simultaneity. During restore, full logical B is an upper charge while physical reallocation is in progress.') for name,(left,right,roles) in windows.items()}
        pair_upper={name:sum(role_peaks[r]['reservation_upper_bytes'] for r in roles) for name,roles in [('AB',('A','B')),('AC',('A','C')),('AB_restore',('A','B'))]}
        details['pair_capacity_conservative_upper_bounds']=dict(bytes=pair_upper,
            basis='Sum of same-run per-role maxima of committed+pending, NOT an observed simultaneous peak. This bounds the complete frozen lifecycle only after protocol, all A48/B64/C64 numerical results and completion gates pass; failed attempts describe their observed prefix only.')
        snapshots=[]
        for path in sorted((root/'inventories').glob('*/response.json')):
            value=a.js(str(path.relative_to(root)));observations=[]
            for obs in value['observations']:
                on=sum(h['bytes'] for h in obs['on_gpu_handles']);off=sum(h['bytes'] for h in obs['off_gpu_handles'])
                if on+off!=obs['credit']['logical_committed_bytes'] or not obs['managed_inventory_complete']:raise ValueError('Detailed on/off table and logical credit differ')
                observations.append(dict(role=obs['role'],pid=obs['pid'],on_gpu_bytes=on,off_gpu_bytes=off,
                    logical_committed_bytes=obs['credit']['logical_committed_bytes'],pending_bytes=obs['credit']['pending_bytes'],
                    on_gpu_handles=obs['on_gpu_handles'],off_gpu_handles=obs['off_gpu_handles']))
            snapshots.append(dict(file=str(path.relative_to(root)),completed_monotonic_ns=value['completed_monotonic_ns'],observations=observations,
                atomic_across_roles=False,meaning='Actual per-role locked inventory snapshots; role probes are serialized.'))
        details['phase_table_snapshots']=snapshots
        if not snapshots:a.missing.append('No controller detailed managed-inventory snapshots')
        sealed=a.js('B-sealed-inventory.json',True)
        payload=sealed['payload_bytes'] if sealed else None
        if sealed and payload!=sum(h['bytes'] for h in sealed['handles']):raise ValueError('B complete sealed extent sum differs')
        details['B_complete_sealed_payload']=sealed
        migrations=[e for e in events if event_kind(e)=='migration_end' and e.get('success') is True and e.get('bytes',0)>0]
        tiers=defaultdict(lambda:dict(operations=0,bytes=0));direction_proof={}
        for row in migrations:
            group=tiers[row['source']+'->'+row['destination']];group['operations']+=1;group['bytes']+=row['bytes']
        if sealed:
            for direction,source,destination in [('evict','gpu','shm'),('restore','shm','gpu')]:
                observations=[]
                for handle in sealed['handles']:
                    label=f"{handle['idx']}<{handle['generation']}>"
                    matches=[e for e in migrations if e.get('pid')==config['roles']['B']['pid'] and e.get('allocation_id')==label and e['source']==source and e['destination']==destination]
                    observations.append(dict(handle=handle,exact_single_complete_copy=len(matches)==1 and matches[0]['bytes']==handle['bytes'],events=[pointer(x) for x in matches]))
                direction_proof[direction]=dict(all_complete=bool(observations) and all(x['exact_single_complete_copy'] for x in observations),handles=observations)
        details['migration_tiers']=dict(tiers);details['B_direction_extent_accounting']=direction_proof
        copy_guards=[dict(action=e.get('action'),monotonic_ns=e['monotonic_ns'],**e['extra']) for e in events if event_kind(e)=='e5_cohort' and e.get('phase')=='copy_begin']
        admissions=[dict(monotonic_ns=e['monotonic_ns'],**e['extra']) for e in events if event_kind(e)=='e5_cohort' and e.get('phase')=='C_admission']
        for guard in copy_guards:
            if guard['shm_capacity_bytes']!=design['shmem_mib']*MIB or guard['shm_capacity_bytes']<=guard['expected_bytes']+256*MIB:
                raise ValueError('Observed SHM capacity violates frozen complete-B strict reserve')
            if not guard['restore'] and guard['shm_free_bytes']<guard['expected_bytes']:raise ValueError('Observed free SHM cannot fit whole B')
            if guard['restore'] and guard['physical_free_bytes']<=guard['expected_bytes']+1024*MIB:raise ValueError('Observed restore physical headroom insufficient')
        for admission in admissions:
            if admission['physical_free_bytes']<=config['roles']['C']['quota_bytes']+1024*MIB:raise ValueError('Observed C physical admission headroom insufficient')
        details['independent_core_SHM_and_physical_checks']=dict(copy_guards=copy_guards,C_admissions=admissions,
            configured_SHM_bytes=design['shmem_mib']*MIB,strict_SHM_required_greater_than_bytes=payload+256*MIB if payload else None,
            scope='Core-reported boundary measurements; continuous host/NVML freshness and thresholds remain separate independent resource gates.')
        resource=a.jl('resource-samples.jsonl',True)
        details['sampled_physical_resources']=dict(samples=len(resource),minima_bytes={name:min((row[group][field] for row in resource if group in row and field in row[group]),default=None)
            for name,group,field in [('Windows_available','windows','available_bytes'),('WSL_available','resources','mem_available_bytes'),('GPU_free','resources','gpu_free_bytes')]},
            scope='Sampled physical/process environment headroom, not per-role VMM demand and not a physical8GiB OOM claim. No independent resource PASS is inferred here.')
        framework={}
        for role,phase in [('A','warm-ready'),('B','warm-ready'),('C','first-optimizer-state-ready')]:
            state=a.js(f'{role}/{phase}.storages.json',True)
            if not state:continue
            ranges=interval_union([(t['pointer'],t['pointer']+t['bytes']) for t in state['storages']]);named=sum(r-l for l,r in ranges)
            prior=[r for r in series[role] if r['monotonic_ns']<=state['monotonic_ns']]
            committed=prior[-1]['committed_bytes'] if prior else None
            framework[role]=dict(phase=phase,monotonic_ns=state['monotonic_ns'],named_unique_GPU_tensor_storage_bytes=named,
                torch_allocated_bytes=state.get('allocated_bytes'),torch_reserved_bytes=state.get('reserved_bytes'),
                torch_reported_peak_allocated_bytes=state.get('peak_allocated_bytes'),torch_reported_peak_reserved_bytes=state.get('peak_reserved_bytes'),
                framework_reserved_minus_allocated_bytes=state['reserved_bytes']-state['allocated_bytes'],
                last_recorded_rounded_VMM_committed_bytes=committed,VMM_minus_named_storage_bytes=committed-named if committed is not None else None,
                VMM_minus_framework_reserved_bytes=committed-state['reserved_bytes'] if committed is not None else None,
                pure_rounding_overhead_bytes=None,
                residual_scope='Only framework reserved-minus-allocated is its cache diagnostic. VMM residual includes minimum-allocation rounding, retained pages and other managed library/workspace allocations; requested cudaMalloc byte counts are not in these events, so pure rounding is not separately identified.')
        details['tensor_framework_VMM_quota_separation']=framework
        c_ready=a.js('C/ready.json',True);c_first=a.js('C/first-step-ready.json',True);c_result=a.js('C/result.json',True)
        details['C_full_training_requirement']=dict(model_only_ready_ns=c_ready.get('monotonic_ns') if c_ready else None,
            model_only_optimizer_materialized=c_ready.get('optimizer_materialized') if c_ready else None,
            model_only_torch_allocated_bytes=c_ready.get('allocated_bytes') if c_ready else None,
            first_full_Adam_gradient_ready_ns=c_first.get('monotonic_ns') if c_first else None,
            first_full_state_completed_steps=c_first.get('completed_steps') if c_first else None,
            completed_total_steps=c_result.get('steps') if c_result else None,
            compute_end_ns=c_result.get('compute_end_ns') if c_result else None,
            validation_end_ns=c_result.get('validation_end_ns') if c_result else None,
            recorded_trace_peaks=role_peaks['C'],full64_work_reported=bool(c_result and c_result.get('steps')==64 and c_result.get('status')=='PASS'),
            requirement_scope='Model-only initialization is not the full training requirement. Capacity bound includes all64 updates, Adam/gradients, temporaries, allocator retention and frozen output validation; counterfactual shared window starts only after first complete Adam/gradient state.')
        prereq=dict(protocol=False,role_numerics={},completed_case=False,continuous_resources_independently_certified_here=False,full_provenance_independently_certified_here=False)
        if protocol_report:
            if expected_protocol_sha256 is None or digest(protocol_report)!=expected_protocol_sha256:raise ValueError('Explicit protocol audit SHA missing or changed')
            report=json.loads(Path(protocol_report).read_text(encoding='utf-8-sig'));a.bind_report(report)
            prereq['protocol']=report.get('schema')=='e5-three-role-protocol-audit-v2' and report.get('checker_sha256')==PROTOCOL_V2_SHA and report.get('status')=='PASS' and report.get('protocol_verified') is True and not report.get('errors') and not report.get('missing')
            prereq['protocol_report_sha256']=expected_protocol_sha256
        for role in ROLES:
            report=a.js(f'numerical-audits/{role}.json',True)
            passed=bool(report and report.get('status')=='PASS' and report.get('scope')=='NUMERICAL_ROLE_ONLY' and report.get('checker_sha256')==design['script_sha256']['role_checker'] and not report.get('errors') and not report.get('missing'))
            if passed:a.bind_report(report)
            prereq['role_numerics'][role]=passed
        prereq['completed_case']=completion.get('status')=='PASS_EXECUTION_PENDING_INDEPENDENT_COHORT_AUDIT' and completion.get('cleanup',{}).get('status')=='PASS' and completion.get('exit_codes')==dict(A=0,B=0,C=0)
        qualified=prereq['protocol'] and all(prereq['role_numerics'].values()) and prereq['completed_case'] and not failures and not a.errors and not a.missing
        details['qualification_prerequisites']=prereq
        if not qualified:qualifiers.append('Accounting is diagnostic until hash-bound protocol, all three Native comparisons and completed owned cleanup pass. These are still not all formal gates.')
        if design['strategy']=='wait':qualifiers.append('Wait has no observed B migration/restore; this run cannot independently establish B reclaimability.')
        stable=None
        if sealed and design['strategy']!='wait' and all(direction_proof.get(k,{}).get('all_complete') for k in ('evict','restore')):
            first_C=a.js('C/first-step-ready.json',True);release_A=a.js('A/gpu-release-candidate.json',True);release_C=a.js('C/gpu-release-candidate.json',True)
            A_state=a.js('A/warm-ready.storages.json',True);C_state=a.js('C/first-optimizer-state-ready.storages.json',True)
            if all(x is not None for x in (first_C,release_A,release_C,A_state,C_state)) and 'arrival' in operations and 'restore_b' in operations:
                if first_C['completed_steps']!=1 or first_C.get('optimizer_materialized') is not True:raise ValueError('C complete Adam state was not established')
                shared=[max(first_C['monotonic_ns'],A_state['monotonic_ns'],done('arrival')),
                    min(release_A['release_begin_ns'],release_C['release_begin_ns'],begin('restore_b'))]
                proofs={r:persistent_storage_bound(r,state,events,config,lifetimes,shared,release['release_begin_ns'])
                    for r,state,release in [('A',A_state,release_A),('C',C_state,release_C)]}
                actual_lower=sum(x['persistent_rounded_handle_lower_bytes'] for x in proofs.values())
                stable=dict(shared_interval_ns=shared,complete_C_ready_ns=first_C['monotonic_ns'],proofs=proofs,
                    simultaneous_AC_persistent_VMM_lower_bytes=actual_lower,B_exact_sealed_bytes=payload,
                    counterfactual_keep_B_resident_ABC_lower_bytes=actual_lower+payload,
                    counterfactual=True,actual_ABC_execution=False,serial_probe_values_summed=False,
                    qualified=qualified,
                    meaning='Within the shared A/C complete-state lifetime, keep the exact sealed B bytes resident instead of in SHM. A/C values are conservative persistent-generation lower bounds, not their unrelated maxima or serial dynamic Probe sum.')
                details['conservative_counterfactual_ABC']=stable
        if stable:
            interval=feasible_interval(max(pair_upper.values()),stable['counterfactual_keep_B_resident_ABC_lower_bytes'],margin_bytes,payload,config['managed_budget_bytes'])
            quota_floor=max(config['roles']['A']['quota_bytes']+config['roles'][r]['quota_bytes'] for r in ('B','C'))
            retained_low=max(interval['lower_inclusive_bytes'],quota_floor)
            interval['quota_constraints']=dict(current_quota_pair_requirement_bytes=quota_floor,
                observed_per_role_reservation_peaks_bytes={r:role_peaks[r]['reservation_upper_bytes'] for r in ROLES},
                current_quotas_retained_lower_inclusive_bytes=retained_low,
                current_quotas_retained_integer_MiB_lower=(retained_low+MIB-1)//MIB,
                current_quotas_retained_integer_MiB_interval_nonempty=(retained_low+MIB-1)//MIB<=interval['integer_MiB_upper'],
                note='A smaller managed cap may require separately selected and frozen smaller role quotas. Each quota must cover its observed committed+pending peak plus any prospectively assigned margin. This analysis does not choose quota margins or authorize changing the profile in place.')
            interval['status']='QUALIFIED_ACCOUNTING_INTERVAL_OTHER_GATES_REQUIRED' if qualified and interval['nonempty_integer_MiB_interval'] else 'NO_QUALIFIED_INTEGER_MiB_INTERVAL'
            details['candidate_cap_interval']=interval
        else:qualifiers.append('No qualified complete-C/shared persistent-generation counterfactual bound; no formal-cap interval is inferred.')
        if any(e.get('pid')!=config['roles']['B']['pid'] for e in migrations):raise ValueError('Non-B migration invalidates this accounting cohort')
        if any(e['source'] in ('hostmem','storage') or e['destination'] in ('hostmem','storage') for e in migrations):raise ValueError('Additional tier path invalidates SHM-only calibration')
    except (OSError,ValueError,KeyError,TypeError,IndexError,StopIteration) as exc:
        a.errors.append(repr(exc));qualified=False
    if a.errors or a.missing:
        qualified=False
        if 'conservative_counterfactual_ABC' in details:details['conservative_counterfactual_ABC']['qualified']=False
        if 'candidate_cap_interval' in details:details['candidate_cap_interval']['status']='INVALIDATED_BY_INCOMPLETE_OR_FAILED_ANALYSIS'
    return dict(schema='e5-managed-calibration-analysis-v1',status='FAIL_ANALYSIS' if a.errors else 'PASS_ACCOUNTING_ANALYSIS' if qualified else 'DIAGNOSTIC_ONLY',
        formal_eligible=False,cap_selected=False,declared_margin_bytes=margin_bytes,errors=a.errors,missing=a.missing,qualifiers=qualifiers,
        details=details,inputs_sha256=a.hashes,analyzer_sha256=digest(__file__),
        scope='Offline accounting and prospective conservative interval only. No GPU execution, workload change, automatic formal selection, physical-OOM conclusion or full E5 acceptance.')


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('root',type=Path);p.add_argument('--margin-mib',type=int,required=True)
    p.add_argument('--protocol-audit',type=Path);p.add_argument('--protocol-audit-sha256');p.add_argument('--output',type=Path,required=True)
    args=p.parse_args()
    if args.margin_mib<0 or bool(args.protocol_audit)!=bool(args.protocol_audit_sha256):p.error('Explicit nonnegative margin and paired protocol path/SHA required')
    if args.output.exists():raise RuntimeError('Prior analysis is preserved; choose a new output path')
    report=analyze_case(args.root,args.margin_mib*MIB,args.protocol_audit,args.protocol_audit_sha256)
    with args.output.open('x',encoding='utf-8') as stream:json.dump(report,stream,indent=2);stream.write('\n')
    print(json.dumps({k:report[k] for k in ('status','formal_eligible','errors','qualifiers')}))
    raise SystemExit(2 if report['errors'] else 0)
