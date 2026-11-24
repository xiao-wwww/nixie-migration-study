"""Read-only E4 provenance, worker exit and persisted resource receipt audit.

Does not import the experimental code, run commands, read A binary output, or
revalidate E4 numerical/protocol/timing coverage. The only write is a new report.
"""
import argparse
import collections
import hashlib
import json
import os
from pathlib import Path

GIB = 1024 ** 3
CRITICAL_BINDINGS = ('cudaMalloc', 'cudaFree', 'cudaMemcpy', 'cudaLaunchKernel', 'cudaDeviceSynchronize')


def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def rows(path, events_only=False):
    answer = []
    with Path(path).open(encoding='utf-8-sig') as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip() or (events_only and not line.lstrip().startswith('{')):
                continue
            try:
                answer.append(json.loads(line))
            except ValueError as exc:
                raise ValueError(f'{path}:{number}: malformed JSON') from exc
    return answer


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def unique_index(items, key, description):
    answer = {}
    for item in items:
        value = key(item)
        if value in answer:
            raise ValueError(f'duplicate {description}: {value}')
        answer[value] = item
    return answer


def recorded_path(value):
    if os.name == 'nt' and value.startswith('/mnt/') and value[6:7] == '/':
        return Path(value[5].upper() + ':' + value[6:])
    return Path(value)


def monitor_key(observation):
    monitor = observation['monitor']
    return monitor['session'], monitor['seq'], monitor['nonce']


def audit_case(case, batch, manifest, build, source, canonical_hashes, host_cache, batch_nonces):
    root = (batch / case['root']).resolve()
    record = dict(case_id=case['case_id'], root=str(root), status='FAIL', errors=[])
    if not (root / 'completion.json').exists():
        record.update(status='UNEXECUTED_OR_INCOMPLETE')
        return record
    errors = record['errors']

    def need(condition, message):
        if not condition:
            errors.append(message)

    try:
        design = load(root / 'design.json')
        completion = load(root / 'completion.json')
        for name in ('phase', 'mode', 'size_mib', 'seed', 'repeat'):
            need(design[name] == case[name] == completion[name], f'{name} differs from batch plan')
        need(design['A']['kind'] == case['a_kind'] == completion['a_kind'], 'A workload identity differs')
        need(design['timing_policy'] == manifest['timing_policy'], 'Timing policy differs from batch')
        need(design['measurement_policy'] == manifest['measurement_policy'], 'Measurement policy differs')
        need(completion['status'] in ('PASS', 'NOT_COVERED'), 'Execution status failed')
        need(completion['workload_status'] == completion['resource_status'] == 'PASS', 'Workload/resource completion failed')
        record['core_validation_status'] = completion.get('validation_status')
        record['execution_status'] = completion['status']
        need(load(root / 'build-manifest.json') == build, 'Build snapshot values differ')
        need(load(root / 'source-manifest.json') == source, 'Source snapshot values differ')
        for name in ('build', 'source'):
            need(design[f'{name}_manifest_sha256'] == canonical_hashes[name], f'Original {name} artifact hash differs')
        snapshots = {}
        prefixes = dict(worker='e4_worker', controller='e4_case', checker='e4_independent_checker')
        for role, prefix in prefixes.items():
            matches = [name for name, digest in manifest['frozen_files'].items()
                       if Path(name).name.startswith(prefix) and digest == design['script_sha256'][role]]
            need(len(matches) == 1, f'{role} frozen identity not unique')
            if len(matches) == 1:
                name = Path(matches[0]).name
                snapshots[name] = sha(root / 'scripts-snapshot' / name)
                need(snapshots[name] == design['script_sha256'][role], f'{role} actual snapshot hash differs')
        e3name = 'e3_independent_checker.py'
        need(sha(root / 'scripts-snapshot' / e3name) == manifest['frozen_files'][e3name], 'Inherited E3 checker snapshot differs')
        record['script_snapshot_sha256'] = snapshots
        expected_binary = build['source_root'] + '/target/release/nixie'
        expected_library = build['source_root'] + '/target/release/libnixiesidecar.so'
        launches = unique_index(rows(root / 'launch-commands.jsonl'), lambda row: row['role'], 'launch role')
        need(set(launches) == {'A', 'B'}, 'Worker launch roles not exactly A and B')
        need(all(item['argv'][0] == expected_binary for item in launches.values()), 'Worker launcher is not isolated binary')
        daemon = load(root / 'current-daemon.json')
        need(daemon['argv'][0] == expected_binary, 'Daemon is not isolated binary')
        for action in ('evict', 'restore'):
            command = load(root / 'rounds' / '000' / f'{action}.command.json')
            need(command['argv'][:2] == [expected_binary, 'experiment-transfer'] and command['exit_code'] == 0,
                 f'{action} command binary/exit mismatch')
        barrier = load(root / 'exit-barrier.json')
        release = load(root / 'release-workers.json')
        need(barrier == completion['exit_barrier'], 'Completion barrier snapshot differs')
        need(barrier['status'] == 'PASS' and barrier['certified_ns'] <= release['monotonic_ns'], 'Exit barrier not certified before release')
        need(release['session_id'] == design['session_id'] and release['roles'] == ['A', 'B'], 'Release identity differs')
        need(set(completion['exit_codes']) == {'A', 'B'} and all(value == 0 for value in completion['exit_codes'].values()), 'Actual wrapper exit0 missing')
        for role in ('A', 'B'):
            info = load(root / role / 'ready.json')
            finish = load(root / role / 'finish-ready.json')
            result = load(root / role / 'result.json')
            role_barrier = barrier['roles'][role]
            need(info['session_id'] == design['session_id'] and info['sealed_scope'] == design['sealed_scope'], f'{role} sealed session differs')
            need(info['default_stream'] is True and info['submitting_threads'] == 1, f'{role} unsupported runtime scope')
            need(all(info['bindings'][name]['path'] == expected_library and int(info['bindings'][name]['address'], 16) > 0
                     for name in CRITICAL_BINDINGS), f'{role} loaded interception binding differs')
            need(sha(root / role / 'finish-ready.json') == role_barrier['finish_ready_sha256'], f'{role} finish marker hash differs')
            need(all(finish[key] == info[key] for key in ('pid', 'starttime_ticks', 'allocations', 'role', 'seed')), f'{role} live identity/allocation differs')
            need(finish['status'] == 'PASS' and finish['allocation_release_authorized'] is False, f'{role} premature/failed finish')
            allocated = sum(item['bytes'] for item in info['allocations'])
            expected_bytes = design['A']['managed_bytes'] if role == 'A' else design['size_mib'] * 1024 ** 2
            need(allocated == expected_bytes == finish['allocated_bytes'] == result['freed_bytes'], f'{role} held/freed allocation bytes differ')
            need(finish['monotonic_ns'] == role_barrier['finish_ready_ns'] <= barrier['certified_ns'] <= release['monotonic_ns'] <= result['completed_ns'], f'{role} lifecycle ordering differs')
            need(result == completion['workers'][role] and result['status'] == 'PASS', f'{role} result/completion differs')
            need(result['pid'] == info['pid'] and result['starttime_ticks'] == info['starttime_ticks'], f'{role} result identity differs')
            ownership = role_barrier['ownership']
            need(ownership['status'] == 'owned-live' and ownership['pid'] == info['pid']
                 and ownership['identity']['pid'] == info['pid']
                 and ownership['identity']['starttime_ticks'] == info['starttime_ticks']
                 and ownership['identity']['child_pid'] == launches[role]['pid'], f'{role} live ownership differs')
            events = rows(root / f'{role}.log', events_only=True)
            for event_name, expected in (('ready', info), ('finish_ready', finish)):
                matches = [item for item in events if item.get('event') == event_name]
                need(matches == [expected], f'{role} raw {event_name} event differs')
            observed = [item for item in events if item.get('event') == 'exit_release_observed']
            ended = [item for item in events if item.get('event') == 'complete']
            need(len(observed) == len(ended) == 1, f'{role} raw exit lifecycle not unique')
            if len(observed) == len(ended) == 1:
                need(observed[0]['release'] == release and release['monotonic_ns'] <= observed[0]['monotonic_ns'] <= result['completed_ns'] <= ended[0]['monotonic_ns'], f'{role} raw release/complete order differs')
                need(ended[0]['status'] == 'PASS' and all(item['pid'] == info['pid'] and item['role'] == role for item in (observed[0], ended[0])), f'{role} raw exit identity/status differs')
        cleanup = completion['cleanup']
        polls = rows(root / 'cleanup-client-polls.jsonl')
        need(cleanup['status'] == 'PASS' and cleanup['remaining_daemons'] == [] and cleanup['shm_name_exists'] is False, 'Cleanup was not recorded successful')
        need(cleanup['owned_daemon_pids'] == [daemon['daemon_pid']], 'Cleanup daemon ownership differs')
        need(cleanup['client_drain']['status'] == 'PASS' and polls and polls[-1] == cleanup['client_drain']['last_observation'], 'Client drain raw observation differs')
        if polls:
            need(polls[-1]['exit_code'] == 0 and polls[-1]['clients'] == [] and json.loads(polls[-1]['output']) == [], 'Final client drain not empty')
        need(load(root / 'final-clients.log') == [], 'Final client registry not empty')

        host_dir = recorded_path(design['host_guard_directory'])
        host_log = host_dir / 'samples.jsonl'
        cache_key = str(host_log.resolve())
        if cache_key not in host_cache:
            host_cache[cache_key] = unique_index(rows(host_log), lambda row: row['nonce'], 'persisted host nonce')
        host_index = host_cache[cache_key]
        receipts = rows(root / 'host-memory-checks.jsonl')
        receipt_index = unique_index(receipts, lambda row: row['request']['nonce'], 'case host nonce')
        resources = rows(root / 'resource-samples.jsonl')
        queries = rows(root / 'monitor' / 'monitor-queries.jsonl')
        query_index = unique_index(queries, lambda row: monitor_key(row['observation']), 'NVML query identity')
        need(resources and len(resources) == len(receipts) == len(queries), 'Resource/host/NVML sample counts differ or empty')
        need(load(root / 'monitor' / 'monitor-identity.json') == design['monitor'], 'Monitor identity differs from design')
        monitor_scripts = {'helper_sha256': 'nvml_persistent_probe.py', 'helper_v1_dependency_sha256': 'nvml_memory_probe.py',
                           'sampler_sha256': 'sampler.py', 'original_launcher_sha256': 'launcher.py', 'integration_sha256': 'monitor_cohort_v2.py'}
        for key, name in monitor_scripts.items():
            need(sha(root / 'scripts-snapshot' / name) == design['monitor'][key], f'Monitor snapshot {name} differs')
        sample_nonces = set()
        sample_keys = set()
        session_sequences = collections.defaultdict(list)
        minima = dict(windows_bytes=None, wsl_bytes=None, gpu_bytes=None)
        for sample in resources:
            host = sample['windows']
            nonce = host['request']['nonce']
            need(nonce not in sample_nonces, 'Reused host receipt in resource samples')
            sample_nonces.add(nonce)
            prior_case = batch_nonces.setdefault(nonce, case['case_id'])
            need(prior_case == case['case_id'], f'Host nonce reused across cases: {prior_case}')
            need(receipt_index.get(nonce) == host, 'Resource receipt differs from host-check ledger')
            need(host_index.get(nonce) == host['response'], 'Nonce response differs from persisted Windows guard')
            need(host['status'] == 'PASS' and not host.get('mismatched_response_nonces') and not host.get('error'), 'Host receipt contains failure/mismatched nonce')
            need(host['provider'] == 'Windows_GlobalMemoryStatusEx_unique_nonce_guard_v3' and host['response']['nonce'] == nonce, 'Host provider/nonce differs')
            need(all(host[key] == host['response'][key] for key in ('available_bytes', 'total_bytes', 'monitor_pid', 'observed_unix_ms')), 'Host summary differs from response')
            required_floor = design['windows_start_floor_bytes'] if sample['phase'] == 'idle' else design['windows_runtime_floor_bytes']
            need(host['available_bytes'] >= host['minimum_bytes'] >= required_floor, 'Windows sample below declared floor')
            need(host['start_monotonic_ns'] <= host['request_published_monotonic_ns'] <= host['response_received_monotonic_ns'] <= host['finish_monotonic_ns'] <= host['deadline_monotonic_ns'], 'Host receipt temporal order/freshness invalid')
            need(host['deadline_monotonic_ns'] - host['start_monotonic_ns'] == 3_000_000_000
                 and host['roundtrip_ns'] == host['finish_monotonic_ns'] - host['start_monotonic_ns'], 'Host receipt deadline/duration differs')
            observation = sample['resources']
            monitor = observation['monitor']
            key = monitor_key(observation)
            need(key not in sample_keys, 'Reused NVML receipt in resource samples')
            sample_keys.add(key)
            raw = query_index.get(key)
            need(raw is not None and raw['success'] is True and raw['observation'] == observation, 'NVML raw observation differs')
            need(monitor['status'] == 'OK' and monitor['errors'] == [] and monitor['calls']
                 and all(item['nvml_result'] == 0 for item in monitor['calls']), 'NVML status/call failure')
            need(monitor['gpu_uuid'] == design['gpu_uuid'] and monitor['gpu_index'] == 0
                 and monitor['library_path'] == '/usr/lib/wsl/lib/libnvidia-ml.so.1', 'NVML target/library differs')
            need(monitor['free_bytes'] == observation['gpu_free_bytes'] >= design['gpu_floor_bytes']
                 and observation['mem_available_bytes'] >= design['wsl_floor_bytes'], 'GPU/WSL sample below floor')
            need(monitor['gpu_floor_bytes'] == design['gpu_floor_bytes'] and monitor['ram_floor_bytes'] == design['wsl_floor_bytes'], 'Monitor floors differ from design')
            need(monitor['parent_start_ns'] <= monitor['ram_query_start_ns'] <= monitor['ram_query_end_ns'] <= monitor['query_start_ns']
                 <= monitor['memory_query_start_ns'] <= monitor['memory_query_end_ns'] <= monitor['query_end_ns'] <= monitor['parent_end_ns'] <= sample['monotonic_ns'], 'NVML/RAM query temporal order invalid')
            need(monitor['parent_duration_ns'] == monitor['parent_end_ns'] - monitor['parent_start_ns']
                 and monitor['parent_duration_ns'] <= 3_000_000_000 and monitor['timeout_seconds'] == 3.0, 'NVML query duration/freshness invalid')
            if raw is not None:
                need(raw['begin_ns'] <= monitor['parent_start_ns'] <= monitor['parent_end_ns'] <= raw['end_ns'] <= sample['monotonic_ns'], 'NVML raw envelope differs')
            need(sample.get('inventory_error') is None and not sample.get('error'), 'Resource sample contains error')
            scope = sample['inventory_scope']
            need(scope in ('strict_live_ownership', 'resource_only_after_certified_exit_release'), 'Unknown inventory scope')
            if scope == 'resource_only_after_certified_exit_release':
                need(sample['monotonic_ns'] >= release['monotonic_ns'], 'Resource-only scope before certified release')
            session_sequences[monitor['session']].append(monitor['seq'])
            for metric, value in (('windows_bytes', host['available_bytes']), ('wsl_bytes', observation['mem_available_bytes']), ('gpu_bytes', observation['gpu_free_bytes'])):
                minima[metric] = value if minima[metric] is None else min(minima[metric], value)
        need(set(receipt_index) == sample_nonces and set(query_index) == sample_keys, 'Orphan/missing resource receipt')
        need(len(session_sequences) == 1 and all(seq == list(range(1, len(seq) + 1)) for seq in session_sequences.values()), 'NVML sequence not continuous in one session')
        record.update(resource_samples=len(resources), host_receipts=len(receipts), nvml_queries=len(queries),
                      host_guard_samples_file=str(host_log), resource_minima=minima, loaded_interceptor_path=expected_library,
                      declared_binary_sha256=build['binary_sha256'], completion_sha256=sha(root / 'completion.json'),
                      exit_barrier_sha256=sha(root / 'exit-barrier.json'), release_sha256=sha(root / 'release-workers.json'))
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        errors.append(f'{type(exc).__name__}: {exc}')
    record['status'] = 'FAIL' if errors else 'PASS'
    return record


def run(batch, case_ids, output):
    batch = Path(batch).resolve()
    if batch.is_file():
        batch = batch.parent
    manifest = load(batch / 'design.json')
    errors = []
    for name, expected in manifest['frozen_files'].items():
        try:
            if sha(batch.parent / name) != expected:
                errors.append(f'Frozen original input changed: {name}')
        except OSError as exc:
            errors.append(str(exc))
    build_path = batch.parent / 'build-bounded-01' / 'build-manifest.json'
    source_path = batch.parent / 'core-bounded-source-review' / 'source-manifest.json'
    build, source = load(build_path), load(source_path)
    canonical_hashes = dict(build=sha(build_path), source=sha(source_path))
    if build['status'] != 'PASS' or build['source_manifest_sha256'] != canonical_hashes['source']:
        errors.append('Canonical build/source identity or status failed')
    available = {case['case_id'] for case in manifest['cases']}
    if len(available) != len(manifest['cases']) or manifest['planned_runs'] != len(manifest['cases']):
        errors.append('Batch case identities/denominator inconsistent')
    unknown = set(case_ids) - available
    if unknown:
        errors.append(f'Unknown requested case ids: {sorted(unknown)}')
    selected = [case for case in manifest['cases'] if not case_ids or case['case_id'] in case_ids]
    host_cache, batch_nonces = {}, {}
    records = [audit_case(case, batch, manifest, build, source, canonical_hashes, host_cache, batch_nonces) for case in selected]
    counts = collections.Counter(record['status'] for record in records)
    status = 'FAIL' if errors or counts['FAIL'] else ('INCOMPLETE' if counts['UNEXECUTED_OR_INCOMPLETE'] or not records else 'PASS')
    result = dict(schema='e4-provenance-resource-audit-v1', status=status, errors=errors,
                  planned_cases=manifest['planned_runs'], selected_cases=len(selected), completed_cases=sum(record['status'] != 'UNEXECUTED_OR_INCOMPLETE' for record in records),
                  status_counts=dict(counts), full_batch_audited=not case_ids and len(records) == manifest['planned_runs'] and not counts['UNEXECUTED_OR_INCOMPLETE'],
                  cases=records, original_manifest_sha256=sha(batch / 'design.json'), auditor_sha256=sha(Path(__file__)),
                  scope='Supplementary provenance, successful worker exit, cleanup records, and every persisted Windows/NVML resource receipt only. The frozen E4 checker separately establishes numerical/protocol/timing coverage. JSON snapshots are compared by complete parsed values plus original artifact byte hashes; script snapshots use original byte hashes.',
                  limitations=['Loaded critical binding paths were observed by each worker; historical in-memory library bytes were not independently hashed. Binary byte identities are the frozen build manifest declaration.',
                               'Exit0 and final daemon/SHM cleanup are historical controller records; raw client-drain and worker lifecycle logs are cross-checked. This audit does not inspect current OS/GPU state.',
                               'No large A output or E3 prerequisite report is read, and E4 compute, migration, or timing results are not revalidated. A selected-case PASS does not mean the entire batch passed.'])
    output = Path(output) if output else batch / 'provenance-resource-audit.json'
    with output.open('x', encoding='utf-8') as stream:
        json.dump(result, stream, indent=2)
        stream.write('\n')
    print(json.dumps(dict(status=status, planned_cases=result['planned_cases'], selected_cases=len(selected), status_counts=dict(counts),
                          output=str(output), errors=errors, failed_cases=[dict(case_id=row['case_id'], errors=row['errors']) for row in records if row['errors']]), indent=2))
    return 1 if status == 'FAIL' else 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('batch', type=Path)
    parser.add_argument('--case-id', action='append', default=[])
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    raise SystemExit(run(args.batch, args.case_id, args.output))
