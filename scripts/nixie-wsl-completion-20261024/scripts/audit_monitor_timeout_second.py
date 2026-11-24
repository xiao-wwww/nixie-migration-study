"""Read-only second timeout receipt, preserving the original failed run."""
import argparse
import hashlib
import json
from pathlib import Path


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('run',type=Path);p.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    if a.output.exists():raise FileExistsError(a.output)
    rows=[json.loads(x) for x in (a.run/'samples.jsonl').read_text().splitlines()]
    result=json.loads((a.run/'results.json').read_text());meta=json.loads((a.run/'metadata.json').read_text())
    stop=(a.run/'stop').stat().st_mtime_ns
    closest=min(rows,key=lambda r:abs(r['wall_time_ns']-stop))
    offset=closest['wall_time_ns']-closest['monotonic_ns'];stop_mono=stop-offset
    focus=[];names=['samples.jsonl','results.json','metadata.json','launcher-error.log','sampler-result.json','stop']
    for i,r in enumerate(rows):
        if abs(r['sample_index']-closest['sample_index'])>3:continue
        g=r['commands']['gpu'];raw=a.run/g['raw_path'];names.append(g['raw_path'])
        focus.append(dict(sample_index=r['sample_index'],start_ns=r['monotonic_ns'],duration_ns=r['sample_duration_ns'],
            previous_sample_start_gap_ns=r['monotonic_ns']-rows[i-1]['monotonic_ns'] if i else None,
            gpu_start_ns=g['monotonic_ns'],gpu_end_ns=g['end_monotonic_ns'],gpu_duration_ns=g['duration_ns'],
            gpu_success=g['success'],gpu_free_bytes=(r.get('gpus') or [{}])[0].get('free_bytes'),
            ram_available_bytes=r['meminfo']['values'].get('MemAvailable'),
            swap_free_bytes=r['meminfo']['values'].get('SwapFree'),
            gpu_end_to_estimated_stop_ms=(stop_mono-g['end_monotonic_ns'])/1e6,
            raw_gpu_file_mtime_minus_stop_ms=(raw.stat().st_mtime_ns-stop)/1e6,
            commands={k:{x:v.get(x) for x in ['monotonic_ns','end_monotonic_ns','duration_ns','success','timed_out','returncode']} for k,v in r['commands'].items()},
            processes=r['processes']))
    receipts=[]
    for name in names:
        f=a.run/name
        if not f.exists():continue
        raw=f.read_bytes();receipts.append(dict(path=str(f),bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest(),mtime_ns=f.stat().st_mtime_ns))
    summary=dict(schema='resource-timeout-diagnosis-v2',run_id=a.run.name,source_status=result['status'],
        source_error=result['errors'],source_exit_codes=result['exit_codes'],source_receipts=receipts,
        stop_file_mtime_ns=stop,estimated_stop_monotonic_ns=stop_mono,conversion_sample_index=closest['sample_index'],
        conversion='Wall-minus-monotonic offset from closest sample; mtime and conversion are approximate, not an exact controller exception timestamp.',
        sampler_samples=len(rows),successful_gpu_queries=sum(r['commands']['gpu']['success'] for r in rows),
        gpu_timeouts=sum(r['commands']['gpu']['timed_out'] for r in rows),
        max_gpu_query_duration_ns=max(r['commands']['gpu']['duration_ns'] for r in rows),
        max_sample_start_gap_ns=max(rows[i]['monotonic_ns']-rows[i-1]['monotonic_ns'] for i in range(1,len(rows))),
        min_sampler_ram_bytes=min(r['meminfo']['values']['MemAvailable'] for r in rows),
        min_sampler_gpu_free_bytes=min(g['free_bytes'] for r in rows for g in r.get('gpus',[])),
        last_controller_resource_record=result['resource_samples'][-1],
        configured_floors={k:meta[k] for k in ['gpu_floor_bytes','ram_floor_bytes']},
        system_cpu_utilization_historically_measured=False,focus_samples=focus,
        conclusion='Original safe-abort remains FAIL. Independent sampler successes do not erase the missing controller measurement or establish fresh-data availability at its decision.')
    a.output.parent.mkdir(parents=True,exist_ok=True);a.output.write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({k:summary[k] for k in ['source_status','sampler_samples','successful_gpu_queries','gpu_timeouts',
        'max_gpu_query_duration_ns','max_sample_start_gap_ns','min_sampler_ram_bytes','min_sampler_gpu_free_bytes','estimated_stop_monotonic_ns']}))
    for r in focus:print(json.dumps({k:v for k,v in r.items() if k not in {'commands','processes'}}))


if __name__=='__main__':main()
