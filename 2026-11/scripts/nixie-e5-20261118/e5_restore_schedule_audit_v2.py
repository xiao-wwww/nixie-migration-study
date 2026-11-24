"""Independent raw audit of the predeclared next-original-A-arrival restore.

Selection depends only on eligibility and the original schedule. Actual pending
coverage is evaluated separately on positive-copy RPC windows. These are host
protocol times, not GPU DMA overlap or precise kernel/OS launch timestamps.
"""
import argparse
import hashlib
import json
from pathlib import Path

GIB=1024**3
POLICY=dict(schema='e5-next-fixed-A-arrival-v1',selection='earliest_scheduled_strictly_after_selection_ns',
    tie_break='minimum_request_id',selection_after=['C_exit0_registry_drained','C_independent_numerical_PASS','c_released_terminal'],
    dispatch='once_on_selected_original_marker',no_future='immediate_restore_force_scene_NOT_COVERED',
    resource_max_age_ns=3_000_000_000,strict_restore_gpu_extra_bytes=GIB,no_followup_selection=True)


def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def canonical(value):return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()).hexdigest()
class EvidenceMismatch(ValueError):pass
def need(value,message):
    if not value:raise EvidenceMismatch(message)
def integer(value):return type(value) is int and value>=0
def chain(values,message):need(all(integer(x) for x in values) and all(a<=b for a,b in zip(values,values[1:])),message)


class Inputs:
    def __init__(self,root):self.root=Path(root).resolve();self.hashes={}
    def raw(self,name):
        path=(self.root/name).resolve();need(path.is_relative_to(self.root),'Input escaped case root')
        raw=path.read_bytes();self.hashes[str(name).replace('\\','/')]=hashlib.sha256(raw).hexdigest();return raw
    def js(self,name):return json.loads(self.raw(name).decode('utf-8-sig'))
    def jl(self,name):return [json.loads(line) for line in self.raw(name).decode('utf-8-sig').splitlines() if line.strip()]


def selection_expected(epoch,offsets,eligible,selected):
    chain([eligible,selected],'Selection precedes complete eligibility')
    need(len(offsets)==48 and all(integer(x) for x in offsets),'Original 48 offsets required')
    candidates=[(epoch+offset,index) for index,offset in enumerate(offsets) if epoch+offset>selected]
    if not candidates:return None,None
    timestamp,index=min(candidates)
    return index,timestamp


def verify_dispatch_sample(record,samples,publications,payload):
    guard=record['dispatch_sample'];dispatch=record['dispatch_ns'];number=guard['sample_number']
    matching=[row for row in samples if row['number']==number]
    need(len(matching)==1,'Dispatch sample number is not unique in raw ledger')
    sample=matching[0];fingerprint=canonical(sample)
    need(sample['status']=='PASS' and sample['ownership_scope']=='strict_live_and_registry'
         and fingerprint==guard['sample_canonical_sha256'],'Dispatch did not use the exact complete strict sample')
    observed=guard['snapshot_observed_ns'];publication=guard['sample_publication']
    need(publication==dict(sample_number=number,sample_canonical_sha256=fingerprint,published_ns=publication['published_ns'])
         and publications.count(publication)==1,'Snapshot publication is not uniquely bound')
    eligible=[row for row in publications if row['published_ns']<=observed]
    need(eligible and eligible[-1]==publication,'Dispatch snapshot was not the last actually published complete row')
    need(len({row['sample_number'] for row in publications})==len(publications)
         and all(a['published_ns']<=b['published_ns'] for a,b in zip(publications,publications[1:])),
         'Publication identities or ordering changed')
    sample_by_number={row['number']:row for row in samples}
    need(len(sample_by_number)==len(samples),'Raw sample numbers are duplicated')
    for row in publications:
        raw=sample_by_number.get(row['sample_number'])
        need(raw is not None and raw['status']=='PASS' and canonical(raw)==row['sample_canonical_sha256']
             and raw['end_ns']<=row['published_ns'],'Publication does not identify a completed original PASS sample')
    chain([sample['end_ns'],publication['published_ns'],observed,guard['validated_ns'],dispatch],
          'Complete sample/publication/snapshot/validation/dispatch order differs')
    need(guard['status']=='PASS' and guard['errors']==[] and guard['actual_command_start_ns']==dispatch,
         'Dispatch guard result does not bind command start')
    need(not any(row.get('status')=='FAIL' and row['end_ns']<=dispatch for row in samples),
         'Restore dispatch followed a previously observed resource failure')
    host=sample['windows'];monitor=sample['resources']['monitor']
    anchors=dict(windows=host['request_published_monotonic_ns'],wsl=monitor['ram_query_start_ns'],gpu=monitor['memory_query_start_ns'])
    need(all(integer(t) and 0<=dispatch-t<=3_000_000_000 for t in anchors.values()),
         'Actual host command observation used stale/future resource evidence')
    need(guard['valid_through_monotonic_ns']==min(anchors.values())+3_000_000_000
         and dispatch<=guard['valid_through_monotonic_ns'],'Actual command exceeded resource receipt deadline')
    need(host['status']=='PASS' and host['request']['nonce']==host['response']['nonce']
         and host['available_bytes']==host['response']['available_bytes']>=max(GIB,host['minimum_bytes']),
         'Actual host nonce/floor receipt fails at dispatch')
    need(monitor['status']=='OK' and monitor['errors']==[] and monitor['gpu_index']==0
         and monitor['session']==guard['monitor_session'] and monitor['gpu_uuid']==guard['gpu_uuid']
         and monitor['calls']==[dict(stage='nvmlDeviceGetMemoryInfo',nvml_result=0)]
         and sample['resources']['gpu_free_bytes']==monitor['free_bytes']>payload+GIB
         and sample['resources']['mem_available_bytes']>=1536*1024**2,
         'Actual successful NVML/WSL/strict whole-B restore receipt fails')
    return dict(sample_number=number,sample_canonical_sha256=fingerprint,publication=publication,
                snapshot_observed_ns=observed,actual_command_observed_ns=dispatch,
                age_ns={name:dispatch-value for name,value in anchors.items()},
                strict_gpu_free_bytes=monitor['free_bytes'],strict_required_greater_than_bytes=payload+GIB)


def audit_case(root,protocol_report=None):
    a=Inputs(root);errors=[];missing=[];scene_missing=[];details={};phase=None
    try:
        design=a.js('design.json');profile=a.js('profile.json');completion=a.js('completion.json');phase=design['phase']
        if completion.get('status')=='FAIL':errors.append('OBSERVED_EXECUTION_FAILURE')
        need(design['restore_policy']==profile['restore_policy']==POLICY,'Predeclared common restore policy differs')
        need(design['scene_policy']==profile['scene_policy']==dict(required_pending_windows={
            'wait':['wait_to_C_admission'],'global':['arrival','restore_b'],'local':['arrival','restore_b']},
            max_C_emission_lateness_ns=10_000_000),'Predeclared actual pending and C lateness policy differs')
        pattern=design['A']['arrival'];need(pattern in ('steady','burst') and profile['arrival_pattern']==pattern,'Arrival profile differs')
        offsets=[i*1_000_000_000 if pattern=='steady' else (i//4)*4_000_000_000 for i in range(48)]
        need(design['A']['arrival_offsets_ns']==offsets,'Original fixed 48-request schedule changed')
        if phase=='cpu_preload' or design['strategy']=='wait':
            need(not list((a.root/'operations').glob('*-restore_b')),
                 'CPU probe/wait cannot claim a B restore operation')
            if phase=='cpu_preload':
                need(not (a.root/'restore-schedule.json').exists(),
                     'CPU probe cannot publish a restore schedule')
            else:
                record=a.js('restore-schedule.json')
                expected=dict(schema='e5-restore-schedule-v1',status='NOT_APPLICABLE_WAIT',policy=POLICY,
                    session_id=design['session_id'],selection_count=0,dispatch_count=0,
                    forced_scene_not_covered=False,
                    scope='Wait completed B before C admission; it has no B migration or restore.')
                need(record==expected and type(record.get('selection_count')) is int
                     and type(record.get('dispatch_count')) is int
                     and record.get('forced_scene_not_covered') is False,
                     'Wait must carry only the exact same-session zero-selection zero-dispatch declaration')
                details['wait_declaration']=record
            details['scope']='POLICY_ONLY_NO_RESTORE_APPLICABLE'
        else:
            need(design['strategy'] in ('global','local'),'Unknown migration strategy')
            record=a.js('restore-schedule.json');config=a.js('cohort-config.json');epoch=a.js('measure-go.json')
            need(record['schema']=='e5-restore-schedule-v1' and record['policy']==POLICY
                 and record['session_id']==design['session_id'] and record['selection_count']==record['dispatch_count']==1
                 and record['status']=='DISPATCHED_ONCE_AWAITING_INDEPENDENT_SCENE_AUDIT','One original selection and one dispatch required')
            bindings=record['eligibility_evidence'];rows={}
            need(set(bindings)=={'C_exit','C_registry_drain','C_numerical','C_numerical_timing','c_released_command','c_released_response'},
                 'All six original C eligibility facts required')
            for name,binding in bindings.items():
                rows[name]=a.js(binding['file']);need(a.hashes[binding['file']]==binding['sha256'],'Eligibility raw file changed: '+name)
            exit_row=rows['C_exit'];drain=rows['C_registry_drain'];numerical=rows['C_numerical'];command=rows['c_released_command'];response=rows['c_released_response']
            need(exit_row['exit_code']==0 and exit_row['identity']=={k:config['roles']['C'][k] for k in ('pid','starttime_ticks')}
                 and drain['status']=='PASS' and drain['role']=='C'
                 and all(item['pid']!=config['roles']['C']['pid'] for item in drain['polls'][-1]['inventory']),
                 'C actual successful generation exit and registry drain missing')
            need(numerical['status']=='PASS' and numerical['scope']=='NUMERICAL_ROLE_ONLY'
                 and not numerical['errors'] and not numerical['missing'] and command['exit_code']==0
                 and response['status']=='PASS' and response['action']=='c_released'
                 and response['session_id']==design['session_id'],'C independent numerical/core release gates missing')
            milestones=dict(C_exit_reaped_ns=exit_row['child_reaped_observed_ns'],C_drain_completed_ns=drain['polls'][-1]['monotonic_ns'],
                C_numerical_end_ns=rows['C_numerical_timing']['end_ns'],c_released_command_end_ns=command['end_ns'],
                c_released_core_terminal_ns=response['completed_monotonic_ns'])
            need(record['eligibility_milestones']==milestones and record['eligible_milestone_max_ns']==max(milestones.values()),
                 'Eligibility was not derived from exact raw completion milestones')
            chosen=record['selection'];schedule=record['schedule']
            chain([max(milestones.values()),record['eligible_observed_ns'],chosen['selection_ns']], 'Selection preceded complete C authority')
            need(chosen['eligible_ns']==record['eligible_observed_ns'] and schedule['epoch_ns']==epoch['epoch_ns']
                 and schedule['arrival']==pattern and schedule['offsets_ns']==offsets
                 and schedule['offsets_canonical_sha256']==canonical(offsets)
                 and schedule['measure_go_sha256']==a.hashes['measure-go.json'],'Selection used another schedule/epoch')
            request_id,scheduled=selection_expected(epoch['epoch_ns'],offsets,record['eligible_observed_ns'],chosen['selection_ns'])
            need(chosen['request_id']==request_id and chosen['scheduled_ns']==scheduled
                 and chosen['reselection_allowed'] is False and chosen['uses_pending_or_latency'] is False,
                 'Selection did not choose the strict future earliest original request')
            if request_id is None:
                need(chosen['status']=='NOT_COVERED' and chosen['action']=='immediate_for_work_completion_NC'
                     and chosen['forced_scene_not_covered'] is True and record['forced_scene_not_covered'] is True
                     and record['marker'] is None and record['marker_observed_ns'] is None,'No-future fallback is not explicitly uncovered')
                scene_missing.append(dict(code='NO_FUTURE_ORIGINAL_A_ARRIVAL',action='restore_b'))
            else:
                need(chosen['status']=='SELECTED' and chosen['action']=='await_original_arrival_marker_once'
                     and chosen['forced_scene_not_covered'] is False and record['forced_scene_not_covered'] is False,
                     'Selected original arrival was replaced by a fallback')
                marker=record['marker'];name=f'arrivals/{request_id:04d}.json';raw=a.js(name)
                need(marker['file']==name and marker['value']==raw and marker['sha256']==a.hashes[name]
                     and raw['session_id']==design['session_id'] and raw['request_id']==request_id and raw['scheduled_ns']==scheduled,
                     'Dispatch marker was not the selected original publisher record')
                chain([chosen['selection_ns'],scheduled,raw['emitted_ns'],record['marker_observed_ns'],record['dispatch_ns']],
                      'Selected arrival/marker observation/dispatch order differs')
            restore_folders=list((a.root/'operations').glob('*-restore_b'))
            need(len(restore_folders)==1,'Restore command was retried, duplicated or absent')
            folder=restore_folders[0].relative_to(a.root).as_posix();restore_command=a.js(folder+'/command.json')
            restore_response=a.js(folder+'/response.json');request=a.js(record['operation_request_file'])
            need(record['operation_command_file']==folder+'/command.json'
                 and record['operation_request_sha256']==a.hashes[record['operation_request_file']]
                 and request['action']=='restore_b' and request['session_id']==design['session_id']
                 and restore_command['start_ns']==record['dispatch_ns'] and restore_command['exit_code']==0
                 and restore_response['status']=='PASS' and restore_response['action']=='restore_b', 'Unique successful original restore command binding differs')
            chain([record['eligible_observed_ns'],chosen['selection_ns'],record['dispatch_ns']],
                  'Restore dispatched before the one recorded selection')
            samples=a.jl('resource-samples.jsonl');publications=a.jl('sample-publications.jsonl')
            payload=a.js('B-sealed-inventory.json')['payload_bytes']
            details['dispatch_resources']=verify_dispatch_sample(record,samples,publications,payload)
            need(a.js(folder+'/preflight.json')==next(row for row in samples if row['number']==record['dispatch_sample']['sample_number']),
                 'Restore preflight copy differs from actual published sample')
            if protocol_report is None:protocol_report=a.js('independent-protocol-audit-v3.json')
            need(protocol_report['status']=='PASS' and protocol_report['protocol_verified'] is True,'Whole successful protocol gate missing')
            transfers=[row for row in protocol_report['details']['transfers'] if row['action']=='restore_b']
            need(len(transfers)==1,'Unique actual positive restore window missing')
            transfer=transfers[0];begin=transfer['copy_begin']['monotonic_ns'];end=transfer['copy_end']['monotonic_ns'];resume=transfer['resumes']['B']['monotonic_ns']
            chain([record['dispatch_ns'],begin,end,resume,restore_response['completed_monotonic_ns'],restore_command['end_ns']],
                  'Host command/copy/B resume/terminal chain differs')
            requests=a.jl('A/requests.jsonl');pending=[row['request_id'] for row in requests if row['emitted_ns']<end and row['done_ns']>begin]
            if request_id is not None:
                selected_rows=[row for row in requests if row['request_id']==request_id]
                need(len(selected_rows)==1 and selected_rows[0]['emitted_ns']==record['marker']['value']['emitted_ns']
                     and selected_rows[0]['scheduled_ns']==scheduled,'Selected original marker is not the actual A service request')
            if not pending:scene_missing.append(dict(code='A_PENDING_WINDOW_NOT_COVERED',action='restore_b'))
            spans=dict(eligible_to_selection=chosen['selection_ns']-record['eligible_observed_ns'],
                selection_to_scheduled=scheduled-chosen['selection_ns'] if scheduled is not None else 0,
                scheduled_to_marker_emitted=record['marker']['value']['emitted_ns']-scheduled if request_id is not None else None,
                marker_emitted_to_observed=record['marker_observed_ns']-record['marker']['value']['emitted_ns'] if request_id is not None else None,
                marker_observed_to_dispatch=record['dispatch_ns']-record['marker_observed_ns'] if request_id is not None else None,
                eligible_to_dispatch=record['dispatch_ns']-record['eligible_observed_ns'])
            need(record['additional_hold_spans_ns']==spans,'Additional B hold spans were omitted or changed')
            details.update(scope='NEXT_ORIGINAL_ARRIVAL_RESTORE_RAW_GATE',selected_request_id=request_id,
                selection_ns=chosen['selection_ns'],scheduled_ns=scheduled,positive_restore_host_window_ns=[begin,end],
                pending_request_ids=pending,additional_hold_spans_ns=spans,
                dispatch_to_copy_begin_ns=begin-record['dispatch_ns'],copy_host_duration_ns=end-begin,
                copy_end_to_B_resume_ns=resume-end,eligible_to_B_resume_ns=resume-record['eligible_observed_ns'],hardware_DMA_overlap='UNKNOWN')
    except EvidenceMismatch as exc:
        errors.append(str(exc))
    except (OSError,KeyError,TypeError,ValueError,IndexError,StopIteration) as exc:
        missing.append(repr(exc))
    return dict(schema='e5-restore-schedule-independent-audit-v2',status='FAIL' if errors else 'INCOMPLETE_EVIDENCE' if missing else 'NOT_COVERED' if scene_missing else 'PASS',
        phase=phase,formal_eligible=False,errors=errors,missing=missing,scene_missing=scene_missing,details=details,
        inputs_sha256=a.hashes,checker_sha256=sha(__file__),scope='RESTORE_SCHEDULE_ONLY',
        limits=['No change to original A/C arrivals, request counts or final numerical gates.',
                'Additional waiting is part of B completion and no-progress metrics.',
                'Pending host RPC overlap is not a hardware DMA-concurrency assertion.'])


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('root');p.add_argument('--output',required=True)
    args=p.parse_args();result=audit_case(args.root)
    Path(args.output).write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({k:result[k] for k in ('status','errors','missing','scene_missing')}))
