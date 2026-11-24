"""Read-only host RAM timeline audit; does not execute CUDA or alter a run."""
import argparse
import hashlib
import json
from pathlib import Path


def inspect(path):
    samples = [json.loads(x) for x in (path / 'samples.jsonl').read_text().splitlines() if x]
    samples = [x for x in samples if x.get('meminfo', {}).get('values', {}).get('MemAvailable') is not None]
    first = samples[0]['monotonic_ns']
    def compact(x):
        values = x['meminfo']['values']
        return dict(t_seconds=(x['monotonic_ns'] - first) / 1e9,
                    monotonic_ns=x['monotonic_ns'], sample_index=x['sample_index'],
                    memory={k: values.get(k) for k in ('MemAvailable', 'MemFree', 'Shmem', 'AnonPages', 'Cached', 'Mlocked', 'Unevictable', 'SwapFree')},
                    gpu=x.get('gpus'), tiers=x.get('nixie_status'),
                    processes=x.get('processes'), allocation_status=x.get('nixie_process_json'))
    lowest = sorted(samples, key=lambda x: x['meminfo']['values']['MemAvailable'])[:5]
    events = []
    for p in sorted(path.glob('train*.log')):
        for line in p.read_text(errors='replace').splitlines():
            try:
                x = json.loads(line)
            except Exception:
                continue
            if x.get('event') in ('allocation_stage_requested', 'allocation_stage_complete', 'first_step_ready', 'complete', 'failure'):
                when = x['monotonic_ns']
                sample = min(samples, key=lambda y: abs(y['monotonic_ns'] - when))
                events.append(dict(job=p.stem, event=x, nearest_sample=compact(sample), distance_seconds=abs(when-sample['monotonic_ns'])/1e9))
    resources = json.loads((path / 'results.json').read_text())
    return dict(run=str(path), result_status=resources.get('status'), errors=resources.get('errors'),
                exit_codes=resources.get('exit_codes'), initial=compact(samples[0]),
                lowest_ram_samples=[compact(x) for x in lowest],
                minimum_gpu_free_bytes=min(g['free_bytes'] for s in samples for g in s.get('gpus', [])),
                maximum_shmem_bytes=max(s['meminfo']['values']['Shmem'] for s in samples),
                maximum_anon_bytes=max(s['meminfo']['values']['AnonPages'] for s in samples),
                maximum_tier_bytes={k: max(s.get('nixie_status', {}).get(k, {}).get('used_bytes', 0) for s in samples) for k in ('shm', 'hostmem', 'disk')},
                events=events,
                timeline=[compact(s) for s in samples],
                receipts=[dict(path=str(p), bytes=p.stat().st_size, sha256=hashlib.sha256(p.read_bytes()).hexdigest())
                          for p in [path/'samples.jsonl', path/'metadata.json', path/'results.json', *sorted(path.glob('train*.log'))]])


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('runs', nargs='+', type=Path)
    ap.add_argument('--output', required=True, type=Path)
    args = ap.parse_args()
    report = dict(schema='capacity-host-audit-v1', runs=[inspect(p) for p in args.runs])
    with args.output.open('x') as handle:
        json.dump(report, handle, indent=2)
    for r in report['runs']:
        print(r['run'], r['lowest_ram_samples'][0], r['maximum_tier_bytes'])
