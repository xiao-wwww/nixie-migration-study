"""Independent, CPU-only replay of E5 full managed-resident pressure evidence.

This analysis never authorizes execution. It is deliberately separate from the
capacity analyzer: it reconstructs exact generation sets from credit mutations,
maps and locked inventory witnesses, rather than accepting its claimed bound.
It preserves every candidate interval, including rejected candidates. Reported
bytes describe the frozen allocator's managed residency, not physical GPU OOM
or minimum memory after an alternative cache policy.
"""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import re

MIB = 1024 ** 2
ROLES = ('A', 'B', 'C')
PROTOCOL_SHA = '548b69e4015a3d624eb5490a4bb31cdf5c92345c54537fe1b181c567dc5db1fa'
EVENTS = {'e5_credit', 'allocation_map', 'e5_sidecar', 'e5_cohort',
          'migration_start', 'migration_end', 'gpu_space_token',
          'shm_ready_publish', 'shm_ready_acquire'}


def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(MIB), b''):
            h.update(block)
    return h.hexdigest()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def integer(value, minimum=0):
    return type(value) is int and value >= minimum


def pointer(event):
    return {k: event[k] for k in ('_file', '_line', 'monotonic_ns') if k in event}


def handles(value):
    result = {}
    for row in value:
        key = (row['idx'], row['generation'])
        require(key not in result and all(integer(x, 1) for x in key)
                and integer(row['bytes'], 1), 'Duplicate or malformed generation')
        result[key] = row['bytes']
    return result


def allocations(value):
    result = {}
    generations = set()
    for row in value:
        base = row['pointer']
        current = handles(row['handles'])
        require(integer(base, 1) and base not in result and row['bytes'] == sum(current.values()),
                'Invalid allocation extent or duplicate pointer')
        require(not generations.intersection(current), 'Generation occurs in multiple allocations')
        generations.update(current)
        result[base] = {'bytes': row['bytes'], 'handles': current}
    ranges = sorted((base, base + row['bytes']) for base, row in result.items())
    require(all(right <= following for (_, right), (following, _) in zip(ranges, ranges[1:])),
            'Allocation pointer ranges overlap within one process')
    return result


def flatten(value):
    result = {}
    for base, row in value.items():
        offset = 0
        for key, size in row['handles'].items():
            result[key] = {'bytes': size, 'base': base + offset, 'allocation_pointer': base}
            offset += size
    return result


class Inputs:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.hashes = {}

    def path(self, name):
        target = (self.root / name).resolve()
        require(target.is_relative_to(self.root), 'Raw input escaped case root')
        return target

    def js(self, name):
        target = self.path(name)
        raw = target.read_bytes()
        self.hashes[str(name).replace('\\', '/')] = hashlib.sha256(raw).hexdigest()
        return json.loads(raw.decode('utf-8-sig'))

    def bind(self, report):
        for name, expected in report['inputs_sha256'].items():
            actual = sha(self.path(name))
            require(actual == expected, 'Protocol-bound raw input changed: ' + name)
            self.hashes[str(name).replace('\\', '/')] = actual

    def events(self, name):
        rows = []
        h = hashlib.sha256()
        with self.path(name).open('rb') as stream:
            for number, raw in enumerate(stream, 1):
                h.update(raw)
                line = raw.decode('utf-8').strip()
                if 'NIXIE_EVENT ' in line:
                    line = line.split('NIXIE_EVENT ', 1)[1]
                elif not line.startswith('{'):
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    # A malformed event-shaped record is never silently dropped.
                    require('event_type' not in line, 'Malformed raw event ' + name + ':' + str(number))
                    continue
                if isinstance(row, dict) and row.get('event_type') in EVENTS:
                    rows.append(dict(row, _file=name, _line=number))
        actual = h.hexdigest()
        require(name not in self.hashes or self.hashes[name] == actual, 'Trace changed while reading')
        self.hashes[name] = actual
        return rows


def role_identity(row, role, config):
    identity = config['roles'][role]
    return (row.get('session_id') == config['session_id'] and row.get('role') == role
            and row.get('pid') == identity['pid']
            and row.get('starttime_ticks') == identity['starttime_ticks'])


def replay(events, config):
    """Independently replay reserve/commit/free; do not take snapshots on faith."""
    series = {role: [] for role in ROLES}
    lifetime = {role: {} for role in ROLES}
    maps = {role: {} for role in ROLES}
    for role in ROLES:
        active, pending = {}, {}
        previous_time = -1
        pid = config['roles'][role]['pid']
        source = role + '.log'
        for event in (e for e in events if e['_file'] == source):
            timestamp = event['monotonic_ns']
            require(integer(timestamp), 'Malformed sidecar event timestamp')
            if event['event_type'] == 'allocation_map':
                require(event.get('e5') is True and event['pid'] == pid, 'Map is outside E5 role scope')
                match = re.fullmatch(r'(\d+)<(\d+)>', event['allocation_id'])
                require(match is not None, 'Malformed map generation')
                key = tuple(map(int, match.groups()))
                require(key not in maps[role], 'Repeated generation map')
                maps[role][key] = event
                continue
            if event['event_type'] != 'e5_credit':
                continue
            require(role_identity(event, role, config), 'Credit role/PID generation/session mismatch')
            phase, extra = event['phase'], event['extra']
            if phase == 'primary_context_verified':
                require(extra['device'] == 0 and extra['current'] == extra['primary']
                        and extra['current'] not in (0, None, '0x0')
                        and extra['checked_on_each_covered_submission'] is True,
                        'Primary context metadata mismatch')
                continue
            require(phase in ('reserve', 'commit', 'free'), 'Failed/rollback/unknown credit phase')
            # Gate ACKs and submit-thread records can interleave in the log.
            # Only mutation order belongs to this single-submitter ledger.
            require(timestamp >= previous_time, 'Credit mutation time regressed')
            previous_time = timestamp
            if phase == 'reserve':
                tid = extra['transaction_id']
                require(extra['success'] is True and integer(tid, 1) and tid not in pending
                        and integer(extra['bytes'], 1), 'Unsuccessful or duplicate reservation')
                pending[tid] = extra['bytes']
            elif phase == 'commit':
                tid, base = extra['transaction_id'], extra['pointer']
                extent = allocations([{'pointer': base, 'bytes': extra['bytes'], 'handles': extra['handles']}])
                require(pending.pop(tid, None) == extra['bytes'] and base not in active,
                        'Commit lacks exact prior reservation or overwrites allocation')
                active.update(extent)
                for key, row in flatten(extent).items():
                    require(key not in lifetime[role], 'Generation committed twice')
                    lifetime[role][key] = dict(row, commit_ns=timestamp, free_ns=None,
                                              commit=pointer(event))
            else:
                base = extra['pointer']
                extent = allocations([{'pointer': base, 'bytes': extra['bytes'], 'handles': extra['handles']}])
                require(extra['success'] is True and active.get(base) == extent[base],
                        'Free does not match current complete allocation')
                del active[base]
                for key in extent[base]['handles']:
                    lifetime[role][key].update(free_ns=timestamp, free=pointer(event))
            recorded = extra['credit']
            committed = sum(row['bytes'] for row in active.values())
            pending_bytes = sum(pending.values())
            require(allocations(recorded['allocations']) == active
                    and recorded['logical_committed_bytes'] == committed
                    and recorded['pending_bytes'] == pending_bytes
                    and recorded['cap_bytes'] == config['roles'][role]['quota_bytes']
                    and committed + pending_bytes <= recorded['cap_bytes'],
                    'Post-mutation snapshot differs from independent transaction replay')
            series[role].append(dict(monotonic_ns=timestamp, phase=phase,
                allocations={base: {'bytes': row['bytes'], 'handles': dict(row['handles'])}
                             for base, row in active.items()},
                pending_bytes=pending_bytes, committed_bytes=committed, raw=pointer(event)))
        require(series[role] and not pending, 'Role lacks complete credit history or retains pending transaction')
        for key, event in maps[role].items():
            life = lifetime[role].get(key)
            require(life is not None and life['commit_ns'] <= event['monotonic_ns']
                    and life['base'] == event['base'] and life['bytes'] == event['bytes'],
                    'Map does not match exact committed generation extent')
        require(set(maps[role]) == set(lifetime[role]), 'Committed generation lacks map')
    return series, lifetime, maps


def last_at(rows, timestamp):
    previous = [row for row in rows if row['monotonic_ns'] <= timestamp]
    return previous[-1] if previous else None


def witness_candidates(events, inventory_acks, role, config, window, expected, where):
    matches = []
    for event in events:
        if event['event_type'] != 'e5_sidecar' or event.get('phase') != 'ack':
            continue
        ack = event['ack']
        if not role_identity(ack, role, config) or not window[0] <= event['monotonic_ns'] < window[1]:
            continue
        if ack not in inventory_acks:
            continue
        on, off = handles(ack['on_gpu_handles']), handles(ack['off_gpu_handles'])
        all_rows = flatten(allocations(ack['credit']['allocations']))
        if (ack['device'] == 0 and ack['managed_inventory_complete'] is True
                and ack['credit']['pending_bytes'] == 0
                and all_rows == expected
                and ack['credit']['logical_committed_bytes'] == sum(row['bytes'] for row in expected.values())
                and (on == {key: row['bytes'] for key, row in expected.items()} and not off
                     if where == 'gpu' else off == {key: row['bytes'] for key, row in expected.items()} and not on)):
            matches.append(event)
    return matches


def eligible_intervals(config, series, lifetime, maps, events, inventory_acks,
                       window, release_begin, sealed, retirements, named_sets):
    """Pure enumeration core suitable for small adversarial CPU fixtures."""
    require(window[0] < window[1], 'No positive shared full-C-state window')
    sealed_set = flatten(allocations(sealed['credit']['allocations']))
    require(handles(sealed['handles']) == {k: v['bytes'] for k, v in sealed_set.items()}
            and sealed['payload_bytes'] == sum(v['bytes'] for v in sealed_set.values()),
            'Sealed whole-B allocation and generation sets differ')
    boundaries = {window[0], window[1]}
    for role in ('A', 'C'):
        boundaries.update(row['monotonic_ns'] for row in series[role]
                          if window[0] < row['monotonic_ns'] < window[1])
        boundaries.update(row['monotonic_ns'] for row in maps[role].values()
                          if window[0] < row['monotonic_ns'] < window[1])
    boundaries = sorted(boundaries)
    migrations = [e for e in events if e['event_type'] in ('migration_start', 'migration_end')]
    require(not any(e.get('pid') in {config['roles'][r]['pid'] for r in ('A', 'C')}
                    for e in migrations), 'A/C migration invalidates persistent residency inference')
    require(not any(window[0] <= row['monotonic_ns'] < window[1] for row in series['B']),
            'B credit mutated while whole B must remain held')
    b_witness = witness_candidates(events, inventory_acks, 'B', config, window, sealed_set, 'shm')
    rows = []
    for left, right in zip(boundaries, boundaries[1:]):
        reasons, selected, witnesses = [], {}, {}
        b_state = last_at(series['B'], left)
        if not b_state or b_state['pending_bytes'] != 0 or flatten(b_state['allocations']) != sealed_set:
            reasons.append('B current whole held ledger differs')
        if not b_witness:
            reasons.append('No raw bound full-B off-GPU inventory witness')
        for role in ('A', 'C'):
            state = last_at(series[role], left)
            if not state:
                reasons.append(role + ' lacks carried full credit state')
                continue
            current = flatten(state['allocations'])
            selected[role] = current
            if state['pending_bytes'] != 0 or not current:
                reasons.append(role + ' pending reservation or empty managed inventory')
            if not named_sets[role].issubset(current):
                reasons.append(role + ' complete current set omits persistent named storage generation')
            for key, row in current.items():
                life, mapping = lifetime[role][key], maps[role].get(key)
                if life['commit_ns'] > left or mapping is None or mapping['monotonic_ns'] > left:
                    reasons.append(role + ' generation not yet committed and mapped: ' + repr(key))
                if life['free_ns'] is not None:
                    if life['free_ns'] < release_begin[role]:
                        reasons.append(role + ' generation freed before role release_begin: ' + repr(key))
                else:
                    retired = retirements[role]
                    terminal = flatten(allocations(retired['terminal_allocations']))
                    if terminal.get(key) != row or retired['daemon_guard_completed_ns'] < release_begin[role]:
                        reasons.append(role + ' no-free generation lacks verified later ownership retirement: ' + repr(key))
            found = witness_candidates(events, inventory_acks, role, config, window, current, 'gpu')
            found = [e for e in found if all(lifetime[role][key]['commit_ns'] <= e['monotonic_ns']
                                           and maps[role][key]['monotonic_ns'] <= e['monotonic_ns']
                                           and (lifetime[role][key]['free_ns'] is None
                                                or e['monotonic_ns'] < lifetime[role][key]['free_ns'])
                                           for key in current)]
            if not found:
                reasons.append(role + ' no exact whole-set raw bound on-GPU witness in common window')
            witnesses[role] = [pointer(e) for e in found]
        eligible = not reasons
        extent = {role: sum(row['bytes'] for row in value.values()) for role, value in selected.items()}
        rows.append(dict(interval_ns=[left, right], eligible=eligible, rejected_reasons=reasons,
                         role_bytes=extent, B_exact_sealed_bytes=sealed['payload_bytes'],
                         counterfactual_ABC_bytes=sum(extent.values()) + sealed['payload_bytes'] if eligible else None,
                         selected_generations={role: [dict(role=role, pid=config['roles'][role]['pid'],
                             starttime_ticks=config['roles'][role]['starttime_ticks'], idx=key[0], generation=key[1], **value)
                             for key, value in sorted(current.items())] for role, current in selected.items()},
                         residency_witnesses=witnesses, B_off_witnesses=[pointer(e) for e in b_witness]))
    qualified = [row for row in rows if row['eligible']]
    maximum = max((row['counterfactual_ABC_bytes'] for row in qualified), default=None)
    return dict(common_window_ns=window, candidate_intervals=rows, qualified_intervals=len(qualified),
                rejected_intervals=len(rows) - len(qualified), maximum_counterfactual_ABC_bytes=maximum,
                maximum_tied_intervals=[row['interval_ns'] for row in qualified if row['counterfactual_ABC_bytes'] == maximum],
                no_qualified_interval='MISSING_NO_QUALIFIED_COMMON_INTERVAL' if not qualified else None)


def audit_case(root, protocol_report, expected_protocol_sha256):
    source = Inputs(root)
    errors, missing, details = [], [], {}
    try:
        require(sha(protocol_report) == expected_protocol_sha256, 'Externally bound protocol report changed')
        report = json.loads(Path(protocol_report).read_text(encoding='utf-8-sig'))
        require(report['schema'] == 'e5-three-role-protocol-audit-v3'
                and report['checker_sha256'] == PROTOCOL_SHA and report['status'] == 'PASS'
                and report['protocol_verified'] is True and not report['errors'] and not report['missing'],
                'Complete frozen protocol-v3 PASS is required')
        source.bind(report)
        design, config, completion = (source.js(name) for name in ('design.json', 'cohort-config.json', 'completion.json'))
        require(design['strategy'] in ('global', 'local') and design['phase'] in ('calibration', 'pilot'),
                'Only complete migration calibration/pilot cases can supply this counterfactual')
        require(design['session_id'] == config['session_id'] and design['strategy'] == config['strategy'], 'Case/config identity mismatch')
        require(completion['status'] == 'PASS_EXECUTION_PENDING_INDEPENDENT_COHORT_AUDIT'
                and completion['exit_codes'] == {'A': 0, 'B': 0, 'C': 0}
                and completion['cleanup']['status'] == 'PASS', 'Incomplete execution/exit/cleanup')
        for role in ROLES:
            numerical = source.js('numerical-audits/' + role + '.json')
            require(numerical['status'] == 'PASS' and numerical['checker_sha256'] == design['script_sha256']['role_checker']
                    and not numerical['errors'] and not numerical['missing'], 'Exact complete Native comparison missing: ' + role)
            source.bind(numerical)
        events = []
        for name in ('A.log', 'B.log', 'C.log', 'daemon.trace.log'):
            events.extend(source.events(name))
        series, lifetime, maps = replay(events, config)
        a_storage = source.js('A/warm-ready.storages.json')
        c_storage = source.js('C/first-optimizer-state-ready.storages.json')
        first_c = source.js('C/first-step-ready.json')
        require(role_identity(first_c, 'C', config) and first_c['completed_steps'] == 1
                and first_c['optimizer_materialized'] is True, 'C full Adam/gradient step not established')
        releases = {role: source.js(role + '/gpu-release-candidate.json') for role in ('A', 'C')}
        for role, value in releases.items():
            require(role_identity(value, role, config) and 0 < value['release_begin_ns'] <= value['release_end_ns'] <= value['monotonic_ns'],
                    'Release boundary identity or ordering mismatch')
        operations = {}
        for path in sorted((source.root / 'operations').glob('*/response.json')):
            response = source.js(str(path.relative_to(source.root)))
            command = source.js(str((path.parent / 'command.json').relative_to(source.root)))
            require(response['action'] not in operations, 'Operation action duplicated')
            operations[response['action']] = (response, command)
        window = [max(first_c['monotonic_ns'], a_storage['monotonic_ns'], operations['arrival'][0]['completed_monotonic_ns']),
                  min(*(value['release_begin_ns'] for value in releases.values()), operations['restore_b'][1]['start_ns'])]
        inventory_acks = []
        for path in sorted((source.root / 'inventories').glob('*/response.json')):
            value = source.js(str(path.relative_to(source.root)))
            require(value['session_id'] == config['session_id'], 'Inventory belongs to another session')
            inventory_acks.extend(value['observations'])
        sealed = source.js('B-sealed-inventory.json')
        named_sets = {}
        for role, storage in [('A', a_storage), ('C', c_storage)]:
            require(role_identity(storage, role, config), 'Named storage identity mismatch')
            keys = set()
            for row in storage['storages']:
                if row['bytes'] == 0:
                    continue
                left, right = row['pointer'], row['pointer'] + row['bytes']
                overlaps = [(key, mapping) for key, mapping in maps[role].items()
                            if mapping['monotonic_ns'] <= storage['monotonic_ns']
                            and max(left, mapping['base']) < min(right, mapping['base'] + mapping['bytes'])]
                ranges = sorted((max(left, m['base']), min(right, m['base'] + m['bytes'])) for _, m in overlaps)
                covered = left
                for start, end in ranges:
                    require(start <= covered, 'Named storage map has a gap')
                    covered = max(covered, end)
                require(covered == right, 'Named storage lacks complete generation map')
                keys.update(key for key, _ in overlaps)
            named_sets[role] = keys
        retired = {}
        for role in ROLES:
            credit = report['details']['credit_replay'][role]
            retirement = credit['ownership_retirement']
            require(retirement['status'] == 'PROCESS_EXIT_OWNERSHIP_RETIRED'
                    and retirement['identity'] == {k: config['roles'][role][k] for k in ('pid', 'starttime_ticks')}
                    and credit['final_pending'] == 0, 'Verified ownership retirement identity mismatch')
            retired[role] = dict(retirement, terminal_allocations=credit['terminal_allocations'])
        details = eligible_intervals(config, series, lifetime, maps, events, inventory_acks, window,
            {role: value['release_begin_ns'] for role, value in releases.items()}, sealed, retired, named_sets)
        details['role_reservation_upper_bytes'] = {role: max(row['committed_bytes'] + row['pending_bytes'] for row in series[role]) for role in ROLES}
        details['pair_conservative_upper_bytes'] = {pair: sum(details['role_reservation_upper_bytes'][role] for role in roles)
            for pair, roles in [('AB', ('A', 'B')), ('AC', ('A', 'C')), ('AB_restore', ('A', 'B'))]}
        details['named_storage_generations'] = {role: [list(key) for key in sorted(keys)] for role, keys in named_sets.items()}
        details['B_both_directions'] = [{'action': t['action'], 'bytes': sum(row['end']['bytes'] for row in t['copies'])}
                                      for t in report['details']['transfers']]
        require(details['B_both_directions'] == [{'action': 'arrival', 'bytes': sealed['payload_bytes']},
                                                {'action': 'restore_b', 'bytes': sealed['payload_bytes']}],
                'Complete exact whole-B roundtrip missing')
        if details['no_qualified_interval']:
            missing.append(details['no_qualified_interval'])
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        errors.append(repr(exc))
    return dict(schema='e5-independent-resident-pressure-audit-v2',
        status='FAIL' if errors else 'INCOMPLETE' if missing else 'PASS_RAW_RESIDENT_BOUND',
        formal_eligible=False, cap_selected=False, errors=errors, missing=missing, details=details,
        checker_sha256=sha(__file__), protocol_checker_sha256=PROTOCOL_SHA,
        protocol_report_sha256=expected_protocol_sha256, inputs_sha256=source.hashes,
        limits=['Frozen allocator managed VMM counterfactual; not physical OOM or irreducible tensor demand.',
                'B remains at its cooperative sealed checkpoint; no actual simultaneous ABC execution is claimed.',
                'Per-role maxima summed here are conservative pair upper bounds, never simultaneous lower observations.',
                'Resources, startup, full provenance, pending scene and six-pilot admission are separate gates.',
                'Ownership retirement closes residual lifetime without fabricating a free event or precise physical release.'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', required=True)
    parser.add_argument('--protocol-report', required=True)
    parser.add_argument('--protocol-sha256', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    result = audit_case(args.root, args.protocol_report, args.protocol_sha256)
    Path(args.output).write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({key: result[key] for key in ('status', 'formal_eligible', 'errors', 'missing')}))
