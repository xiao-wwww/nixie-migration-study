"""Read-only artifact analysis; writes new review receipts, never runs CUDA/WSL."""
import hashlib
import json
from pathlib import Path

BASE = Path(__file__).resolve().parent
CASE = BASE / 'e5-cohort-cal-wait-steady-r1-05'
SRC = BASE / 'build-e5-01/source'
MIB = 1024**2

def read(path):
    return json.loads(path.read_text(encoding='utf-8'))

def sha(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(MIB), b''):
            h.update(block)
    return h.hexdigest()

def events(path):
    for line in path.open(encoding='utf-8'):
        if 'NIXIE_EVENT ' in line:
            line = line.split('NIXIE_EVENT ', 1)[1]
        try:
            yield json.loads(line)
        except json.JSONDecodeError:
            continue

def compact(row):
    diag = row.get('linux_memory_diagnostics', {})
    win = row.get('windows', {}).get('response', {})
    return dict(number=row['number'], phase=row['phase'], start_ns=row['start_ns'], end_ns=row['end_ns'],
                windows_available_bytes=win.get('available_bytes'),
                windows_pagefile_available_bytes=win.get('available_pagefile_bytes'),
                vmmem_working_set_bytes=win.get('vmmem_working_set_bytes'),
                resources={k:v for k,v in row.get('resources', {}).items() if k != 'monitor'},
                per_role_managed=row.get('per_role_managed'),
                meminfo={k:v for k,v in diag.get('system', {}).get('bytes', {}).items()
                         if k in ['MemAvailable','Cached','Shmem','AnonPages','Mlocked','PageTables']},
                processes={k:{x:v.get(x) for x in ['status','expected_identity','rss_bytes','rss_anon_bytes','rss_file_bytes','rss_shmem_bytes']}
                           for k,v in diag.get('processes', {}).items()})

def write_new(name, obj):
    with (BASE/name).open('x', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write('\n')

def main():
    samples = list(events(CASE/'resource-samples.jsonl'))
    trace = list(events(CASE/'daemon.trace.log'))
    credit = {role:[r for r in events(CASE/(role+'.log'))
                    if r.get('event_type')=='e5_credit' and isinstance(r.get('extra',{}).get('credit'),dict)]
              for role in 'ABC'}
    inventories = {str(p.parent.name):read(p) for p in (CASE/'inventories').glob('*/response.json')}
    completion = read(CASE/'completion.json')
    exits = {r:read(CASE/'exits'/(r+'.json')) for r in 'ABC'}
    terminal = {}
    for role in 'ABC':
        last = credit[role][-1]
        observed = exits[role]['child_exit_observed_ns']
        before = [r for r in samples if r['end_ns']<observed][-2:]
        after = [r for r in samples if r['start_ns']>observed][:2]
        terminal[role] = dict(last_credit_event=last, actual_exit=exits[role],
            registry_drain=read(CASE/'exits'/(role+'-registry-drain.json')),
            worker_release_candidate=read(CASE/role/'gpu-release-candidate.json'),
            near_exit_gpu_samples=[dict(number=r['number'],phase=r['phase'],start_ns=r['start_ns'],
                 gpu_free_bytes=r['resources']['gpu_free_bytes']) for r in before+after])
    source_refs = {
        'local_ledger':'src/sidecar/src/schedule/cohort.rs:7-22 (static OnceLock<Local>, Mutex<CreditLedger>)',
        'allocation_owner':'src/sidecar/src/intercept/cohort_alloc.rs:24-34 (in-process cuMemCreate/map/release)',
        'nonexportable':'src/sidecar/src/memory/mod.rs:42-49 (requestedHandleTypes NONE)',
        'daemon_exit_cleanup':'src/daemon/src/runtime/daemon.rs:191-196 (remove registry and SHM/hostmem/storage residual)',
        'confirm_exit':'src/daemon/src/runtime/schedule/scheduler/cohort.rs:120-134 (/proc absent, list absent, all residual absent, release member)',
        'finish':'src/daemon/src/runtime/schedule/scheduler/cohort.rs:262-265 (all participants absent, list/hybrid empty, no residual)'}
    export_terms = ['cuMemExportToShareableHandle','cuMemImportFromShareableHandle','cuMemRetainAllocationHandle','cuIpcGetMemHandle','cuIpcOpenMemHandle']
    export_hits = {term:[str(p.relative_to(SRC)) for p in SRC.rglob('*.rs') if term in p.read_text(encoding='utf-8')] for term in export_terms}
    ownership = dict(schema='e5-process-exit-ownership-source-review-v1',case=str(CASE),
        scope='Read-only source/raw evidence review; not an independent whole-case verdict or per-CUDA-handle free audit.',
        interpretation='Process-local terminal ledger remains nonzero and is retained verbatim. Validated real process exit plus daemon retirement closes ownership; no synthetic free event or zero-ledger assertion.',
        source_refs=source_refs,source_sha256={str(p.relative_to(SRC)):sha(p) for p in [SRC/v.split(':',1)[0] for v in source_refs.values()]},
        cuda_export_import_source_search=export_hits,
        official_sources=[
            {'url':'https://docs.nvidia.com/cuda/cuda-driver-api/cuda_driver_api/group__CUDA__TYPES.html','claim':'CU_MEM_HANDLE_TYPE_NONE does not allow an export mechanism.'},
            {'url':'https://docs.nvidia.com/cuda/cuda-driver-api/cuda_driver_api/group__CUDA__VA.html','claim':'Generic allocation handles cannot be transmitted directly to other processes; VMM physical deallocation requires all mappings and references released. Context reset alone is not claimed as evidence.'}],
        terminal_roles=terminal,
        daemon_lifecycle_events=[e for e in trace if e.get('event_type')=='e5_cohort' and (e.get('phase')=='role_exit' or e.get('action')=='finish')],
        final_inventory=inventories['005-all_roles_exited'],cleanup=completion['cleanup'],
        limitations=['No exported/imported CUDA VMM ownership path exists in this frozen source; shared numeric allocation metadata is not an imported CUDA handle.',
                    '32MiB + 2MiB retained segments are directly observed; exact library workspace versus cache assignment is not tagged by the trace.',
                    'NVML free rises during process exits corroborate aggregate recovery only, not exact physical release time or per-handle freeing.',
                    'The old protocol-v2 FAIL report must remain preserved; revised independent checker owns final eligibility.'])
    write_new('cal05-process-exit-ownership-review-v1.json',ownership)
    valid = [r for r in samples if 'windows' in r and 'resources' in r]
    minima = {k:compact(min(valid,key=fn)) for k,fn in {
        'windows_available':lambda r:r['windows']['available_bytes'],
        'wsl_available':lambda r:r['resources']['mem_available_bytes'],
        'gpu_free':lambda r:r['resources']['gpu_free_bytes'],
        'windows_pagefile_available':lambda r:r['windows']['response']['available_pagefile_bytes']}.items()}
    phases = {}
    for row in valid:
        phases.setdefault(row['phase'],[]).append(row)
    stage = {k:dict(count=len(rows),first=compact(rows[0]),last=compact(rows[-1]),
              minimum_windows=compact(min(rows,key=lambda r:r['windows']['available_bytes']))) for k,rows in phases.items()}
    peaks = {}
    for role,rows in credit.items():
        mx = max(r['extra']['credit']['logical_committed_bytes'] for r in rows)
        begin = next(r['monotonic_ns'] for r in rows if r['extra']['credit']['logical_committed_bytes']==mx)
        end = next(r['monotonic_ns'] for r in rows if r['monotonic_ns']>begin and r['extra']['credit']['logical_committed_bytes']<mx)
        peaks[role] = dict(committed_peak_bytes=mx,pending_plus_committed_peak_bytes=max(r['extra']['credit']['pending_bytes']+r['extra']['credit']['logical_committed_bytes'] for r in rows),
            stable_peak_interval_ns=[begin,end],no_credit_change_within_interval=not any(begin<r['monotonic_ns']<end for r in rows))
    ac_begin=max(peaks[r]['stable_peak_interval_ns'][0] for r in 'AC')
    ac_end=min(peaks[r]['stable_peak_interval_ns'][1] for r in 'AC')
    ac=sum(peaks[r]['committed_peak_bytes'] for r in 'AC')
    b=completion['B_payload_bytes']
    result=dict(schema='e5-cal05-memory-review-v1',case=str(CASE),scope='Read-only diagnostic; no GPU/WSL execution, no frozen file modification.',
        samples=len(samples),all_sample_status_PASS=all(r['status']=='PASS' for r in samples),
        minima=minima,max_vmmem=compact(max(valid,key=lambda r:r['windows']['response']['vmmem_working_set_bytes'])),
        phase_diagnostics=stage,credit_peaks=peaks,raw_inventory_summaries={k:dict(state=v['state'],registered_pids=v['registered_pids'],
            roles=[dict(role=o['role'],pid=o['pid'],pending_bytes=o['credit']['pending_bytes'],committed_bytes=o['credit']['logical_committed_bytes'],
                    on_gpu_bytes=sum(h['bytes'] for h in o['on_gpu_handles']),on_gpu_count=len(o['on_gpu_handles']),off_gpu_bytes=sum(h['bytes'] for h in o['off_gpu_handles'])) for o in v['observations']]) for k,v in inventories.items()},
        budget_diagnostic=dict(common_AC_stable_credit_interval_ns=[ac_begin,ac_end],actual_AC_managed_VMM_bytes=ac,sealed_B_bytes=b,
            counterfactual_ABC_managed_VMM_bytes=ac+b,current_pair_quota_ceiling_bytes=448*MIB,current_cap_bytes=512*MIB,
            interpretation='AC is supported by a common positive interval with no credit change, plus complete on-GPU inventory. ABC is a counterfactual addition of sealed B, never actual three-way physical occupancy. Current quota ceiling 448MiB exceeds observed counterfactual 444MiB; current cap512 does not establish pressure.'),
        migration_feasibility=dict(shm_bytes=512*MIB,B_payload_bytes=b,reserved_bytes=256*MIB,strict_requirement_satisfied=b+256*MIB<512*MIB,
            min_windows_headroom_above_floor_bytes=min(r['windows']['available_bytes'] for r in valid)-1024*MIB,
            host_risk='Minimum occurs with A/B GPU initialized and C CPU-only. Migration retains B while C initializes its CUDA context; wait did not exercise this extra host footprint. No guarantee of fit; preserve all guards.',
            shm448_supported_by_frozen_core=False,shm448_reason='ShmBufferManager::new asserts pool multiple of MAX_ALLOCATION_SIZE=128MiB. CLI parses448m but startup rejects; no rounddown. Allocator uses independent2MiB blocks, not buddy. Smallest valid pool for176+256 strict bound is512MiB.'),
        limitations=['Process RSS includes shared pages and must not be summed as unique host memory.',
                    'Cached/Shmem/AnonPages and Windows vmmem are diagnostic categories; no complete causal allocation attribution.',
                    'pending+committed is reservation accounting, not exact physical residency.',
                    'Successful wait execution does not replace independent protocol/numeric/resource validation or migration calibration.'])
    write_new('cal05-memory-managed-review-v1.json',result)
    print(json.dumps(dict(samples=len(samples),min_windows=minima['windows_available']['windows_available_bytes'],peaks=peaks,
        actual_AC_bytes=ac,counterfactual_ABC_bytes=ac+b,outputs=['cal05-process-exit-ownership-review-v1.json','cal05-memory-managed-review-v1.json'])))

if __name__=='__main__':
    main()
