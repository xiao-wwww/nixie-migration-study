"""CPU-only, streaming audit of eleven exit-phase cohorts; never edits run data."""
import csv
import hashlib
import json
from pathlib import Path

OLD = Path('/home/biubiu/nixie-experiments/cublas-20261024')
NEW = Path('/home/biubiu/nixie-experiments/wsl-completion-20261024')
OUT = NEW / 'analysis' / 'exit-lifecycle'
MIRROR = Path('/mnt/c/Users/wsy/.codex/.chatgpt-projects/g-p-6ac77216a6748191a1366b0ecbff35d8/artifacts/nixie-wsl-completion-20261024')
KINDS = ('quiesce_begin', 'quiesce_end', 'quiesce_cuda_stage', 'hybrid_', 'migration_', 'cuda_driver_shutdown_quarantined')


def load(path):
    return json.loads(path.read_text())


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as file:
        for block in iter(lambda: file.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def events(path, *, everything=False):
    with path.open(errors='replace') as file:
        for number, line in enumerate(file, 1):
            if not everything and not any(key in line for key in KINDS):
                continue
            payload = line.split('NIXIE_EVENT ', 1)[-1] if 'NIXIE_EVENT ' in line else line
            if not payload.startswith('{'):
                continue
            try:
                event = json.loads(payload)
            except ValueError:
                continue
            event['_origin'] = f'{path.name}:{number}'
            yield event


def report_status(folder, name):
    path = folder / name
    return load(path).get('status', '') if path.exists() else 'NOT_RECORDED_HERE'


def integrate(replace=False):
    if OUT.exists() and not replace:
        raise FileExistsError('Refusing to overwrite exit evidence integration')
    OUT.mkdir(parents=True, exist_ok=replace)
    cases = [('archived', OLD / 'real-app-runs' / name) for name in [
        '20261024-021912-076708-nixie-seed21-pressure100',
        '20261024-022033-378748-nixie-seed20-pressure100']]
    cases += [('diagnostic', Path(row['path'])) for row in load(NEW / 'exit-diagnosis-summary.json')]
    cases += [('fixed_input_failure', NEW / 'real-app-runs' / '20261024-025014-688896-nixie-seed20-pressure100')]
    cases += [('fixed_regression', Path(row['path'])) for row in load(NEW / 'exit-fix-verification-summary.json')]
    rows, details, sources = [], [], []
    for cohort, folder in cases:
        result, meta = load(folder / 'results.json'), load(folder / 'metadata.json')
        daemon = list(events(folder / 'daemon.trace.log'))
        sidecar = []
        for task in ['llm', 'train', 'pressure']:
            path = folder / f'{task}.log'
            if path.exists():
                sidecar.extend(events(path))
        failed = [e for e in sidecar if e.get('event_type') == 'quiesce_end' and e.get('sync_success') is False]
        call = result['call_validation']
        strict = result.get('strict_call_validation', call.get('strict_report', call))
        independent = folder / 'shutdown-single-stream-validation.json'
        row = dict(cohort=cohort, run=folder.name, seed=meta.get('seed'), max_active=meta['daemon'].get('hybrid_max_active'),
                   resume=meta.get('resume_half'), original_status=result['status'], strict_status=strict['status'],
                   call_status=call['status'], independent_status=load(independent)['status'] if independent.exists() else '',
                   all_exit_zero=all(code == 0 for code in result['exit_codes'].values()),
                   protocol_status=result['protocol_validation']['status'],
                   native_comparison_status=report_status(folder, 'native-comparison.json'),
                   storage_status=report_status(folder, 'application-storage-validation.json'),
                   failed_quiescence_count=len(failed), failed_pid='', sequence='', cuda_result='', cuda_stage='',
                   sync_success='', zero_leases='', failure_ns='', wait_ns='', os_dead_ns='', os_dead_source='',
                   failure_to_os_dead_ms='', complete_to_failure_ms='', dead_excluded_from_dma_authority='',
                   postfailure_cublas_calls='', postfailure_allocations='', postfailure_dma='', postfailure_enable='',
                   postfailure_dma_authority='', failed_origin='', source_folder=str(folder))
        case_detail = dict(cohort=cohort, folder=str(folder), terminal_attempts=[])
        assert len(failed) <= 1, 'Review multiple failures explicitly instead of flattening them'
        for end in failed:
            pid, seq, finish = end['pid'], end['sequence'], end['monotonic_ns']
            begin = next(e for e in sidecar if e.get('event_type') == 'quiesce_begin'
                         and e.get('pid') == pid and e.get('sequence') == seq)
            stages = [e for e in sidecar if e.get('event_type') == 'quiesce_cuda_stage'
                      and e.get('pid') == pid and e.get('sequence') == seq and e.get('cuda_result') != 0]
            waits = [e for e in daemon if e.get('event_type') == 'hybrid_schedule_wait_for_exit'
                     and e.get('pid') == pid and e['monotonic_ns'] >= finish]
            cancellations = [e for e in daemon if e.get('event_type') == 'hybrid_schedule_cancelled_os_dead'
                             and e.get('pid') == pid and e['monotonic_ns'] >= finish]
            acks = [e for e in daemon if e.get('event_type') == 'hybrid_active_set'
                    and pid in e.get('os_confirmed_dead_pids', []) and e['monotonic_ns'] >= finish]
            dead_event = (cancellations or acks)[0]
            complete = next(result[task] for task in ['llm', 'train', 'pressure']
                            if result.get(task, {}).get('pid') == pid)
            post_calls = post_allocations = 0
            for task in ['llm', 'train', 'pressure']:
                path = folder / f'{task}.log'
                if not path.exists():
                    continue
                for event in events(path, everything=True):
                    if event.get('pid') == pid and event.get('monotonic_ns', 0) > finish:
                        post_calls += event.get('event_type') in ('cublas_enter', 'cublas_exit')
                        post_allocations += event.get('event_type') == 'allocation_map'
            after = [e for e in daemon if e.get('monotonic_ns', 0) > finish]
            post_dma = sum(e.get('event_type') in ('migration_start', 'migration_end') and e.get('pid') == pid for e in after)
            post_enable = sum(e.get('event_type') == 'hybrid_active_set' and (e.get('enabled_pid') == pid or pid in e.get('active_pids', [])) for e in after)
            post_authority = sum(e.get('event_type') == 'hybrid_evict_quiesced' and pid in e.get('target_pids', []) for e in after)
            ack = acks[0]
            row.update(failed_pid=pid, sequence=seq, cuda_result=stages[0]['cuda_result'] if stages else 'UNRECORDED',
                       cuda_stage=stages[0]['stage'] if stages else 'UNRECORDED', sync_success=end['sync_success'],
                       zero_leases=begin['in_flight'] == end['in_flight'] == 0, failure_ns=finish,
                       wait_ns=waits[0]['monotonic_ns'] if waits else '', os_dead_ns=dead_event['monotonic_ns'],
                       os_dead_source=dead_event['event_type'], failure_to_os_dead_ms=(dead_event['monotonic_ns']-finish)/1e6,
                       complete_to_failure_ms=(finish-complete['monotonic_ns'])/1e6,
                       dead_excluded_from_dma_authority=pid not in ack['quiesced_pids'] if 'quiesced_pids' in ack else 'FIELD_UNRECORDED',
                       postfailure_cublas_calls=post_calls, postfailure_allocations=post_allocations, postfailure_dma=post_dma,
                       postfailure_enable=post_enable, postfailure_dma_authority=post_authority, failed_origin=end['_origin'])
            case_detail['terminal_attempts'].append(dict(begin=begin, failure=end, cuda_stages=stages,
                daemon_wait=waits, cancellation=cancellations, stop_resolution=ack,
                complete_ns=complete['monotonic_ns']))
        for name in ['metadata.json', 'results.json', 'llm.log', 'train.log', 'pressure.log', 'daemon.trace.log',
                     'native-comparison.json', 'application-storage-validation.json', 'shutdown-single-stream-validation.json']:
            path = folder / name
            if path.exists():
                sources.append(dict(path=str(path), bytes=path.stat().st_size, sha256=digest(path)))
        rows.append(row)
        details.append(case_detail)
    with (OUT / 'exit-cohorts.csv').open('w', newline='') as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader(); writer.writerows(rows)
    (OUT / 'exit-cohorts.json').write_text(json.dumps(rows, indent=2)+'\n')
    (OUT / 'terminal-events.json').write_text(json.dumps(details, indent=2)+'\n')
    (OUT / 'source-manifest.json').write_text(json.dumps(sources, indent=2)+'\n')
    draw(rows)
    fixed = [row for row in rows if row['cohort'] == 'fixed_regression']
    cancelled = [row for row in rows if row['cohort'].startswith('fixed') and row['failed_quiescence_count']]
    summary = dict(runs=len(rows), fixed_regression_runs=len(fixed), fixed_regression_passes=sum(r['original_status']=='PASS' for r in fixed),
        fixed_observed_shutdown_cancellations=len(cancelled),
        fixed_failure_to_os_dead_ms=[r['failure_to_os_dead_ms'] for r in cancelled],
        archived_missing_cuda_error_code=2,
        all_failed_attempts_remain_sync_false=all(r['sync_success'] is False for r in rows if r['failed_quiescence_count']),
        failed_pid_postfailure_cuda_or_dma_or_enable=sum(r[key] or 0 for r in rows for key in
            ['postfailure_cublas_calls','postfailure_allocations','postfailure_dma','postfailure_enable','postfailure_dma_authority']))
    (OUT / 'summary.json').write_text(json.dumps(summary, indent=2)+'\n')
    import shutil
    shutil.copytree(OUT, MIRROR / 'analysis' / 'exit-lifecycle', dirs_exist_ok=replace)
    print(json.dumps(summary, indent=2))


def draw(rows):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    failed = [row for row in rows if row['failed_quiescence_count']]
    labels = ['Archived training', 'Archived LLM', 'Diagnostic reproduction',
              'Fixed / input audit', 'Fixed / seed 21', 'Fixed / seed 22']
    assert len(failed) == len(labels)
    fig, axes = plt.subplots(1, 2, figsize=(11.2, 4.2), gridspec_kw={'width_ratios':[1.6,1]}, sharey=True)
    for index, (row, label) in enumerate(zip(failed, labels)):
        y = len(failed)-1-index
        complete = -row['complete_to_failure_ms']
        dead = row['failure_to_os_dead_ms']
        color = '#888888' if row['cuda_result'] == 'UNRECORDED' else '#b32935'
        for axis in axes:
            axis.plot([complete, 0, dead], [y,y,y], color='#8b9daf', lw=2)
            axis.scatter([complete], [y], color='#476b91', marker='o', s=33, zorder=3)
            axis.scatter([0], [y], color=color, marker='x', s=55, zorder=4)
            axis.scatter([dead], [y], color='#177b67', marker='D', s=34, zorder=4)
        axes[1].text(dead+2, y, f'{dead:.2f} ms', va='center', fontsize=9)
    axes[0].set_yticks(range(len(failed)), labels[::-1])
    axes[0].set_xlim(min(-r['complete_to_failure_ms'] for r in failed)-25, max(r['failure_to_os_dead_ms'] for r in failed)+16)
    axes[1].set_xlim(-2, max(r['failure_to_os_dead_ms'] for r in failed)+27)
    for axis in axes:
        axis.axvline(0, color='#c8c8c8', ls='--', lw=1)
        axis.grid(axis='x', color='#e7e7e7')
        axis.set_xlabel('Milliseconds relative to failed quiescence')
        axis.spines[['top','right']].set_visible(False)
    axes[0].set_title('Application completion to OS-confirmed exit', fontsize=11)
    axes[1].set_title('Exit confirmation window', fontsize=11)
    fig.suptitle('WSL exit lifecycle: failed CUDA attempt is never a successful sync', fontsize=13)
    handles = [plt.Line2D([],[],color='#476b91',marker='o',ls='',label='Application completed (context only)'),
               plt.Line2D([],[],color='#b32935',marker='x',ls='',label='Failed attempt; new traces identify CUDA code 4'),
               plt.Line2D([],[],color='#888888',marker='x',ls='',label='Archived failed attempt; CUDA code unrecorded'),
               plt.Line2D([],[],color='#177b67',marker='D',ls='',label='OS-confirmed exit / cancellation')]
    fig.legend(handles=handles, loc='lower center', bbox_to_anchor=(0.5,-.01), ncol=1, fontsize=8, frameon=False)
    fig.tight_layout(rect=[0,0.21,1,.93])
    fig.savefig(OUT/'exit-timeline.png', dpi=180, bbox_inches='tight')
    fig.savefig(OUT/'exit-timeline.pdf', bbox_inches='tight')
    plt.close(fig)


if __name__ == '__main__':
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--update-derived', action='store_true', help='Replace only this derived analysis folder; run inputs remain read-only')
    args=parser.parse_args()
    integrate(args.update_derived)
