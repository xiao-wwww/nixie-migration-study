"""Pure, prospective E5 restore scheduling and dispatch receipt checks.

No I/O, clock reads, GPU/host queries, pending-request inspection, RPC or retry.
The controller owns marker validation, the single dispatch and the immutable
latest complete root-thread sample. This module can be embedded unchanged.
"""
import hashlib
import json

MIB = 1024 ** 2
WINDOWS_RUNTIME_FLOOR = 1024 * MIB
WSL_RUNTIME_FLOOR = 1536 * MIB
GPU_RUNTIME_FLOOR = 1024 * MIB
MAX_RECEIPT_AGE_NS = 3_000_000_000


def _integer(value, minimum=0):
    return type(value) is int and value >= minimum


def select_restore_arrival(epoch_ns, offsets_ns, eligible_ns, selection_ns):
    """Select exactly one original strictly future arrival, never a request state.

    eligible_ns follows C real exit, numerical PASS and c_released completion.
    selection_ns is captured by the controller after those prerequisites. The
    fixed 48-entry schedule is mandatory; request IDs are zero-based indices.
    """
    if not all(_integer(t) for t in (epoch_ns, eligible_ns, selection_ns)):
        raise ValueError('Timestamps must be nonnegative integer monotonic ns')
    if selection_ns < eligible_ns:
        raise ValueError('Selection precedes restore eligibility')
    if not isinstance(offsets_ns, (list, tuple)) or len(offsets_ns) != 48:
        raise ValueError('Exactly 48 original A arrival offsets are required')
    if not all(_integer(t) for t in offsets_ns):
        raise ValueError('Offsets must be nonnegative integer ns')
    offsets = tuple(offsets_ns)
    steady = tuple(i * 1_000_000_000 for i in range(48))
    burst = tuple((i // 4) * 4_000_000_000 for i in range(48))
    if offsets not in (steady, burst):
        raise ValueError('Only the original steady or burst schedule is allowed')
    candidates = [(epoch_ns + offset, index) for index, offset in enumerate(offsets)
                  if epoch_ns + offset > selection_ns]
    common = dict(schema='e5-restore-slot-selection-v1', epoch_ns=epoch_ns,
                  eligible_ns=eligible_ns, selection_ns=selection_ns,
                  schedule='steady' if offsets == steady else 'burst',
                  original_request_count=48, reselection_allowed=False,
                  uses_pending_or_latency=False)
    if not candidates:
        return dict(common, status='NOT_COVERED',
                    action='immediate_for_work_completion_NC',
                    reason='NO_ORIGINAL_STRICTLY_FUTURE_ARRIVAL',
                    request_id=None, scheduled_ns=None,
                    planned_wait_from_selection_ns=0, forced_scene_not_covered=True)
    scheduled, request_id = min(candidates)
    return dict(common, status='SELECTED', action='await_original_arrival_marker_once',
                request_id=request_id, scheduled_ns=scheduled,
                planned_wait_from_selection_ns=scheduled-selection_ns,
                forced_scene_not_covered=False,
                marker_requirement='Exact session/request_id/scheduled_ns; emitted_ns >= scheduled_ns. '
                                   'Controller observes the original publisher marker before one dispatch. '
                                   'Actual copy-window pending coverage remains independently checked.')


def select_restore_slot(selection_ns, epoch_ns, offsets_ns):
    """Three-argument compatibility entry; caller separately records eligibility."""
    return select_restore_arrival(epoch_ns, offsets_ns, selection_ns, selection_ns)


def validate_restore_dispatch_sample(sample, now_ns, payload_bytes,
                                     expected_monitor_session, expected_gpu_uuid):
    """Validate one detached, already completed PASS resource sample, without I/O.

    The caller publishes only complete rows under a lock and passes its latest
    immutable row. This helper cannot establish 'latest' without that caller
    invariant. Canonical SHA identifies normalized JSON, NOT raw JSONL bytes.
    Freshness is conservative: host request publication, RAM query start and
    GPU memory query start must each be at most 3 seconds before dispatch.
    """
    result = dict(schema='e5-restore-dispatch-sample-v1', status='FAIL', errors=[],
                  sample_number=None, sample_canonical_sha256=None,
                  canonical_json='UTF-8; sort_keys=True; separators=(comma,colon); ensure_ascii=False; allow_nan=False',
                  dispatch_monotonic_ns=now_ns, B_payload_bytes=payload_bytes,
                  maximum_receipt_age_ns=MAX_RECEIPT_AGE_NS,
                  queries_performed=0, uses_pending_or_latency=False,
                  latest_immutable_row_authority='Controller root-thread publication under lock; not inferred here')
    errors = result['errors']
    try:
        encoded = json.dumps(sample, sort_keys=True, separators=(',', ':'),
                             ensure_ascii=False, allow_nan=False).encode('utf-8')
        row = json.loads(encoded)
        result['sample_canonical_sha256'] = hashlib.sha256(encoded).hexdigest()
    except (TypeError, ValueError, OverflowError) as error:
        errors.append('SAMPLE_NOT_FINITE_JSON:' + type(error).__name__)
        return result

    def need(condition, code):
        if not condition:
            errors.append(code)

    def chain(values, code):
        need(all(_integer(t) for t in values) and
             all(a <= b for a, b in zip(values, values[1:])), code)

    def age(timestamp, label):
        if not _integer(timestamp) or not _integer(now_ns):
            errors.append(label + '_INVALID_TIMESTAMP')
            return None
        elapsed = now_ns - timestamp
        need(0 <= elapsed <= MAX_RECEIPT_AGE_NS, label + '_STALE_OR_FUTURE')
        return elapsed

    try:
        need(isinstance(row, dict), 'SAMPLE_NOT_OBJECT')
        if not isinstance(row, dict):
            return result
        result['sample_number'] = row.get('number')
        need(_integer(now_ns), 'INVALID_DISPATCH_TIMESTAMP')
        need(_integer(payload_bytes, 1), 'INVALID_B_PAYLOAD')
        need(isinstance(expected_monitor_session, str) and bool(expected_monitor_session), 'EXPECTED_MONITOR_SESSION_MISSING')
        need(isinstance(expected_gpu_uuid, str) and bool(expected_gpu_uuid), 'EXPECTED_GPU_UUID_MISSING')
        need(_integer(row['number'], 1), 'INVALID_SAMPLE_NUMBER')
        need(row['status'] == 'PASS' and not row.get('error'), 'SAMPLE_NOT_COMPLETE_PASS')
        chain([row['start_ns'], row['end_ns'], now_ns], 'SAMPLE_TIME_ORDER')
        windows, resources = row['windows'], row['resources']
        response, request = windows['response'], windows['request']
        monitor = resources['monitor']
        need(windows['status'] == 'PASS' and not windows.get('error'), 'WINDOWS_RECEIPT_NOT_PASS')
        nonce = request['nonce']
        need(isinstance(nonce, str) and len(nonce) == 32 and
             all(c in '0123456789abcdef' for c in nonce) and response['nonce'] == nonce,
             'WINDOWS_NONCE_MISMATCH')
        need(windows.get('mismatched_response_nonces') == [], 'WINDOWS_NONCE_HISTORY_NOT_CLEAN')
        need(windows.get('provider') == 'Windows_GlobalMemoryStatusEx_unique_nonce_guard_v3', 'WINDOWS_PROVIDER_MISMATCH')
        need(_integer(windows['minimum_bytes'], WINDOWS_RUNTIME_FLOOR), 'WINDOWS_REQUESTED_FLOOR_WEAKENED')
        available = response['available_bytes']
        need(_integer(available) and available == windows['available_bytes'], 'WINDOWS_AVAILABLE_RECEIPT_MISMATCH')
        if _integer(available) and _integer(windows['minimum_bytes']):
            need(available >= max(WINDOWS_RUNTIME_FLOOR, windows['minimum_bytes']), 'WINDOWS_FLOOR')
        chain([row['start_ns'], windows['start_monotonic_ns'],
               windows['request_published_monotonic_ns'], windows['response_received_monotonic_ns'],
               windows['finish_monotonic_ns'], row['end_ns']], 'WINDOWS_RECEIPT_TIME_ORDER')

        need(monitor['schema'] == 'persistent-nvml-memory-v2' and monitor['kind'] == 'memory', 'NVML_SCHEMA_OR_KIND')
        need(monitor['status'] == 'OK' and monitor['errors'] == [], 'NVML_RECEIPT_NOT_PASS')
        need(monitor['session'] == expected_monitor_session, 'NVML_SESSION_MISMATCH')
        need(monitor['gpu_uuid'] == expected_gpu_uuid and monitor['gpu_index'] == 0, 'NVML_GPU_IDENTITY_MISMATCH')
        need(_integer(monitor['seq'], 1), 'NVML_SEQUENCE_INVALID')
        nvml_nonce = monitor['nonce']
        need(isinstance(nvml_nonce, str) and len(nvml_nonce) == 32 and
             all(c in '0123456789abcdef' for c in nvml_nonce), 'NVML_NONCE_INVALID')
        need(monitor['calls'] == [{'stage': 'nvmlDeviceGetMemoryInfo', 'nvml_result': 0}], 'NVML_CALL_NOT_SUCCESSFUL_MEMORY_QUERY')
        chain([windows['finish_monotonic_ns'], monitor['parent_start_ns'],
               monitor['ram_query_start_ns'], monitor['ram_query_end_ns'],
               monitor['query_start_ns'], monitor['memory_query_start_ns'],
               monitor['memory_query_end_ns'], monitor['query_end_ns'],
               monitor['parent_end_ns'], row['end_ns']], 'RESOURCE_QUERY_TIME_ORDER')
        need(monitor['gpu_floor_bytes'] == GPU_RUNTIME_FLOOR and monitor['ram_floor_bytes'] == WSL_RUNTIME_FLOOR,
             'MONITOR_ORIGINAL_FLOORS_CHANGED')
        ram, gpu = resources['mem_available_bytes'], resources['gpu_free_bytes']
        need(_integer(ram) and ram >= WSL_RUNTIME_FLOOR, 'WSL_FLOOR')
        need(_integer(gpu) and gpu == monitor['free_bytes'], 'GPU_AVAILABLE_RECEIPT_MISMATCH')
        need(_integer(gpu) and gpu >= GPU_RUNTIME_FLOOR, 'GPU_FLOOR')
        if _integer(payload_bytes, 1) and _integer(gpu):
            need(gpu > payload_bytes + GPU_RUNTIME_FLOOR, 'RESTORE_STRICT_GPU_HEADROOM')
        ages = dict(sample_completed=age(row['end_ns'], 'SAMPLE_COMPLETION'),
                    windows_conservative=age(windows['request_published_monotonic_ns'], 'WINDOWS_OBSERVATION'),
                    wsl_conservative=age(monitor['ram_query_start_ns'], 'WSL_OBSERVATION'),
                    gpu_conservative=age(monitor['memory_query_start_ns'], 'GPU_OBSERVATION'))
        result.update(receipt_age_ns=ages,
                      available_bytes=dict(windows=available, wsl=ram, gpu=gpu),
                      minimum_bytes=dict(windows=WINDOWS_RUNTIME_FLOOR, wsl=WSL_RUNTIME_FLOOR,
                                         gpu=GPU_RUNTIME_FLOOR),
                      strict_gpu_free_greater_than_bytes=payload_bytes+GPU_RUNTIME_FLOOR if _integer(payload_bytes,1) else None,
                      windows_nonce=nonce, nvml_nonce=nvml_nonce, nvml_sequence=monitor['seq'],
                      monitor_session=monitor['session'], gpu_uuid=monitor['gpu_uuid'],
                      sample_completed_ns=row['end_ns'])
        anchors = [windows['request_published_monotonic_ns'],
                   monitor['ram_query_start_ns'], monitor['memory_query_start_ns']]
        if all(_integer(t) for t in anchors):
            result['valid_through_monotonic_ns'] = min(anchors) + MAX_RECEIPT_AGE_NS
            result['caller_launch_requirement'] = (
                'The actual CLI/RPC launch timestamp must not exceed this deadline. '
                'This validation does not certify an unobserved future launch.')
    except (KeyError, TypeError, ValueError, IndexError) as error:
        errors.append('MALFORMED_COMPLETE_SAMPLE:' + type(error).__name__ + ':' + str(error))
    result['status'] = 'PASS' if not errors else 'FAIL'
    return result


def validate_dispatch_snapshot(sample, dispatch_ns, B_payload_bytes,
                               expected_monitor_session, expected_gpu_uuid):
    """Naming-compatible wrapper; no weaker validation or alternative policy."""
    return validate_restore_dispatch_sample(sample, dispatch_ns, B_payload_bytes,
                                            expected_monitor_session, expected_gpu_uuid)
