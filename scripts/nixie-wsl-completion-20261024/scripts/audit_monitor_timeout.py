"""Read-only source receipts for a resource-query timeout; never rejudge a run."""
import argparse, hashlib, json
from pathlib import Path


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('run',type=Path);p.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    if a.output.exists():raise FileExistsError(a.output)
    paths=['samples.jsonl','results.json','metadata.json','launcher-error.log','sampler-result.json',
           'train0.failure.json','train1.failure.json','sampler-raw/000075_gpu.json',
           'sampler-raw/000076_gpu.json','sampler-raw/000077_gpu.json']
    receipts=[]
    for name in paths:
        path=a.run/name;raw=path.read_bytes();receipts.append(dict(path=str(path),bytes=len(raw),sha256=hashlib.sha256(raw).hexdigest(),mtime_ns=path.stat().st_mtime_ns))
    rows=[json.loads(line) for line in (a.run/'samples.jsonl').read_text().splitlines()]
    result=json.loads((a.run/'results.json').read_text());meta=json.loads((a.run/'metadata.json').read_text())
    focus=[]
    for i,r in enumerate(rows):
        gpu=r['commands']['gpu']
        focus.append(dict(sample_index=r['sample_index'],sample_start_ns=r['monotonic_ns'],
            sample_finished_ns=r['monotonic_ns']+r['sample_duration_ns'],sample_duration_ns=r['sample_duration_ns'],
            start_gap_ns=r['monotonic_ns']-rows[i-1]['monotonic_ns'] if i else None,
            gpu_start_ns=gpu['monotonic_ns'],gpu_end_ns=gpu['end_monotonic_ns'],gpu_duration_ns=gpu['duration_ns'],
            gpu_success=gpu['success'],gpu_timeout=gpu['timed_out'],gpu_returncode=gpu['returncode'],
            gpu_free_bytes=(r.get('gpus') or [{}])[0].get('free_bytes'),
            mem_available_bytes=r['meminfo']['values'].get('MemAvailable'),
            swap_free_bytes=r['meminfo']['values'].get('SwapFree'),
            processes=r['processes'],other_query_durations={k:v['duration_ns'] for k,v in r['commands'].items() if k!='gpu'},
            other_query_timeouts={k:v['timed_out'] for k,v in r['commands'].items() if k!='gpu'}))
    sample77=next(r for r in rows if r['sample_index']==77)
    offset=sample77['wall_time_ns']-sample77['monotonic_ns']
    stop_wall=(a.run/'stop').stat().st_mtime_ns;stop_estimate=stop_wall-offset
    raw77=a.run/'sampler-raw/000077_gpu.json'
    summary=dict(schema='resource-timeout-diagnosis-v1',run_id=a.run.name,source_status=result['status'],
        source_error=result['errors'],source_exit_codes=result['exit_codes'],source_receipts=receipts,
        stop_file_mtime_ns=stop_wall,estimated_stop_monotonic_ns=stop_estimate,
        conversion='Wall-minus-monotonic offset from sample77; filesystem mtime and conversion are approximate observations, not an exact controller exception timestamp.',
        raw77_written_mtime_ns=raw77.stat().st_mtime_ns,
        raw77_mtime_minus_stop_ms=(raw77.stat().st_mtime_ns-stop_wall)/1e6,
        sample77_gpu_end_to_estimated_stop_ms=(stop_estimate-sample77['commands']['gpu']['end_monotonic_ns'])/1e6,
        sampler_samples=len(rows),successful_gpu_queries=sum(r['commands']['gpu']['success'] for r in rows),
        max_gpu_query_duration_ns=max(r['commands']['gpu']['duration_ns'] for r in rows),
        max_sample_start_gap_ns=max(r['start_gap_ns'] or 0 for r in focus),
        min_sampler_ram_bytes=min(r['mem_available_bytes'] for r in focus),
        min_sampler_gpu_free_bytes=min(r['gpu_free_bytes'] for r in focus if r['gpu_free_bytes'] is not None),
        last_controller_resource_record=result['resource_samples'][-1],
        configured_floors={k:meta[k] for k in ['gpu_floor_bytes','ram_floor_bytes']},
        system_cpu_utilization_historically_measured=False,
        focus_samples=[r for r in focus if 73<=r['sample_index']<=81],
        conclusion='Original safe-abort remains FAIL. Independent successful GPU queries do not prove that fresh data was available to the controller at its decision, or close the historical sample gap.',
        proposed_monitor_implemented=False)
    a.output.parent.mkdir(parents=True,exist_ok=True);a.output.write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({k:summary[k] for k in ['source_status','sampler_samples','successful_gpu_queries',
        'max_gpu_query_duration_ns','max_sample_start_gap_ns','raw77_mtime_minus_stop_ms',
        'sample77_gpu_end_to_estimated_stop_ms','min_sampler_ram_bytes','min_sampler_gpu_free_bytes']}))


if __name__=='__main__':main()
