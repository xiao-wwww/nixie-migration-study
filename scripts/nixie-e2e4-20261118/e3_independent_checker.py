"""Independent CPU-only E3 raw-evidence and batch checker.

audit_case validates the frozen bounded-command and worker schemas, whole-state
references, resource receipts and actual host copy-window progress.  audit_batch
preserves the 12 formal cases, 330 round trips and 660 direction observations.
The four-case smoke cohort is reported separately and never authorizes E4.
This module never launches processes, imports CUDA, or infers missing evidence.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re


MIB = 1024 ** 2
MASK64 = (1 << 64) - 1
PROGRESS_POLICY = "per_size_seed_pause_direction_at_least_one_v1"


def kind(event):
    return event.get("event_type", event.get("event"))


def timestamp(event):
    value = event.get("monotonic_ns")
    return value if type(value) is int and value >= 0 else None


def allocation_identity(event):
    value = event.get("allocation_id")
    if not isinstance(value, str) or re.fullmatch(r"\d+<\d+>", value) is None:
        return None
    if type(event.get("pid")) is not int or type(event.get("device")) is not int:
        return None
    return event["pid"], event["device"], value


def read_events(path):
    """Read instrumented JSON and NIXIE_EVENT lines, retaining exact provenance."""
    path = Path(path)
    raw = path.read_bytes()
    result, malformed = [], []
    for line_number, line in enumerate(raw.decode("utf-8", errors="strict").splitlines(), 1):
        if "NIXIE_EVENT " in line:
            line = line.split("NIXIE_EVENT ", 1)[1]
        elif not line.lstrip().startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            malformed.append(line_number)
            continue
        if not isinstance(event, dict):
            malformed.append(line_number)
            continue
        if "event_type" not in event and "event" not in event:
            continue
        result.append(dict(event, _file=str(path), _line=line_number))
    return result, malformed, hashlib.sha256(raw).hexdigest()


@dataclass
class Audit:
    errors: list = field(default_factory=list)
    missing: list = field(default_factory=list)

    def require(self, condition, code, detail=None):
        if not condition:
            self.errors.append({"code": code, "detail": detail})
        return bool(condition)

    def cover(self, condition, code, detail=None):
        if not condition:
            self.missing.append({"code": code, "detail": detail})
        return bool(condition)

    def unique(self, events, code):
        if not events:
            self.cover(False, code + "_MISSING")
            return None
        if len(events) != 1:
            self.require(False, code + "_AMBIGUOUS", len(events))
            return None
        return events[0]

    def merge(self, other, context=None):
        for name in ("errors", "missing"):
            for item in getattr(other, name):
                getattr(self, name).append(dict(item, context=context) if context is not None else item)

    @property
    def status(self):
        return "FAIL" if self.errors else "NOT_COVERED" if self.missing else "PASS"


def inside(event, start_ns, end_ns):
    value = timestamp(event)
    return value is not None and start_ns <= value <= end_ns


def advance_checksum(value, operations):
    """Independent affine exponentiation for the fixed uint64 MAD workload."""
    multiplier, increment = 2862933555777941757, 3037000493
    a, b = 1, 0
    while operations:
        if operations & 1:
            a, b = (multiplier * a) & MASK64, (multiplier * b + increment) & MASK64
        increment = ((multiplier + 1) * increment) & MASK64
        multiplier = (multiplier * multiplier) & MASK64
        operations >>= 1
    return (a * value + b) & MASK64


def verify_a_requests(records, pid, *, tag_base, iterations, operations_per_iteration=128):
    """Validate fixed-work arithmetic and host ordering, not worker PASS alone."""
    audit = Audit()
    validated = []
    seen = set()
    for record in records:
        request_id = record.get("request_id")
        if not audit.require(type(request_id) is int and request_id >= 0,
                             "A_INVALID_REQUEST_ID", request_id):
            continue
        audit.require(request_id not in seen, "A_DUPLICATE_REQUEST_ID", request_id)
        seen.add(request_id)
        audit.require(record.get("pid") == pid, "A_REQUEST_PID_MISMATCH", request_id)
        operations = iterations * operations_per_iteration
        valid = (
            record.get("iterations") == iterations
            and record.get("mad_operations") == operations
            and record.get("tag") == tag_base + request_id
            and record.get("checksum_validated") is True
            and record.get("final_checksum") == advance_checksum(tag_base + request_id + 1, operations)
        )
        audit.require(valid, "A_ARITHMETIC_MISMATCH", request_id)
        times = [record.get(name) for name in ("launch_start_ns", "launch_return_ns", "sync_end_ns")]
        ordered = all(type(value) is int for value in times) and times == sorted(times)
        audit.require(ordered, "A_HOST_TIME_ORDER_INVALID", request_id)
        if valid and ordered:
            validated.append(record)
    audit.cover(bool(records), "A_REQUESTS_MISSING")
    return audit, validated


def verify_quiescence(events, pid, start_ns, end_ns, *, expected_sequence=None,
                      planned_pause=None, query_event="bounded_stream_query"):
    """Check a real gate/lease/query/context-sync chain for one target process.

    planned_pause is 'idle' or 'inflight' for eviction.  For restore it is None:
    B was already held, so a second in-flight requirement would be meaningless.
    """
    audit = Audit()
    scoped = [e for e in events if e.get("pid") == pid and inside(e, start_ns, end_ns)]
    begin = audit.unique([e for e in scoped if kind(e) == "quiesce_begin"
                          and (expected_sequence is None or e.get("sequence") == expected_sequence)],
                         "B_QUIESCE_BEGIN")
    if begin is None:
        return audit, {}
    sequence = begin.get("sequence")
    scoped = [e for e in scoped if e.get("sequence") == sequence]
    drain = audit.unique([e for e in scoped if kind(e) == "quiesce_leases_drained"], "B_LEASE_DRAIN")
    query = audit.unique([e for e in scoped if kind(e) == query_event], "B_DEVICE_QUERY")
    sync = audit.unique([e for e in scoped if kind(e) == "quiesce_cuda_stage"
                         and e.get("stage") == "context_synchronize"], "B_CONTEXT_SYNC")
    finish = audit.unique([e for e in scoped if kind(e) == "quiesce_end"], "B_QUIESCE_END")
    receipt = dict(begin=begin, drain=drain, query=query, synchronize=sync, end=finish)
    if not all(e is not None for e in (drain, query, sync, finish)):
        return audit, receipt
    audit.require(drain.get("active_leases") == 0, "B_LEASES_NOT_DRAINED")
    audit.require(sync.get("cuda_result") == 0, "B_CONTEXT_SYNC_FAILED")
    audit.require(finish.get("sync_success") is True and finish.get("in_flight") == 0,
                  "B_QUIESCE_FAILED")
    times = [timestamp(e) for e in (begin, drain, query, sync, finish)]
    audit.require(all(t is not None for t in times) and times == sorted(times),
                  "B_QUIESCE_ORDER_VIOLATION")
    result = query.get("cuda_result")
    audit.require(result in (0, 600), "B_DEVICE_QUERY_ERROR", result)
    observed = "idle" if result == 0 else "inflight" if result == 600 else "unknown"
    if planned_pause is not None:
        audit.require(planned_pause in ("idle", "inflight"), "INVALID_FROZEN_PAUSE_INTENT")
        audit.cover(observed == planned_pause, "B_PAUSE_INTENT_NOT_COVERED",
                    {"planned": planned_pause, "observed": observed})
    receipt.update(sequence=sequence, planned_pause=planned_pause, observed_pause=observed)
    return audit, receipt


def verify_copy(events, *, victim_pid, device, allocation_id, expected_bytes,
                cycle_id, source, destination, start_ns, end_ns, a_requests):
    """Pair one positive RPC and its actual data/readiness evidence exactly."""
    audit = Audit()
    identity = victim_pid, device, allocation_id
    matching = [e for e in events if allocation_identity(e) == identity
                and e.get("migration_cycle_id") == cycle_id and inside(e, start_ns, end_ns)]
    directional = [e for e in matching if e.get("source") == source and e.get("destination") == destination]
    begin = audit.unique([e for e in directional if kind(e) == "migration_start"], "COPY_START")
    finish = audit.unique([e for e in directional if kind(e) == "migration_end"], "COPY_END")
    receipt = dict(identity=identity, cycle_id=cycle_id, source=source, destination=destination,
                   start=begin, end=finish, a_progress=[], device_overlap="UNKNOWN")
    audit.require(not any(kind(e) in ("migration_cancelled", "migration_response_failure",
                                      "migration_process_exit_cancelled") for e in matching),
                  "COPY_CANCELLED_OR_FAILED")
    if begin is None or finish is None:
        return audit, receipt
    valid = (finish.get("success") is True and not finish.get("error")
             and finish.get("bytes") == expected_bytes and expected_bytes > 0
             and finish.get("planned_bytes") == expected_bytes
             and begin.get("planned_bytes") == expected_bytes)
    audit.require(valid, "COPY_NOT_EXACT_SUCCESSFUL_BYTES")
    low, high = timestamp(begin), timestamp(finish)
    audit.require(low is not None and high is not None and low < high
                  and finish.get("duration_ns") == high - low,
                  "COPY_RPC_TIME_INVALID")
    if source == "gpu" and destination == "shm":
        reserve = audit.unique([e for e in matching if kind(e) == "shm_reserve"], "SHM_RESERVE")
        publish = audit.unique([e for e in matching if kind(e) == "shm_ready_publish"
                                and e.get("producer") == "gpu"], "SHM_PUBLISH")
        token = audit.unique([e for e in matching if kind(e) == "gpu_space_token"], "GPU_SPACE_TOKEN")
        receipt.update(reserve=reserve, publish=publish, space_token=token)
        if all(e is not None for e in (reserve, publish, token)):
            audit.require(reserve.get("reservation_id") == publish.get("reservation_id")
                          and type(reserve.get("reservation_id")) is int
                          and reserve["reservation_id"] > 0,
                          "SHM_RESERVATION_IDENTITY_MISMATCH")
            audit.require(reserve.get("planned_bytes") == publish.get("planned_bytes") == expected_bytes,
                          "SHM_RESERVATION_SIZE_MISMATCH")
            audit.require(token.get("reason") == "Copied" and token.get("copy_success") is True
                          and token.get("released_bytes") == expected_bytes,
                          "GPU_SPACE_NOT_PROVEN_COPIED")
            order = [timestamp(reserve), low, high, timestamp(publish), timestamp(token)]
            audit.require(all(t is not None for t in order) and order == sorted(order),
                          "COPY_PUBLICATION_ORDER_VIOLATION")
    elif source == "shm" and destination == "gpu":
        acquire = audit.unique([e for e in matching if kind(e) == "shm_ready_acquire"
                                and e.get("consumer") == "gpu"], "SHM_ACQUIRE")
        receipt["acquire"] = acquire
        if acquire is not None:
            prior = [e for e in events if allocation_identity(e) == identity
                     and kind(e) == "shm_ready_publish"
                     and e.get("reservation_id") == acquire.get("reservation_id")]
            publish = audit.unique(prior, "SHM_ACQUIRED_PUBLICATION")
            receipt["source_publication"] = publish
            audit.require(acquire.get("planned_bytes") == expected_bytes, "SHM_ACQUIRE_SIZE_MISMATCH")
            if publish is not None:
                audit.require(publish.get("planned_bytes") == expected_bytes,
                              "SHM_ACQUIRED_PUBLICATION_SIZE_MISMATCH")
                order = [timestamp(publish), timestamp(acquire), low, high]
                audit.require(all(t is not None for t in order) and order == sorted(order),
                              "SHM_ACQUIRE_ORDER_VIOLATION")
    else:
        audit.require(False, "UNSUPPORTED_E3_MIGRATION_PATH", [source, destination])
    if low is not None and high is not None and low < high and valid:
        receipt["a_progress"] = [r for r in a_requests
                                 if low <= r["launch_start_ns"] <= r["launch_return_ns"]
                                 <= r["sync_end_ns"] <= high]
    # The direction/round adapter requires at least one complete request inside
    # an individual positive RPC.  It must not manufacture one by spanning the
    # gaps between separate handles.  Per-handle absence stays visible here.
    return audit, receipt


def verify_local_observer(events, *, observer_pid, session_start_ns, session_end_ns):
    audit = Audit()
    window = [e for e in events if inside(e, session_start_ns, session_end_ns)]
    forbidden = [e for e in window if
                 (e.get("pid") == observer_pid and kind(e) in
                  ("quiesce_begin", "launch_block", "migration_start"))
                 or (kind(e) == "hybrid_stop_start"
                     and observer_pid in e.get("target_pids", []))]
    audit.require(not forbidden, "LOCAL_MODE_STOPPED_OR_MOVED_A", forbidden)
    return audit


def verify_bounded_operation(events, request, a_requests, *, planned_pause=None):
    """Bind new diagnostic commands to original, per-generation copy events.

    The caller must independently bind request identities to worker readiness
    and allocation maps.  This function is not a substitute for those checks.
    """
    audit = Audit()
    operation_id, session_id = request["operation_id"], request["session_id"]
    victim, observer = request["victim"]["pid"], request["observer"]["pid"]
    mode = request.get("pause_mode", request.get("mode"))
    action, device = request["action"], request["device"]
    audit.require(mode in ("global", "local", "control"), "UNKNOWN_BOUNDED_MODE", mode)
    audit.require(action in ("evict", "restore"), "UNKNOWN_BOUNDED_ACTION", action)
    audit.require(victim != observer and device == 0, "UNSUPPORTED_BOUNDED_IDENTITIES")
    commands = [e for e in events if kind(e) == "bounded_transfer"
                and e.get("operation_id") == operation_id]
    for event in commands:
        expected = {"session_id": session_id, "victim_pid": victim, "observer_pid": observer,
                    "pause_mode": mode, "action": action, "device": device,
                    "sequence": request["sequence"]}
        audit.require(all(event.get(key) == value for key, value in expected.items()),
                      "BOUNDED_COMMAND_IDENTITY_CHANGED", event)
    phases = lambda name: [e for e in commands if e.get("phase") == name]
    begin = audit.unique(phases("request"), "BOUNDED_REQUEST")
    complete = audit.unique(phases("held" if action == "evict" else "complete"), "BOUNDED_TERMINAL")
    audit.require(not phases("failure"), "BOUNDED_OPERATION_FAILED", phases("failure"))
    validated = audit.unique(phases("validated"), "BOUNDED_VALIDATION")
    receipt = {"operation_id": operation_id, "session_id": session_id, "mode": mode,
               "action": action, "request": begin, "complete": complete,
               "quiescence": {}, "copies": [], "device_overlap": "UNKNOWN"}
    if begin is None or complete is None:
        return audit, receipt
    if validated is not None:
        details = validated.get("extra", {})
        observer_probe, victim_probe = details.get("observer_probe", {}), details.get("victim_probe", {})
        audit.require(details.get("scope") == "independent-default-stream-single-submit-v1"
                      and observer_probe.get("pid") == observer and observer_probe.get("was_running") is True
                      and victim_probe.get("pid") == victim and victim_probe.get("was_running") is (action == "evict"),
                      "VALIDATED_PROBES_DO_NOT_PROVE_EXPECTED_PERMISSIONS")
    low, high = timestamp(begin), timestamp(complete)
    if not audit.require(low is not None and high is not None and low < high,
                         "BOUNDED_COMMAND_TIME_INVALID"):
        return audit, receipt
    audit.require(all(inside(e, low, high) for e in commands if e.get("phase") != "held_activity"),
                  "BOUNDED_PHASE_OUTSIDE_COMMAND")
    audit.require(not any(e.get("extra", {}).get("scope_violation") is True for e in phases("held_activity")),
                  "BOUNDED_HELD_SCOPE_VIOLATION")
    audit.require(begin.get("extra", {}).get("request") == request, "RAW_COMMAND_DIFFERS_FROM_SAVED_REQUEST")
    observed_inventories = phases("inventory")
    stages = ["before_stop", "after_stop", "after_copy_or_control"]
    if mode != "control":
        stages.insert(2, "immediately_before_copy")
    inventory_receipts = {}
    normal_handles = lambda handles: sorted((h.get("idx"), h.get("generation"), h.get("bytes")) for h in handles)
    for stage in stages:
        observed = audit.unique([e for e in observed_inventories if e.get("extra", {}).get("stage") == stage],
                                "INVENTORY_" + stage.upper())
        if observed is None:
            continue
        extra = observed["extra"]
        on_gpu = mode == "control" or ((action == "evict") != (stage == "after_copy_or_control"))
        victim_snapshot, observer_snapshot = extra.get("observed_victim", {}), extra.get("observed_observer", {})
        audit.require(extra.get("victim_expected_on_gpu") is on_gpu,
                      "INVENTORY_EXPECTED_RESIDENCY_CHANGED", stage)
        audit.require(victim_snapshot.get("identity") == request["victim"]
                      and observer_snapshot.get("identity") == request["observer"],
                      "INVENTORY_PROCESS_GENERATION_CHANGED", stage)
        audit.require(normal_handles(victim_snapshot.get("on_gpu" if on_gpu else "off_gpu", []))
                      == normal_handles(request["expected_handles"])
                      and victim_snapshot.get("off_gpu" if on_gpu else "on_gpu") == [],
                      "INVENTORY_WHOLE_B_HANDLES_CHANGED", stage)
        audit.require(normal_handles(observer_snapshot.get("on_gpu", []))
                      == normal_handles(request.get("observer_handles", []))
                      and observer_snapshot.get("off_gpu") == [],
                      "INVENTORY_RESIDENT_A_HANDLES_CHANGED", stage)
        inventory_receipts[stage] = observed
    audit.require(len(observed_inventories) == len(stages), "UNEXPECTED_INVENTORY_STAGE_COUNT")
    receipt["inventories"] = inventory_receipts
    stop_acks = phases("stop_ack")
    expected_stopped = {victim, observer} if mode == "global" else {victim}
    observed_stopped = []
    for event in stop_acks:
        ack = event.get("extra", {}).get("ack", {})
        pid = ack.get("pid")
        observed_stopped.append(pid)
        audit.require(ack.get("session_id") == session_id and ack.get("operation_id") == operation_id
                      and ack.get("device") == device and ack.get("action") == "Disable"
                      and ack.get("protocol_version") == 1,
                      "STOP_ACK_IDENTITY_MISMATCH", ack)
        audit.require(ack.get("active_leases") == 0 and ack.get("sync_success") is True
                      and ack.get("single_host_thread") is True
                      and ack.get("sealed_scope") == "independent-default-stream-single-submit-v1",
                      "STOP_ACK_UNSAFE_OR_UNSUPPORTED", ack)
        q_audit, q_receipt = verify_quiescence(
            events, pid, low, timestamp(event), expected_sequence=ack.get("sequence"),
            planned_pause=planned_pause if pid == victim and action == "evict" else None)
        audit.merge(q_audit, {"operation_id": operation_id, "pid": pid})
        query = q_receipt.get("query")
        if query is not None:
            audit.require(query.get("session_id") == session_id
                          and query.get("operation_id") == operation_id,
                          "DEVICE_QUERY_WRONG_COMMAND", query)
            audit.require(ack.get("default_stream_pending") == (query.get("cuda_result") == 600),
                          "STOP_ACK_DEVICE_QUERY_MISMATCH", ack)
        receipt["quiescence"][str(pid)] = q_receipt
    audit.cover(set(observed_stopped) == expected_stopped, "BOUNDED_STOP_TARGETS_MISSING",
                {"expected": sorted(expected_stopped), "observed": observed_stopped})
    audit.require(len(observed_stopped) == len(set(observed_stopped)), "DUPLICATE_STOP_ACK_PID")
    if "after_stop" in inventory_receipts:
        audit.require(all(timestamp(e) <= timestamp(inventory_receipts["after_stop"]) for e in stop_acks),
                      "AFTER_STOP_INVENTORY_PRECEDES_STOP_ACK")
    copy_begin = audit.unique(phases("copy_begin"), "BOUNDED_COPY_BEGIN") if mode != "control" else None
    copy_end = audit.unique(phases("copy_end"), "BOUNDED_COPY_END") if mode != "control" else None
    cycle_events = [e for e in events if kind(e) == "bounded_migration_cycle"
                    and e.get("operation_id") == operation_id]
    all_moves = [e for e in events if kind(e) == "migration_start" and inside(e, low, high)]
    if mode == "control":
        audit.require(not all_moves and not cycle_events and not phases("copy_begin") and not phases("copy_end"),
                      "CONTROL_PERFORMED_MIGRATION")
    else:
        cycle_begin = audit.unique([e for e in cycle_events if e.get("phase") == "begin"],
                                   "BOUNDED_CYCLE_BEGIN")
        cycle_end = audit.unique([e for e in cycle_events if e.get("phase") == "end"],
                                 "BOUNDED_CYCLE_END")
        if all(e is not None for e in (copy_begin, copy_end, cycle_begin, cycle_end)):
            cycle = cycle_begin.get("migration_cycle_id")
            audit.require(type(cycle) is int and cycle > 0 and cycle_end.get("migration_cycle_id") == cycle
                          and cycle_end.get("success") is True,
                          "BOUNDED_CYCLE_NOT_SUCCESSFUL", cycle_events)
            order = [timestamp(copy_begin), timestamp(cycle_begin), timestamp(cycle_end), timestamp(copy_end)]
            audit.require(all(t is not None for t in order) and order == sorted(order),
                          "BOUNDED_COPY_ORDER_VIOLATION")
            audit.require(all(timestamp(ack) <= timestamp(copy_begin) for ack in stop_acks),
                          "COPY_PRECEDED_STOP_ACK")
            before_copy, after_copy = inventory_receipts.get("immediately_before_copy"), inventory_receipts.get("after_copy_or_control")
            if before_copy is not None and after_copy is not None:
                audit.require(timestamp(before_copy) <= timestamp(copy_begin) <= timestamp(copy_end) <= timestamp(after_copy),
                              "INVENTORY_NOT_BRACKETING_COPY")
            source, destination = ("gpu", "shm") if action == "evict" else ("shm", "gpu")
            handles = request["expected_handles"]
            expected_ids = {f'{h["idx"]}<{h["generation"]}>': h["bytes"] for h in handles}
            audit.require(len(expected_ids) == len(handles) and sum(expected_ids.values()) == request["expected_bytes"],
                          "EXPECTED_HANDLE_INVENTORY_INVALID")
            audit.require(len(all_moves) == len(expected_ids)
                          and {e.get("allocation_id") for e in all_moves} == set(expected_ids)
                          and all(e.get("pid") == victim and e.get("device") == device
                                  and e.get("migration_cycle_id") == cycle and e.get("source") == source
                                  and e.get("destination") == destination for e in all_moves),
                          "COPY_SCOPE_OR_PATH_DIFFERS_FROM_COMPLETE_B_INVENTORY", all_moves)
            for allocation_id, size in expected_ids.items():
                c_audit, c_receipt = verify_copy(
                    events, victim_pid=victim, device=device, allocation_id=allocation_id,
                    expected_bytes=size, cycle_id=cycle, source=source, destination=destination,
                    start_ns=timestamp(copy_begin), end_ns=timestamp(copy_end), a_requests=a_requests)
                audit.merge(c_audit, {"operation_id": operation_id, "allocation_id": allocation_id})
                receipt["copies"].append(c_receipt)
            drained = audit.unique([e for e in events if kind(e) == "migration_workers_drained"
                                    and e.get("migration_cycle_id") == cycle
                                    and inside(e, timestamp(copy_begin), timestamp(copy_end))],
                                   "BOUNDED_WORKERS_DRAINED")
            if drained is not None:
                audit.require(drained.get("active_workers") == 0, "MIGRATION_WORKERS_STILL_ACTIVE")
                audit.require(all(c.get("end") is not None and timestamp(c["end"]) <= timestamp(drained)
                                  for c in receipt["copies"]), "WORKER_DRAIN_BEFORE_COPY_COMPLETION")
            if mode == "local":
                audit.cover(any(c["a_progress"] for c in receipt["copies"]),
                            "NO_A_COMPLETE_REQUEST_IN_POSITIVE_B_DIRECTION_RPC", action)
            receipt.update(cycle_id=cycle, copy_begin=copy_begin, copy_end=copy_end, workers_drained=drained)
    if action == "evict":
        audit.cover(len(phases("held")) == 1, "B_HELD_SESSION_MISSING")
        audit.require(not phases("victim_resume"), "B_RESUMED_AFTER_EVICTION_BEFORE_RESTORE")
    else:
        resumed = audit.unique(phases("victim_resume"), "B_RESTORE_RESUME")
        if resumed is not None and copy_end is not None:
            audit.require(timestamp(copy_end) <= timestamp(resumed), "B_RESUMED_BEFORE_RESTORE_FINISHED")
    if mode in ("local", "control"):
        audit.require(not phases("observer_resume"), "LOCAL_OR_CONTROL_ALTERED_A_PERMISSION")
        audit.merge(verify_local_observer(events, observer_pid=observer,
                                         session_start_ns=low, session_end_ns=high))
    return audit, receipt


def verify_state_against_reference(actual, reference, *, expected_rounds,
                                   expected_bytes=None, logical_buffers=2):
    """Complete per-round resumed-compute evidence, not final-only comparison."""
    audit = Audit()
    def index(records, label):
        indexed = {}
        for record in records:
            key = record.get("round_id"), record.get("phase")
            audit.require(key not in indexed, label + "_DUPLICATE_STATE_RECORD", key)
            indexed[key] = record
        return indexed
    left, right = index(actual, "B"), index(reference, "REFERENCE")
    wanted = {(i, phase) for i in range(expected_rounds)
              for phase in ("before_evict", "after_restore_compute")}
    audit.cover(set(left) == wanted, "B_STATE_RECORD_DENOMINATOR", {"expected": len(wanted), "observed": len(left)})
    audit.cover(set(right) == wanted, "REFERENCE_STATE_RECORD_DENOMINATOR", {"expected": len(wanted), "observed": len(right)})
    for key in wanted & left.keys() & right.keys():
        a, b = left[key], right[key]
        for row, label in ((a, "B"), (b, "REFERENCE")):
            audit.require(row.get("full_state_verified") is True and row.get("full_output_verified") is True,
                          label + "_INCOMPLETE_STATE_VALIDATION", key)
            audit.require(all(isinstance(row.get(name), list)
                              and len(row[name]) == logical_buffers
                              and all(isinstance(digest, str)
                                      and re.fullmatch(r"[0-9a-f]{64}", digest) is not None
                                      for digest in row[name])
                              for name in ("state_sha256", "output_sha256")),
                          label + "_INVALID_STATE_DIGEST", key)
            expected_index = key[0] + (key[1] == "after_restore_compute")
            audit.require(row.get("compute_index") == expected_index,
                          label + "_COMPUTE_INDEX_MISMATCH", key)
            if expected_bytes is not None:
                audit.require(row.get("verified_bytes") == expected_bytes,
                              label + "_VERIFIED_BYTE_COUNT_MISMATCH", key)
        audit.require(all(a.get(name) == b.get(name) for name in
                          ("state_sha256", "output_sha256", "compute_index", "verified_bytes")),
                      "B_REFERENCE_STATE_OR_WORK_MISMATCH", key)
    return audit


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def read_jsonl(path):
    rows = []
    for line_number, line in enumerate(Path(path).read_text(encoding="utf-8-sig").splitlines(), 1):
        if line.strip():
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError(f"{path}:{line_number}: expected an object")
            rows.append(dict(value, _file=str(path), _line=line_number))
    return rows


def verify_allocation_map(events, ready, payload_bytes):
    """Map two logical B buffers to any number of actual VMM generations."""
    audit, mapped = Audit(), {}
    allocations = ready.get("allocations", [])
    audit.require(len(allocations) == 2 and sum(x.get("bytes", 0) for x in allocations) == payload_bytes,
                  "B_LOGICAL_BUFFER_INVENTORY_INVALID")
    for allocation in allocations:
        left, length = allocation.get("pointer"), allocation.get("bytes")
        if not audit.require(type(left) is int and type(length) is int and left > 0 and length > 0,
                             "B_LOGICAL_BUFFER_RANGE_INVALID"):
            continue
        right = left + length
        # Frozen allocation_map does not emit a device field.  Only this range
        # mapping uses PID+pointer+generation; device 0 is independently required
        # by the sealed worker, bounded command/inventory and every copy event.
        rows = [e for e in events if kind(e) == "allocation_map" and e.get("pid") == ready["pid"]
                and type(e.get("base")) is int and type(e.get("bytes")) is int
                and left <= e["base"] and e["base"] + e["bytes"] <= right]
        cursor = left
        for event in sorted(rows, key=lambda e: e["base"]):
            identity = event.get("allocation_id")
            audit.require(isinstance(identity, str) and re.fullmatch(r"\d+<\d+>", identity) is not None,
                          "B_INTERNAL_GENERATION_IDENTITY_MISSING", event)
            audit.require(event["base"] == cursor and event["bytes"] > 0,
                          "B_INTERNAL_RANGE_GAP_OR_OVERLAP", event)
            cursor += event["bytes"]
            key = event.get("allocation_id")
            audit.require(key not in mapped, "B_DUPLICATE_ALLOCATION_GENERATION", key)
            mapped[key] = event["bytes"]
        audit.cover(cursor == right, "B_LOGICAL_BUFFER_NOT_FULLY_MAPPED", {"start": left, "end": right, "covered_end": cursor})
    return audit, mapped


def verify_resources(samples, host_checks, *, gpu_uuid, managed_bytes):
    audit, ledger, sequences, sessions = Audit(), {}, [], set()
    audit.cover(bool(samples) and bool(host_checks), "RAW_RESOURCE_OBSERVATIONS_MISSING")
    for row in host_checks:
        nonce = row.get("request", {}).get("nonce")
        response = row.get("response", {})
        audit.require(isinstance(nonce, str) and nonce not in ledger, "HOST_NONCE_MISSING_OR_REUSED")
        ledger[nonce] = {k: v for k, v in row.items() if not k.startswith("_")}
        audit.require(row.get("status") == "PASS" and response.get("nonce") == nonce,
                      "HOST_RESOURCE_OBSERVATION_FAILED")
        start, finish = row["start_monotonic_ns"], row["finish_monotonic_ns"]
        audit.require(0 <= finish - start <= 3_000_000_000
                      and row["deadline_monotonic_ns"] == start + 3_000_000_000
                      and start <= row["response_received_monotonic_ns"] <= finish,
                      "HOST_RESOURCE_OBSERVATION_STALE")
        audit.require(row["available_bytes"] == response.get("available_bytes")
                      and row["available_bytes"] >= row["minimum_bytes"] >= 1024 * MIB,
                      "HOST_RESOURCE_FLOOR_VIOLATED")
    if host_checks:
        audit.require(host_checks[0]["minimum_bytes"] >= 4096 * MIB,
                      "STARTING_HOST_FLOOR_TOO_LOW")
    minima = {"windows": [], "wsl": [], "gpu": []}
    for row in samples:
        host, resource = row["windows"], row["resources"]
        monitor = resource.get("monitor", {})
        audit.require(ledger.get(host.get("request", {}).get("nonce")) == host,
                      "RESOURCE_SAMPLE_DOES_NOT_MATCH_HOST_LEDGER")
        audit.require(resource["mem_available_bytes"] >= 1536 * MIB
                      and resource["gpu_free_bytes"] >= 1024 * MIB,
                      "WSL_OR_GPU_RESOURCE_FLOOR_VIOLATED")
        audit.require(monitor.get("status") == "OK" and monitor.get("errors") == []
                      and monitor.get("gpu_uuid") == gpu_uuid
                      and monitor.get("free_bytes") == resource["gpu_free_bytes"],
                      "NVML_IDENTITY_OR_RESULT_INVALID")
        audit.require(0 <= monitor["parent_end_ns"] - monitor["parent_start_ns"] <= 3_000_000_000,
                      "NVML_RESOURCE_OBSERVATION_STALE")
        sequences.append(monitor["seq"])
        sessions.add(monitor.get("session"))
        audit.require(not row.get("inventory_error") and row.get("resident_managed_bytes", 0) <= managed_bytes,
                      "MANAGED_RESOURCE_OR_OWNERSHIP_CHECK_FAILED")
        minima["windows"].append(host["available_bytes"])
        minima["wsl"].append(resource["mem_available_bytes"])
        minima["gpu"].append(resource["gpu_free_bytes"])
    audit.require(len(sessions) == 1 and sequences == sorted(set(sequences)),
                  "NVML_SESSION_OR_SEQUENCE_CHANGED")
    return audit, {key: min(values) if values else None for key, values in minima.items()}


def audit_case(root, reference_root=None, execution=None, case=None):
    """Read-only audit of one finalized e3-case-v1 directory.

    A batch adapter must still validate total denominators and reference pairing.
    Missing/ambiguous evidence never becomes a default successful condition.
    """
    root = Path(root)
    audit, inputs = Audit(), {}
    def js(relative):
        path = root / relative
        inputs[str(relative)] = hashlib.sha256(path.read_bytes()).hexdigest()
        return read_json(path)
    def jl(relative):
        path = root / relative
        inputs[str(relative)] = hashlib.sha256(path.read_bytes()).hexdigest()
        return read_jsonl(path)
    design, ready = js("design.json"), js("ready-identities.json")
    completion = execution if execution is not None else js("completion.json")
    case = case if case is not None else dict(design, case_id=design.get("case_id", root.name))
    audit.require(design.get("schema") == "e3-case-v1", "UNKNOWN_E3_CASE_SCHEMA")
    for field_name in ("mode", "seed", "size_mib", "roundtrips", "events", "progress_policy"):
        audit.require(design.get(field_name) == case.get(field_name), "DESIGN_DIFFERS_FROM_FROZEN_BATCH", field_name)
    rounds, size_mib, mode, seed = case["roundtrips"], case["size_mib"], case["mode"], case["seed"]
    payload_bytes = size_mib * MIB
    audit.require(mode in ("local", "control") and size_mib in (16, 256), "UNSUPPORTED_E3_CASE_SCOPE")
    phase = design.get("phase", "formal")
    audit.require(phase in ("pilot", "formal"), "UNKNOWN_E3_PHASE")
    audit.require(rounds == (2 if phase == "pilot" else {16: 100, 256: 10}.get(size_mib)),
                  "E3_ROUNDTRIP_COUNT_CHANGED")
    plans = case.get("events", [])
    audit.require([e.get("round_id") for e in plans] == list(range(rounds))
                  and all(e.get("planned_pause") in ("idle", "inflight") for e in plans),
                  "FROZEN_ROUND_EVENT_LIST_INVALID")
    audit.require(set(e.get("planned_pause") for e in plans) == {"idle", "inflight"},
                  "FROZEN_PLAN_OMITS_IDLE_OR_INFLIGHT")
    audit.require(design.get("progress_policy") == PROGRESS_POLICY,
                  "PROGRESS_POLICY_NOT_EXPLICITLY_FROZEN")
    audit.require(set(ready) == {"A", "B"} and ready["A"]["pid"] != ready["B"]["pid"],
                  "CASE_ROLE_IDENTITIES_INVALID")
    a_pid, b_pid = ready["A"]["pid"], ready["B"]["pid"]
    audit.require(all(type(ready[role].get("starttime_ticks")) is int and ready[role]["starttime_ticks"] > 0
                      for role in ready), "CASE_STARTTIME_IDENTITY_MISSING")
    audit.require(completion.get("workload_status") == "PASS", "CASE_WORKLOAD_FAILED")
    audit.require(completion.get("exit_codes") == {"A": 0, "B": 0}, "CASE_REAL_EXIT_CODES_NOT_ZERO")
    cleanup = completion.get("cleanup", {})
    audit.require(cleanup.get("status") == "PASS" and cleanup.get("remaining_daemons") == []
                  and cleanup.get("shm_name_exists") is False, "CASE_CLEANUP_NOT_PROVEN")
    audit.cover("resource_status" in completion, "CASE_RESOURCE_CHECK_MISSING")
    if "resource_status" in completion:
        audit.require(completion["resource_status"] == "PASS", "CASE_RESOURCE_CHECK_FAILED")
    resource_audit, resource_minima = verify_resources(
        jl("resource-samples.jsonl"), jl("host-memory-checks.jsonl"),
        gpu_uuid=design.get("gpu_uuid", "GPU-0f63e836-56e0-8291-5916-408b84e513b7"),
        managed_bytes=design["managed_mib"] * MIB)
    audit.merge(resource_audit)
    events = []
    for name in ("daemon.trace.log", "A.log", "B.log"):
        raw, malformed, digest = read_events(root / name)
        inputs[name] = digest
        audit.require(not malformed, "MALFORMED_RAW_EVENT_LOG", {"file": name, "lines": malformed})
        events.extend(raw)
    a_result, b_result = js("A/result.json"), js("B/result.json")
    audit.require(a_result.get("status") == b_result.get("status") == "PASS", "WORKER_RESULT_NOT_PASS")
    requests = jl("A.requests.jsonl")
    a_plan = design.get("A", {})
    audit.require(a_plan.get("iterations") == 128 and type(a_plan.get("tag_base")) is int,
                  "A_FIXED_E3_WORK_NOT_FROZEN")
    a_audit, valid_requests = verify_a_requests(requests, a_pid, tag_base=a_plan["tag_base"], iterations=128)
    audit.merge(a_audit)
    audit.require(a_result.get("completed") == len(requests)
                  and a_result.get("iterations") == 128 and a_result.get("tag_base") == a_plan["tag_base"],
                  "A_RESULT_AND_RAW_WORK_DIFFER")
    map_audit, mapping = verify_allocation_map(events, ready["B"], payload_bytes)
    audit.merge(map_audit)
    checkpoints = jl("B/checkpoints.jsonl")
    restored_states = jl("B/restored-state.jsonl")
    audit.cover([row.get("round_id") for row in restored_states] == list(range(rounds)),
                "RESTORED_STATE_EVENT_DENOMINATOR_INVALID")
    restored_index = {row.get("round_id"): row for row in restored_states}
    for row in restored_states:
        audit.require(row.get("pid") == b_pid and row.get("seed") == seed
                      and row.get("verified_bytes") == payload_bytes
                      and row.get("full_state_verified") is True and row.get("full_output_verified") is True,
                      "RESTORED_STATE_NOT_FULLY_VERIFIED", row.get("round_id"))
    for row in checkpoints:
        audit.require(row.get("pid") == b_pid and row.get("seed") == seed,
                      "B_CHECKPOINT_IDENTITY_CHANGED", row.get("round_id"))
        audit.require(row.get("state_bytes") == [payload_bytes // 2, payload_bytes // 2],
                      "B_CHECKPOINT_LOGICAL_BYTE_COUNT_CHANGED", row.get("round_id"))
    if reference_root is not None:
        ref_root = Path(reference_root)
        ref_design = read_json(ref_root / "design.json")
        audit.require(ref_design.get("mode") == "control" and all(ref_design.get(k) == design.get(k)
                      for k in ("seed", "size_mib", "roundtrips", "events", "A")),
                      "REFERENCE_NOT_MATCHED_TO_SAME_WORK")
        reference_records = read_jsonl(ref_root / "B/checkpoints.jsonl")
        inputs["reference/B/checkpoints.jsonl"] = hashlib.sha256((ref_root / "B/checkpoints.jsonl").read_bytes()).hexdigest()
        audit.merge(verify_state_against_reference(checkpoints, reference_records,
                                                   expected_rounds=rounds, expected_bytes=payload_bytes))
        reference_restored = read_jsonl(ref_root / "B/restored-state.jsonl")
        inputs["reference/B/restored-state.jsonl"] = hashlib.sha256((ref_root / "B/restored-state.jsonl").read_bytes()).hexdigest()
        reference_index = {r.get("round_id"): r for r in reference_restored}
        audit.cover(set(reference_index) == set(range(rounds)), "REFERENCE_RESTORED_STATE_DENOMINATOR_INVALID")
        for number in set(restored_index) & set(reference_index):
            audit.require(all(restored_index[number].get(key) == reference_index[number].get(key) for key in
                              ("state_sha256", "output_sha256", "verified_bytes", "compute_index", "state_bytes")),
                          "RESTORED_STATE_DIFFERS_FROM_REFERENCE_BEFORE_NEW_COMPUTE", number)
    elif mode == "local":
        audit.cover(False, "MATCHED_REFERENCE_MISSING")
    else:
        # Self-comparison only checks reference record structure/count, not
        # correctness against an independent migration run.
        audit.merge(verify_state_against_reference(checkpoints, checkpoints,
                                                   expected_rounds=rounds, expected_bytes=payload_bytes))
    round_receipts, coverage_observations = [], []
    used_operations, session_ids = set(), set()
    for plan in plans:
        number = plan["round_id"]
        prefix = Path("rounds") / f"{number:03d}"
        arm = js(prefix / "B.armed.json")
        audit.require(arm.get("round_id") == number and arm.get("planned_pause") == plan["planned_pause"]
                      and arm.get("pid") == b_pid, "B_ARM_DIFFERS_FROM_FROZEN_EVENT", number)
        operations = []
        for action, sequence in (("evict", 2 * number + 1), ("restore", 2 * number + 2)):
            request, response = js(prefix / f"{action}.request.json"), js(prefix / f"{action}.response.json")
            command = js(prefix / f"{action}.command.json")
            audit.require(command.get("exit_code") == 0, "BOUNDED_CLI_EXIT_NOT_ZERO", {"round_id": number, "action": action})
            audit.require(request.get("action") == action and request.get("sequence") == sequence
                          and request.get("pause_mode", request.get("mode")) == mode,
                          "ROUND_COMMAND_DIFFERS_FROM_PLAN", {"round_id": number, "action": action})
            audit.require(request.get("victim") == {"pid": b_pid, "starttime_ticks": ready["B"]["starttime_ticks"]}
                          and request.get("observer") == {"pid": a_pid, "starttime_ticks": ready["A"]["starttime_ticks"]},
                          "ROUND_COMMAND_PROCESS_IDENTITY_CHANGED", number)
            expected_map = {f'{h["idx"]}<{h["generation"]}>': h["bytes"] for h in request.get("expected_handles", [])}
            audit.require(expected_map == mapping and request.get("expected_bytes") == payload_bytes,
                          "ROUND_COMMAND_GENERATIONS_DIFFER_FROM_ACTUAL_MAP", number)
            operation_id = request.get("operation_id")
            audit.require(operation_id not in used_operations, "COMMAND_ID_REUSED", operation_id)
            used_operations.add(operation_id)
            session_ids.add(request.get("session_id"))
            audit.require(response.get("status") == "PASS" and response.get("operation_id") == operation_id
                        and response.get("session_id") == request.get("session_id")
                        and response.get("sequence") == sequence and response.get("action") == action
                        and response.get("pause_mode") == mode and response.get("victim_pid") == b_pid
                        and response.get("observer_pid") == a_pid
                        and response.get("expected_handles") == request.get("expected_handles")
                        and response.get("held") is (action == "evict"),
                        "BOUNDED_RESPONSE_IDENTITY_OR_HELD_STATE_INVALID", {"round_id": number, "action": action})
            op_audit, receipt = verify_bounded_operation(events, request, valid_requests,
                                                        planned_pause=plan["planned_pause"] if action == "evict" else None)
            # The original plan requires real progress evidence, not a new
            # blanket demand that all 660 short copy directions capture one A
            # request.  These two coverage codes remain per-event observations;
            # the explicitly frozen per-stratum rule is evaluated below.
            coverage_codes = {"NO_A_COMPLETE_REQUEST_IN_POSITIVE_B_DIRECTION_RPC", "B_PAUSE_INTENT_NOT_COVERED"}
            receipt["coverage_missing"] = [m for m in op_audit.missing if m["code"] in coverage_codes]
            op_audit.missing = [m for m in op_audit.missing if m["code"] not in coverage_codes]
            audit.merge(op_audit, {"round_id": number, "action": action})
            if receipt.get("complete") is not None:
                audit.require(receipt["complete"].get("extra", {}).get("response") == response,
                              "SAVED_RESPONSE_DIFFERS_FROM_RAW_TERMINAL", {"round_id": number, "action": action})
            operations.append(receipt)
        if len(operations) == 2 and all(o.get("request") is not None and o.get("complete") is not None for o in operations):
            evict, restore = operations
            audit.require(timestamp(evict["complete"]) < timestamp(restore["request"]),
                          "RESTORE_PRECEDED_COMPLETED_EVICTION", number)
            audit.merge(verify_local_observer(events, observer_pid=a_pid,
                                             session_start_ns=timestamp(evict["request"]),
                                             session_end_ns=timestamp(restore["complete"])),
                        {"round_id": number, "scope": "whole held session"})
            held_low, held_high = timestamp(evict["complete"]), timestamp(restore["request"])
            early_enable = [e for e in events if kind(e) == "hybrid_active_set" and e.get("reason") == "enable"
                            and e.get("enabled_pid") == b_pid and inside(e, held_low, held_high)]
            audit.require(not early_enable, "B_AUTOMATICALLY_ENABLED_WHILE_HELD", early_enable)
            after = [r for r in checkpoints if r.get("round_id") == number and r.get("phase") == "after_restore_compute"]
            checkpoint = audit.unique(after, "AFTER_RESTORE_COMPUTE_CHECKPOINT")
            if checkpoint is not None:
                launch = checkpoint.get("post_restore_launch_ns")
                sync = checkpoint.get("post_restore_sync_ns")
                complete_ns = timestamp(checkpoint)
                restored = restored_index.get(number)
                restored_ns = timestamp(restored) if restored is not None else None
                audit.require(all(type(t) is int for t in (launch, sync, complete_ns, restored_ns))
                              and timestamp(restore["complete"]) < restored_ns <= launch < sync <= complete_ns,
                              "B_DID_NOT_PROVE_NEW_COMPUTE_AFTER_RESTORE", number)
        round_receipts.append({"round_id": number, "planned_pause": plan["planned_pause"], "operations": operations})
        eviction = operations[0] if operations else {}
        observed_pause = eviction.get("quiescence", {}).get(str(b_pid), {}).get("observed_pause")
        for operation in operations:
            positive_progress = any(copy.get("a_progress") for copy in operation.get("copies", []))
            coverage_observations.append({"round_id": number, "planned_pause": plan["planned_pause"],
                "observed_pause": observed_pause, "pause_intent_covered": observed_pause == plan["planned_pause"],
                "direction": "D2H" if operation["action"] == "evict" else "H2D",
                "positive_copy_host_progress": positive_progress if mode == "local" else None,
                "qualified_progress": bool(positive_progress and observed_pause == plan["planned_pause"]) if mode == "local" else None,
                "coverage_missing": operation.get("coverage_missing", [])})
    audit.require(len(session_ids) == 1, "RUN_SESSION_ID_CHANGED", sorted(str(x) for x in session_ids))
    observed_commands = {e.get("operation_id") for e in events if kind(e) == "bounded_transfer" and e.get("phase") == "request"}
    audit.require(observed_commands == used_operations, "UNPLANNED_OR_MISSING_BOUNDED_COMMANDS")
    safety_status = audit.status
    strata = []
    for planned in ("idle", "inflight"):
        matched_rounds = {r["round_id"] for r in coverage_observations
                          if r["planned_pause"] == planned and r["pause_intent_covered"]}
        audit.cover(bool(matched_rounds), "NO_ACTUAL_PAUSE_TIMING_COVERAGE_IN_STRATUM", planned)
        for direction in ("D2H", "H2D"):
            rows = [r for r in coverage_observations if r["planned_pause"] == planned and r["direction"] == direction]
            qualified = sum(r["qualified_progress"] is True for r in rows)
            strata.append({"size_mib": size_mib, "seed": seed, "planned_pause": planned, "direction": direction,
                           "planned_events": len(rows), "actual_pause_matched_events": sum(r["pause_intent_covered"] for r in rows),
                           "qualified_A_progress_events": qualified if mode == "local" else None,
                           "A_progress_required": mode == "local"})
            if mode == "local":
                audit.cover(qualified >= 1, "NO_QUALIFIED_A_PROGRESS_IN_STRATUM", strata[-1])
    return {"schema": "nixie-e3-independent-case-v1", "status": audit.status,
            "safety_status": safety_status, "progress_policy": PROGRESS_POLICY,
            "progress_strata": strata, "per_direction_coverage": coverage_observations,
            "case_id": case["case_id"], "mode": mode, "size_mib": size_mib, "seed": seed,
            "planned_roundtrips": rounds, "observed_roundtrip_records": len(round_receipts),
            "errors": audit.errors, "missing_evidence": audit.missing, "rounds": round_receipts,
            "B_generation_map": mapping, "A_validated_requests": len(valid_requests),
            "allocation_map_device_scope": "allocation_map itself has no device; PID/range/generation are checked there. Device 0 is cross-checked by sealed worker configuration, bounded command/inventory and all migration events.",
            "resource_minima_bytes": resource_minima, "phase": phase,
            "device_DMA_overlap": "UNKNOWN", "input_sha256": inputs,
            "scope": "Independent sealed workers; host positive-copy RPC progress and protocol evidence only."}


def audit_batch(manifest_path):
    manifest_path = Path(manifest_path).resolve()
    manifest = read_json(manifest_path)
    cases = [dict(case, progress_policy=manifest.get("progress_policy")) for case in manifest.get("cases", [])]
    audit = Audit()
    phase = manifest.get("phase", "formal")
    audit.require(phase in ("pilot", "formal"), "UNKNOWN_BATCH_PHASE")
    expected_cases = 4 if phase == "pilot" else 12
    expected_seeds = 1 if phase == "pilot" else 3
    audit.require(manifest.get("progress_policy") == PROGRESS_POLICY, "BATCH_PROGRESS_POLICY_NOT_FROZEN")
    audit.require(len(cases) == expected_cases, "DECLARED_E3_CASE_DENOMINATOR_CHANGED", len(cases))
    audit.require(len({c.get("case_id") for c in cases}) == len(cases), "DUPLICATE_CASE_ID")
    indexed = {case["case_id"]: case for case in cases}
    for size, expected_rounds in ((16, 100), (256, 10)):
        if phase == "pilot":
            expected_rounds = 2
        for mode in ("local", "control"):
            rows = [c for c in cases if c.get("size_mib") == size and c.get("mode") == mode]
            audit.require(len(rows) == expected_seeds and len({c.get("seed") for c in rows}) == expected_seeds
                          and all(c.get("roundtrips") == expected_rounds for c in rows),
                          "E3_CELL_DENOMINATOR_INVALID", {"size_mib": size, "mode": mode})
    def location(case):
        path = Path(case["root"])
        return path if path.is_absolute() else manifest_path.parent / path
    outcomes = []
    for case in cases:
        root = location(case)
        if not root.exists():
            outcomes.append({"case_id": case["case_id"], "status": "UNEXECUTED", "mode": case.get("mode")})
            continue
        reference_root = None
        if case.get("mode") == "local":
            reference = indexed.get(case.get("reference_case_id"))
            if reference is None:
                audit.cover(False, "REFERENCE_CASE_NOT_PLANNED", case["case_id"])
            else:
                audit.require(reference.get("mode") == "control" and all(reference.get(k) == case.get(k)
                              for k in ("size_mib", "seed", "roundtrips", "events")),
                              "REFERENCE_CASE_NOT_PAIRED", case["case_id"])
                reference_root = location(reference)
        try:
            result = audit_case(root, reference_root=reference_root, case=case)
        except FileNotFoundError as error:
            result = {"case_id": case["case_id"], "mode": case.get("mode"), "status": "MISSING_EVIDENCE",
                      "error": str(error)}
        except (ValueError, TypeError, KeyError, OSError) as error:
            result = {"case_id": case["case_id"], "mode": case.get("mode"), "status": "FAIL",
                      "error": f"{type(error).__name__}: {error}"}
        outcomes.append(result)
    counts = Counter(c["status"] for c in outcomes)
    complete = len(outcomes) == expected_cases and counts.get("PASS", 0) == expected_cases and audit.status == "PASS"
    return {"schema": "nixie-e3-independent-batch-v1", "status": "PASS" if complete else "FAIL" if audit.errors or counts.get("FAIL") else "INCOMPLETE",
            "phase": phase, "declared_cases": expected_cases,
            "E4_eligible": complete and phase == "formal", "E3_complete": complete and phase == "formal",
            "original_planned_migration_runs": 6, "original_planned_references": 6,
            "original_planned_roundtrips": 330, "status_counts": dict(counts),
            "safety_verified_roundtrips": sum(c.get("planned_roundtrips", 0) for c in outcomes
                                               if c.get("mode") == "local" and c.get("safety_status") == "PASS"),
            "original_planned_migration_direction_events": 660,
            "observed_direction_coverage": sum(len(c.get("per_direction_coverage", [])) for c in outcomes if c.get("mode") == "local"),
            "progress_policy": PROGRESS_POLICY,
            "manifest_errors": audit.errors, "manifest_missing": audit.missing, "cases": outcomes,
            "manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
            "checker_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "device_DMA_overlap": "UNKNOWN", "conditional_subset_automatically_approved": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = audit_batch(args.manifest)
    encoded = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        if args.output.exists():
            raise SystemExit("Refusing to overwrite an existing audit.")
        args.output.write_text(encoded, encoding="utf-8")
    else:
        print(encoded)
