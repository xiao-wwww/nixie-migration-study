"""CPU-only E4 v2 audit with prospective bounded-request timing coverage.

This adapter preserves the frozen E3 protocol predicates, adds whole-workload
numeric checks and fixed-window accounting, and retains all 135 planned cells.
Copy RPC timings are host envelopes; device DMA overlap is always UNKNOWN.
Performance improvement and per-copy A progress are observations, not gates.
"""
from __future__ import annotations

import argparse
from collections import Counter
from functools import lru_cache
import hashlib
import importlib.util
import json
from pathlib import Path, PurePosixPath
import struct
import sys

HERE = Path(__file__).resolve().parent
E3_SHA = "9f3f740654cda29a5b125917574b5e8f8c6ccaf445805eee6662ff0fe4cc11a9"
E3_PATH = HERE / "e3_independent_checker.py"
if hashlib.sha256(E3_PATH.read_bytes()).hexdigest() != E3_SHA:
    raise RuntimeError("Frozen E3 protocol checker changed")
_spec = importlib.util.spec_from_file_location("e4_frozen_e3_protocol", E3_PATH)
e3 = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = e3
_spec.loader.exec_module(e3)
Audit, kind, timestamp = e3.Audit, e3.kind, e3.timestamp
MIB, MASK = 1024 ** 2, (1 << 64) - 1
MODES = ("control", "global", "local")
KINDS = ("compute", "memory", "intermittent")
SIZES = (16, 256, 1024)
POLICY = "fixed_arrivals_host_sync_completion_postwindow_verification_v1"
TIMING_POLICY = {"schema": "e4-trigger20ms-v2", "target_lateness_ns": 10_000_000,
                 "request_lateness_limit_ns": 20_000_000, "preflight_lead_ns": 350_000_000,
                 "fast_poll_guard_ns": 150_000_000,
                 "resource_max_age_ns": 3_000_000_000,
                 "intermittent_pair_policy": "same_arrival_emission_phase_in_both_actions",
                 "intermittent_pairing": "Per direction all three modes must occupy the same actual daemon request phase bin: [0,10ms) or [10,20ms]."}
CRITICAL_BINDINGS = ("cudaMalloc", "cudaFree", "cudaMemcpy", "cudaLaunchKernel", "cudaDeviceSynchronize")


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def clean(value):
    return {k: v for k, v in value.items() if not k.startswith("_")}


def workload_profile(design):
    """Bind executable work, not allowed per-repeat seed/session identifiers."""
    a = {k: v for k, v in design["A"].items() if k not in ("tag_base", "seed")}
    profile = {"A": a, "B": design["B"], "size_mib": design["size_mib"],
               "fixed_window": design["fixed_window"], "shmem_mib": design["shmem_mib"],
               "managed_mib": design["managed_mib"], "hostmem_mib": design["hostmem_mib"],
               "hostmem_burst_mib": design["hostmem_burst_mib"], "max_active": design["max_active"],
               "quantum_ms": design["quantum_ms"], "build_manifest_sha256": design["build_manifest_sha256"],
               "source_manifest_sha256": design["source_manifest_sha256"], "script_sha256": design["script_sha256"],
               "measurement_policy": design["measurement_policy"], "timing_policy": design["timing_policy"]}
    return profile, hashlib.sha256(json.dumps(profile, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def quantile(values, fraction):
    """Linear sample quantile; descriptive only for five repeated cases."""
    values = sorted(values)
    if not values:
        return None
    x = (len(values) - 1) * fraction
    lo, hi = int(x), min(int(x) + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (x - lo)


def distribution_ns(values):
    return {"n": len(values), "p50_ms": None if not values else quantile(values, .5) / 1e6,
            "p95_ms": None if not values else quantile(values, .95) / 1e6,
            "max_ms": None if not values else max(values) / 1e6}


def emission_phase(lateness_ns):
    """Relative to a frozen burst start; this never classifies GPU activity."""
    if type(lateness_ns) is not int or lateness_ns < 0:
        return "INVALID"
    if lateness_ns < 10_000_000:
        return "burst_arrival_emission"
    if lateness_ns <= 20_000_000:
        return "post_burst_arrival_emission"
    return "OUTSIDE_TIMING_COVERAGE"


def verify_trigger_timing(timing, trigger, command, operation, preflight):
    """Predeclared timing coverage is separate from numeric/protocol failures."""
    audit = Audit()
    action = operation["action"]
    target = trigger["scheduled_ns"]
    required = ("preflight_start_ns", "preflight_end_ns", "fast_poll_begin_ns", "trigger_observed_ns")
    audit.require(timing.get("action") == action and timing.get("scheduled_ns") == target,
                  "V2_TIMING_IDENTITY_MISMATCH", action)
    valid_times = all(type(timing.get(k)) is int for k in required)
    if not audit.require(valid_times, "V2_TIMING_RAW_TIMESTAMP_MISSING", action):
        return audit, {"action": action, "status": audit.status}
    start, end, fast, observed = [timing[k] for k in required]
    audit.require(start <= preflight.get("monotonic_ns", -1) <= end <= command["start_ns"]
                  and fast <= observed <= command["start_ns"],
                  "V2_PREFLIGHT_AND_COMMAND_ORDER_INVALID", action)
    audit.require(trigger["emitted_ns"] <= observed, "V2_TRIGGER_OBSERVED_BEFORE_PUBLICATION", action)
    audit.cover(end <= target - TIMING_POLICY["fast_poll_guard_ns"]
                and fast <= target - TIMING_POLICY["fast_poll_guard_ns"],
                "V2_SLOW_PREFLIGHT_ENTERED_FINAL_FAST_POLL_WINDOW", action)
    audit.cover(start >= target - TIMING_POLICY["preflight_lead_ns"],
                "V2_PREFLIGHT_STARTED_BEFORE_DECLARED_LEAD", action)
    resource_times = {"windows_start_ns": preflight["windows"]["start_monotonic_ns"],
                      "windows_response_ns": preflight["windows"]["response_received_monotonic_ns"],
                      "wsl_query_start_ns": preflight["resources"]["monitor"]["ram_query_start_ns"],
                      "gpu_query_start_ns": preflight["resources"]["monitor"]["memory_query_start_ns"]}
    ages = {name: command["start_ns"] - value for name, value in resource_times.items()}
    audit.require(command.get("scheduled_ns") == target and command.get("resource_timestamps") == resource_times
                  and command.get("resource_age_ns_at_command") == ages
                  and command.get("preflight_end_to_command_ns") == command["start_ns"] - end,
                  "V2_DISPATCH_RESOURCE_RECEIPT_MISMATCH", action)
    audit.require(all(0 <= age <= TIMING_POLICY["resource_max_age_ns"] for age in ages.values()),
                  "V2_DISPATCH_RESOURCE_SAMPLE_STALE_OR_FROM_FUTURE", action)
    # The raw daemon request event includes process launch and IPC delay. A
    # parent-thread or publisher timestamp cannot substitute for this event.
    requested = timestamp(operation.get("request") or {})
    if not audit.cover(requested is not None, "V2_ACTUAL_BOUNDED_REQUEST_TIMESTAMP_MISSING", action):
        return audit, {"action": action, "status": audit.status}
    lateness = requested - target
    audit.require(lateness >= 0, "V2_BOUNDED_REQUEST_PRECEDES_FIXED_TRIGGER", action)
    audit.cover(0 <= lateness <= TIMING_POLICY["request_lateness_limit_ns"],
                "V2_BOUNDED_REQUEST_OUTSIDE_20MS_COVERAGE", {"action": action, "lateness_ns": lateness})
    return audit, {"action": action, "status": audit.status, "scheduled_ns": target,
        "daemon_request_ns": requested, "actual_request_lateness_ns": lateness,
        "target_10ms_met": 0 <= lateness <= TIMING_POLICY["target_lateness_ns"],
        "coverage_20ms_met": 0 <= lateness <= TIMING_POLICY["request_lateness_limit_ns"],
        "arrival_emission_phase": emission_phase(lateness),
        "preflight_start_ns": start, "preflight_end_ns": end, "fast_poll_begin_ns": fast,
        "trigger_observed_ns": observed, "preflight_to_command_ns": command["start_ns"] - end,
        "phase_interpretation": "External arrival emission phase only; GPU work may continue across phase boundaries."}


def paired_timing(triplet, workload):
    """A prospectively fixed scene rule; never select by measured performance."""
    observations = {}
    all_present = set(triplet) == set(MODES)
    matched = all_present
    for action in ("evict", "restore"):
        rows = {mode: case.get("timing_coverage", {}).get(action, {}) for mode, case in triplet.items()}
        lateness = {mode: row.get("actual_request_lateness_ns") for mode, row in rows.items()}
        valid = all_present and all(type(v) is int and 0 <= v <= 20_000_000 for v in lateness.values())
        phases = {mode: emission_phase(value) for mode, value in lateness.items()}
        same_phase = valid and len(set(phases.values())) == 1
        required = workload == "intermittent"
        matched = matched and valid and (same_phase or not required)
        observations[action] = {"actual_request_lateness_ns": lateness, "arrival_emission_phases": phases,
            "max_triplet_difference_ns": max(lateness.values()) - min(lateness.values()) if all_present and all(type(v) is int for v in lateness.values()) else None,
            "same_arrival_emission_phase": same_phase, "same_phase_required": required}
    return {"strict_timing_pair_eligible": matched, "actions": observations,
            "scope": "Burst arrival emission phase, not GPU busy/idle state; paired performance magnitude or sign is never a gate."}


@lru_cache(maxsize=2048)
def expected_a_digest(workload, seed, tag, total, iterations, passes, memory_payload_bytes):
    """Independently reconstruct every little-endian uint64 result element."""
    digest = hashlib.sha256()
    beta = e3.advance_checksum(0, iterations * 128)
    alpha = (e3.advance_checksum(1, iterations * 128) - beta) & MASK
    for gid in range(total):
        if workload == "memory":
            visits = max(0, (memory_payload_bytes - 1 - gid) // total + 1)
            value = ((gid + seed) & 255) * visits * passes
        else:
            value = (alpha * (tag + gid + 1) + beta) & MASK
        digest.update(struct.pack("<Q", value))
    return digest.hexdigest()


@lru_cache(maxsize=256)
def expected_b_digests(size_mib, seed, index, marker, pre_iterations, post_iterations):
    """Stream full expected B payload through SHA; never allocate a GiB on CPU."""
    size = size_mib * MIB // 2
    states, outputs = [], []
    for buffer_index in range(2):
        shift = 37 * buffer_index + seed + index * (index + 1) // 2
        pattern = bytes((i + shift) & 255 for i in range(256)) * (MIB // 256)
        tag = seed * 100000 + index * 10 + buffer_index
        delay = pre_iterations if marker else post_iterations
        header = struct.pack("<QQQQ", index, e3.advance_checksum(tag + 1, delay * 128), delay, tag) if index or marker else bytes(32)
        first = header + pattern[32:]
        digest = hashlib.sha256(first)
        for _ in range(1, size // MIB):
            digest.update(pattern)
        states.append(digest.hexdigest())
        outputs.append(hashlib.sha256(header).hexdigest())
    return states, outputs


def verify_provenance(design, ready, build, source, build_sha, source_sha):
    audit = Audit()
    audit.require(build.get("status") == "PASS" and build.get("source_root") == source.get("source_root"),
                  "BUILD_SOURCE_IDENTITY_INVALID")
    audit.require(design.get("build_manifest_sha256") == build_sha
                  and design.get("source_manifest_sha256") == source_sha
                  and build.get("source_manifest_sha256") == source_sha,
                  "BUILD_SOURCE_MANIFEST_HASH_MISMATCH")
    source_root = source.get("source_root", "")
    audit.require(source_root == "/home/biubiu/nixie-experiments/e2e4-isolated-source-20261118-01",
                  "UNREVIEWED_CORE_SOURCE_ROOT", source_root)
    expected = str(PurePosixPath(source_root) / "target/release/libnixiesidecar.so")
    audit.require(build.get("binary_sha256") == {
        "nixie": "736079ee018a6e8a92d3f9939f66e0fa709e3293cb9eb60fbc724e2363fb8b1d",
        "libnixiesidecar.so": "f95c17f10c894b5fd51ae9fc87110bbb3d9e2753e85bbad7d954499bc30d64f1"},
        "CORE_BUILD_DIFFERS_FROM_VALIDATED_E3_BUILD")
    for role in ("A", "B"):
        worker = ready.get(role, {})
        audit.require(worker.get("session_id") == design.get("session_id")
                      and worker.get("sealed_scope") == "independent-default-stream-single-submit-v1"
                      and worker.get("default_stream") is True and worker.get("submitting_threads") == 1,
                      "WORKER_NOT_IN_SEALED_SINGLE_SUBMIT_SCOPE", role)
        for name in CRITICAL_BINDINGS:
            observed = worker.get("bindings", {}).get(name, {}).get("path")
            audit.require(observed == expected, "CRITICAL_BINDING_NOT_EXACT_ISOLATED_LIBRARY",
                          {"role": role, "function": name, "expected": expected, "observed": observed})
    return audit


def verify_a_requests(records, arrivals, plan, pid, seed, epoch_ns, observation_end_ns):
    audit, valid = Audit(), []
    total = plan["grid"] * plan["threads"]
    count, offsets = plan["requests"], plan["arrival_offsets_ns"]
    audit.require(count == 200 and len(offsets) == count and offsets == sorted(offsets), "A_FIXED_ARRIVAL_PLAN_INVALID")
    audit.require(plan["kind"] in KINDS and plan["managed_bytes"] <= 64 * MIB
                  and total <= 65536 and plan["grid"] > 1 and plan["threads"] > 1,
                  "A_WIDE_GRID_OR_FOOTPRINT_INVALID")
    audit.cover([r.get("request_id") for r in records] == list(range(count)), "A_REQUEST_DENOMINATOR_INVALID")
    audit.cover([r.get("request_id") for r in arrivals] == list(range(count)), "EXTERNAL_ARRIVAL_DENOMINATOR_INVALID")
    arrivals_by_id = {r.get("request_id"): r for r in arrivals}
    previous_sync = None
    all_sync = [r.get("sync_end_ns") for r in records if type(r.get("sync_end_ns")) is int]
    last_sync = max(all_sync, default=0)
    for row in records:
        request_id = row.get("request_id")
        if not audit.require(type(request_id) is int and 0 <= request_id < count, "A_REQUEST_ID_INVALID", request_id):
            continue
        arrival = arrivals_by_id.get(request_id, {})
        tag = plan["tag_base"] + request_id * total
        fields = ("scheduled_ns", "emitted_ns", "visible_ns", "launch_start_ns", "launch_return_ns", "sync_end_ns")
        times = [row.get(k) for k in fields]
        okay = all(type(t) is int for t in times) and times == sorted(times)
        audit.require(okay, "A_REQUEST_TIME_ORDER_INVALID", request_id)
        audit.require(row.get("pid") == pid and row.get("seed") == seed
                      and row.get("workload") == plan["kind"] and row.get("grid") == plan["grid"]
                      and row.get("threads") == plan["threads"] and row.get("tag") == tag
                      and row.get("iterations") == plan["iterations"] and row.get("memory_passes") == plan["memory_passes"],
                      "A_REQUEST_WORKLOAD_CHANGED", request_id)
        audit.require(arrival.get("scheduled_ns") == epoch_ns + offsets[request_id]
                      and row.get("scheduled_ns") == arrival.get("scheduled_ns")
                      and row.get("emitted_ns") == arrival.get("emitted_ns")
                      and arrival.get("epoch_ns") == epoch_ns,
                      "A_EXTERNAL_ARRIVAL_MISMATCH", request_id)
        expected = expected_a_digest(plan["kind"], seed, tag, total, plan["iterations"], plan["memory_passes"], plan["memory_payload_bytes"])
        numeric = (row.get("output_sha256") == row.get("expected_output_sha256") == expected
                   and row.get("full_output_verified") is True and row.get("checksum_validated") is True
                   and row.get("output_elements") == total)
        audit.require(numeric, "A_FULL_OUTPUT_ARITHMETIC_MISMATCH", request_id)
        verification_start, verification_end = row.get("verification_start_ns"), row.get("verification_end_ns")
        audit.require(type(verification_start) is int and type(verification_end) is int
                      and max(observation_end_ns, last_sync) <= verification_start <= verification_end,
                      "A_VERIFICATION_NOT_AFTER_FIXED_WINDOW_AND_ALL_REQUESTS", request_id)
        audit.require(row.get("mad_operations") == (0 if plan["kind"] == "memory" else plan["iterations"] * 128 * total)
                      and row.get("memory_read_bytes") == (plan["memory_payload_bytes"] * plan["memory_passes"] if plan["kind"] == "memory" else 0),
                      "A_COMPLETED_WORK_ACCOUNTING_MISMATCH", request_id)
        if okay:
            if previous_sync is not None:
                audit.require(previous_sync <= row["launch_start_ns"], "A_SINGLE_SUBMIT_ORDER_CHANGED", request_id)
            previous_sync = row["sync_end_ns"]
            if numeric:
                valid.append(row)
    return audit, valid


def verify_b_numeric(records, restored, design, pid):
    audit = Audit()
    payload, seed = design["size_mib"] * MIB, design["seed"]
    audit.cover([(r.get("round_id"), r.get("phase")) for r in records]
                == [(0, "before_evict"), (0, "after_restore_compute")], "B_CHECKPOINT_DENOMINATOR_INVALID")
    audit.cover(len(restored) == 1 and restored[0].get("phase") == "after_restore_before_compute", "B_RESTORED_CHECKPOINT_MISSING")
    for row in records + restored:
        phase = row.get("phase")
        index, marker = int(phase == "after_restore_compute"), phase == "after_restore_before_compute"
        states, outputs = expected_b_digests(design["size_mib"], seed, index, marker,
                                           design["B"]["pre_pause_iterations"], design["B"]["post_compute_iterations"])
        audit.require(row.get("pid") == pid and row.get("seed") == seed and row.get("round_id") == 0
                      and row.get("compute_index") == index and row.get("state_bytes") == [payload // 2] * 2
                      and row.get("verified_bytes") == payload and row.get("full_state_verified") is True
                      and row.get("full_output_verified") is True,
                      "B_STATE_IDENTITY_OR_BYTE_COVERAGE_INVALID", phase)
        audit.require(row.get("state_sha256") == states and row.get("output_sha256") == outputs,
                      "B_INDEPENDENT_FULL_STATE_ARITHMETIC_MISMATCH", phase)
    return audit


def verify_output_slots(blob, verification, records, plan):
    """Bind every per-thread output digest to the saved raw device readback."""
    audit = Audit()
    total, grid = plan["grid"] * plan["threads"], plan["grid"]
    slot = (total + 3 * grid) * 8
    audit.require(verification.get("status") == "PASS" and verification.get("verified_requests") == plan["requests"]
                  and verification.get("slot_bytes") == plan.get("output_slot_bytes") == slot
                  and verification.get("output_elements") == total
                  and verification.get("grid") == grid and verification.get("threads") == plan["threads"]
                  and verification.get("verified_bytes") == len(blob) == slot * plan["requests"]
                  and verification.get("raw_output_sha256") == hashlib.sha256(blob).hexdigest(),
                  "RAW_A_OUTPUT_SLOT_RECEIPT_INVALID")
    audit.require(plan.get("state_bytes") == plan.get("result_buffer_bytes") == plan.get("memory_payload_bytes") == 32 * MIB
                  and plan.get("managed_bytes") == 64 * MIB and len(blob) <= plan["result_buffer_bytes"],
                  "A_STATE_OR_RESULT_SLOT_FOOTPRINT_CHANGED")
    for row in records:
        number = row.get("request_id")
        if type(number) is not int or not 0 <= number < plan["requests"]:
            continue
        offset = number * slot
        audit.require(row.get("output_slot_offset") == offset, "A_OUTPUT_SLOT_INDEX_CHANGED", number)
        raw = blob[offset:offset + total * 8]
        audit.require(len(raw) == total * 8 and hashlib.sha256(raw).hexdigest() == row.get("output_sha256"),
                      "A_OUTPUT_DIGEST_DIFFERS_FROM_RAW_READBACK", number)
        diagnostics = blob[offset + total * 8:offset + slot]
        audit.require(len(diagnostics) == grid * 24, "A_DIAGNOSTIC_LENGTH_INVALID", number)
        if len(diagnostics) == grid * 24:
            triples = list(struct.iter_unpack("<QQQ", diagnostics))
            audit.require(all(begin < end for begin, end, _ in triples), "A_DIAGNOSTIC_BLOCK_ENVELOPE_INVALID", number)
        audit.require(row.get("verification_start_ns") == verification.get("verification_start_ns")
                      and row.get("readback_end_ns") == verification.get("readback_end_ns")
                      and type(row.get("verification_end_ns")) is int
                      and row["readback_end_ns"] <= row["verification_end_ns"] <= verification.get("verification_end_ns", -1),
                      "A_OUTPUT_VERIFICATION_TIME_RECEIPTS_DIFFER", number)
    return audit


def verify_resume(events, request, receipt):
    """Additional E4 checks: global restores A after each stop/copy operation."""
    audit = Audit()
    bound = [e for e in events if kind(e) == "bounded_transfer"
             and e.get("operation_id") == request["operation_id"]]
    wanted = ["observer_resume"] if request["pause_mode"] == "global" else []
    if request["action"] == "restore":
        wanted.append("victim_resume")
    for phase in wanted:
        event = audit.unique([e for e in bound if e.get("phase") == phase], "E4_" + phase.upper())
        if event is None:
            continue
        pid = request["observer" if phase == "observer_resume" else "victim"]["pid"]
        extra, terminal = event.get("extra", {}), receipt.get("complete")
        ack = extra.get("ack", {})
        audit.require(extra.get("pid") == pid and ack.get("pid") == pid and ack.get("action") == "Enable"
                      and ack.get("session_id") == request["session_id"] and ack.get("operation_id") == request["operation_id"]
                      and ack.get("device") == 0 and ack.get("protocol_version") == 1
                      and ack.get("was_running") is False and ack.get("sequence") is None
                      and ack.get("sync_success") is False and ack.get("default_stream_pending") is None
                      and ack.get("single_host_thread") is True
                      and ack.get("sealed_scope") == "independent-default-stream-single-submit-v1",
                      "E4_RESUME_ACK_IDENTITY_INVALID", phase)
        expected_active = {request["observer"]["pid"]}
        if phase == "victim_resume":
            expected_active.add(request["victim"]["pid"])
        audit.require(set(extra.get("active_pids", [])) == expected_active, "E4_RESUMED_ACTIVE_SET_DIFFERS", phase)
        begin = receipt.get("copy_end") or receipt.get("request")
        audit.require(begin is not None and terminal is not None
                      and timestamp(begin) <= timestamp(event) <= timestamp(terminal), "E4_RESUME_ORDER_INVALID", phase)
    return audit


def audit_case(root, reference_root=None, execution=None, case=None):
    """Audit finalized E4 evidence. Calibration PASS does not authorize formal E4."""
    root = Path(root)
    audit, inputs = Audit(), {}
    def js(name):
        inputs[str(name).replace("\\", "/")] = sha(root / name)
        return e3.read_json(root / name)
    def jl(name):
        inputs[str(name).replace("\\", "/")] = sha(root / name)
        return e3.read_jsonl(root / name)
    design, ready = js("design.json"), js("ready-identities.json")
    execution = execution if execution is not None else js("completion.json")
    case = case if case is not None else dict(design, case_id=root.name)
    size, seed, mode = design["size_mib"], design["seed"], design["mode"]
    payload = size * MIB
    audit.require(design.get("schema") == "e4-case-v1" and design.get("phase") in ("calibration", "formal"), "UNKNOWN_E4_CASE_SCHEMA")
    audit.require(size in SIZES and mode in MODES and design.get("roundtrips") == 1
                  and design.get("events") == [{"round_id": 0, "planned_pause": "idle"}], "UNSUPPORTED_E4_SCOPE")
    audit.require(design.get("gpu_uuid") == "GPU-0f63e836-56e0-8291-5916-408b84e513b7"
                  and design.get("driver") == "621.14", "E4_GPU_DRIVER_IDENTITY_CHANGED")
    audit.require(design.get("repeat") in range(1, 6) and seed == 19 + design["repeat"], "E4_SEED_REPEAT_PAIRING_CHANGED")
    audit.require(design["phase"] != "calibration" or design["repeat"] == 1, "CALIBRATION_REPEAT_CHANGED")
    for key in ("size_mib", "seed", "mode", "repeat", "phase"):
        audit.require(case.get(key) == design.get(key), "CASE_DIFFERS_FROM_FROZEN_BATCH", key)
    audit.require(case.get("a_kind", design["A"]["kind"]) == design["A"]["kind"], "CASE_A_KIND_DIFFERS_FROM_FROZEN_BATCH")
    audit.require(design.get("measurement_policy") == POLICY, "E4_MEASUREMENT_POLICY_NOT_EXPLICIT")
    audit.require(design.get("timing_policy") == TIMING_POLICY, "V2_TIMING_POLICY_NOT_EXPLICITLY_FROZEN")
    audit.require(design["A"].get("tag_base") == 100000 + seed * 10000, "A_SEED_TAG_DERIVATION_CHANGED")
    audit.require(design.get("shmem_mib") == 1536 and design.get("hostmem_burst_mib") == 0
                  and design.get("max_active") == 2 and design.get("managed_mib") == 4096,
                  "E4_SHARED_RESOURCE_CONFIGURATION_CHANGED")
    audit.require(set(ready) == {"A", "B"} and ready["A"].get("pid") != ready["B"].get("pid"), "WORKER_IDENTITIES_INVALID")
    audit.require(execution.get("workload_status") == execution.get("resource_status") == "PASS"
                  and execution.get("exit_codes") == {"A": 0, "B": 0}, "WORKLOAD_RESOURCE_OR_EXIT_FAILURE")
    cleanup = execution.get("cleanup", {})
    audit.require(cleanup.get("status") == "PASS" and cleanup.get("remaining_daemons") == []
                  and cleanup.get("shm_name_exists") is False, "CLEANUP_NOT_PROVEN")
    build, source = js("build-manifest.json"), js("source-manifest.json")
    audit.merge(verify_provenance(design, ready, build, source,
                                 inputs["build-manifest.json"], inputs["source-manifest.json"]))
    e3_gate, e3_manifest = js("e3-prerequisite-gate.json"), js("e3-prerequisite-manifest.json")
    declaration = design.get("e3_prerequisite", {})
    audit.require(declaration.get("gate_sha256") == inputs["e3-prerequisite-gate.json"]
                  and declaration.get("manifest_sha256") == inputs["e3-prerequisite-manifest.json"]
                  and e3_gate.get("manifest_sha256") == inputs["e3-prerequisite-manifest.json"]
                  and e3_gate.get("status") == "PASS" and e3_gate.get("E4_eligible") is True
                  and e3_gate.get("E3_complete") is True and e3_gate.get("safety_verified_roundtrips") == 330
                  and e3_gate.get("checker_sha256") == E3_SHA and e3_manifest.get("phase") == "formal",
                  "CASE_FORMAL_E3_PREREQUISITE_NOT_PROVEN")
    if design["phase"] == "formal":
        gate, cal_manifest = js("size-calibration-gate.json"), js("calibration-batch-manifest.json")
        declaration = design.get("calibration_gate", {})
        rows = gate.get("cases", [])
        audit.require(declaration.get("sha256") == inputs["size-calibration-gate.json"]
                      and declaration.get("manifest_sha256") == inputs["calibration-batch-manifest.json"]
                      and gate.get("source_manifest_sha256") == inputs["calibration-batch-manifest.json"]
                      and gate.get("schema") == "nixie-e4-size-calibration-v1" and gate.get("status") == "PASS"
                      and gate.get("size_mib") == size and gate.get("checker_sha256") == sha(__file__)
                      and gate.get("timing_policy") == TIMING_POLICY
                      and gate.get("all_three_workloads_strict_pair_timing_passed") is True
                      and len(gate.get("strict_pair_timing", [])) == 3
                      and all(r.get("status") == "PASS" and r.get("timing_pair", {}).get("strict_timing_pair_eligible") is True for r in gate.get("strict_pair_timing", []))
                      and len(rows) == 9 and all(r.get("status") == "PASS" and r.get("phase") == "calibration" and r.get("size_mib") == size for r in rows)
                      and {(r.get("a_kind"), r.get("mode")) for r in rows} == {(k, m) for k in KINDS for m in MODES}
                      and cal_manifest.get("phase") == "calibration"
                      and gate.get("workload_profiles", {}).get(design["A"]["kind"]) == workload_profile(design)[1],
                      "CASE_NINE_CELL_CALIBRATION_GATE_NOT_PROVEN")
    for label, name in (("worker", "e4_worker.py"), ("controller", "e4_case_v2.py"), ("checker", "e4_independent_checker_v2.py")):
        path = Path("scripts-snapshot") / name
        inputs[str(path).replace("\\", "/")] = sha(root / path)
        audit.require(design.get("script_sha256", {}).get(label) == inputs[str(path).replace("\\", "/")],
                      "RUN_SCRIPT_SNAPSHOT_HASH_MISMATCH", label)
    audit.require(design["script_sha256"]["checker"] == sha(__file__), "CHECKER_NOT_SAME_AS_RUN_FROZEN_CHECKER")
    inputs["scripts-snapshot/e3_independent_checker.py"] = sha(root / "scripts-snapshot/e3_independent_checker.py")
    audit.require(inputs["scripts-snapshot/e3_independent_checker.py"] == E3_SHA, "FROZEN_PROTOCOL_CHECKER_SNAPSHOT_CHANGED")
    events = []
    for name in ("daemon.trace.log", "A.log", "B.log"):
        raw, malformed, digest = e3.read_events(root / name)
        inputs[name] = digest
        audit.require(not malformed, "MALFORMED_RAW_EVENT_LOG", {"file": name, "lines": malformed})
        events.extend(raw)
    resource_samples = jl("resource-samples.jsonl")
    resource_audit, minima = e3.verify_resources(resource_samples, jl("host-memory-checks.jsonl"),
                                               gpu_uuid=design["gpu_uuid"], managed_bytes=design["managed_mib"] * MIB)
    audit.merge(resource_audit)
    restore_resource = audit.unique([r for r in resource_samples if r.get("phase") == "before_restore"], "RESTORE_PREFLIGHT_RESOURCE")
    if restore_resource is not None:
        audit.require(restore_resource["resources"]["gpu_free_bytes"] > payload + 1024 * MIB,
                      "RESTORE_PREFLIGHT_PHYSICAL_FREE_NOT_ABOVE_PAYLOAD_PLUS_GIB")
    apid, bpid = ready["A"]["pid"], ready["B"]["pid"]
    for role, expected_bytes in (("A", design["A"]["managed_bytes"]), ("B", payload)):
        map_audit, mapping = e3.verify_allocation_map(events, ready[role], expected_bytes)
        audit.merge(map_audit, role)
        exact_handles = {f'{h["idx"]}<{h["generation"]}>': h["bytes"] for h in ready[role]["handles"]}
        audit.require(mapping == exact_handles, "READY_HANDLES_DIFFER_FROM_RAW_ALLOCATION_MAP", role)
        if role == "B":
            bmap = mapping
            audit.require(len(mapping) == (8 if size == 1024 else 2), "B_EXPECTED_VMM_GENERATION_COUNT_CHANGED")
        else:
            amap = mapping
    audit.require(ready["A"]["allocations"] and sum(x["bytes"] for x in ready["A"]["allocations"]) == 64 * MIB,
                  "A_FIXED_64_MIB_FOOTPRINT_CHANGED")
    go = js("A-go.json")
    epoch = go["epoch_ns"]
    window = design["fixed_window"]
    triggers = {}
    field_by_name = {"evict-trigger": "evict_offset_ns", "restore-trigger": "restore_offset_ns",
                     "observation-end": "observation_end_offset_ns", "B-resume-compute": "b_resume_compute_offset_ns"}
    for name, field in field_by_name.items():
        trigger = js(name + ".json")
        audit.require(trigger.get("epoch_ns") == epoch and trigger.get("scheduled_ns") == epoch + window[field]
                      and type(trigger.get("emitted_ns")) is int and trigger["emitted_ns"] >= trigger["scheduled_ns"],
                      "FIXED_EXTERNAL_TRIGGER_CHANGED", name)
        triggers[name] = trigger
    end = epoch + window["observation_end_offset_ns"]
    resume_schedule = epoch + window["b_resume_compute_offset_ns"]
    audit.require(epoch < epoch + window["evict_offset_ns"] < epoch + window["restore_offset_ns"] < end < resume_schedule,
                  "COMMON_WINDOW_ORDER_INVALID")
    arrivals = [js(Path("arrivals") / f"{i:04d}.json") for i in range(design["A"]["requests"])]
    requests = jl("A.requests.jsonl")
    a_audit, valid = verify_a_requests(requests, arrivals, design["A"], apid, seed, epoch, end)
    audit.merge(a_audit)
    verification = js("A/output-verification.json")
    audit.require(verification.get("raw_output_file") == "A.raw-output-slots.bin", "A_RAW_OUTPUT_PATH_CHANGED")
    raw_output = (root / "A.raw-output-slots.bin").read_bytes()
    inputs["A.raw-output-slots.bin"] = hashlib.sha256(raw_output).hexdigest()
    audit.merge(verify_output_slots(raw_output, verification, requests, design["A"]))
    audit.require(verification.get("verification_start_ns", -1) >= triggers["observation-end"]["emitted_ns"],
                  "A_VERIFICATION_BEFORE_OBSERVATION_END_PUBLICATION")
    a_result, b_result = js("A/result.json"), js("B/result.json")
    audit.require(a_result.get("status") == b_result.get("status") == "PASS"
                  and a_result.get("completed") == len(requests) == design["A"]["requests"]
                  and b_result.get("completed_roundtrips") == 1 and b_result.get("verified_bytes_each") == payload,
                  "WORKER_SUMMARY_DIFFERS_FROM_EVIDENCE")
    checks, restored = jl("B/checkpoints.jsonl"), jl("B/restored-state.jsonl")
    audit.merge(verify_b_numeric(checks, restored, design, bpid))
    before = audit.unique([r for r in checks if r.get("phase") == "before_evict"], "B_BEFORE_STATE")
    after = audit.unique([r for r in checks if r.get("phase") == "after_restore_compute"], "B_AFTER_STATE")
    restored_row = audit.unique(restored, "B_RESTORED_STATE")
    arm = js("rounds/000/B.armed.json")
    audit.require(arm.get("pid") == bpid and arm.get("round_id") == 0 and arm.get("planned_pause") == "idle"
                  and type(timestamp(arm)) is int and timestamp(arm) < epoch, "B_NOT_ARMED_IDLE_BEFORE_A_EPOCH")
    if before is not None:
        audit.require(type(before.get("verification_start_ns")) is int
                      and before["verification_start_ns"] <= before.get("verification_end_ns", -1) <= timestamp(arm) < epoch,
                      "B_INITIAL_VERIFICATION_OVERLAPS_MEASUREMENT")
    operations, timing_coverage = [], {}
    for action, sequence in (("evict", 1), ("restore", 2)):
        prefix = Path("rounds/000")
        request, response = js(prefix / f"{action}.request.json"), js(prefix / f"{action}.response.json")
        command = js(prefix / f"{action}.command.json")
        preflight = js(prefix / f"{action}.preflight.json")
        samples = [r for r in resource_samples if r.get("phase") == "before_" + action]
        sample = audit.unique(samples, "E4_" + action.upper() + "_PREFLIGHT_SAMPLE")
        if sample is not None:
            audit.require(all(preflight.get(k) == v for k, v in clean(sample).items())
                          and preflight.get("action") == action and preflight.get("expected_bytes") == payload,
                          "PREFLIGHT_FILE_DIFFERS_FROM_RESOURCE_LEDGER", action)
            audit.require(type(preflight.get("monotonic_ns")) is int
                          and 0 <= command["start_ns"] - preflight["monotonic_ns"] <= 3_000_000_000,
                          "TRANSFER_PREFLIGHT_NOT_FRESH", action)
        stdout = e3.read_json(root / prefix / command["stdout_file"])
        inputs[str(prefix / command["stdout_file"]).replace("\\", "/")] = sha(root / prefix / command["stdout_file"])
        inputs[str(prefix / command["stderr_file"]).replace("\\", "/")] = sha(root / prefix / command["stderr_file"])
        audit.require(command.get("exit_code") == 0 and stdout == response, "COMMAND_EXIT_OR_STDOUT_MISMATCH", action)
        audit.require(request.get("action") == action and request.get("sequence") == sequence
                      and request.get("pause_mode") == mode and request.get("session_id") == design["session_id"]
                      and request.get("operation_id") == design["session_id"] + "-" + str(sequence),
                      "BOUNDED_REQUEST_DIFFERS_FROM_PLAN", action)
        for role, field in (("A", "observer"), ("B", "victim")):
            audit.require(request.get(field) == {k: ready[role][k] for k in ("pid", "starttime_ticks")},
                          "BOUNDED_REQUEST_PROCESS_IDENTITY_MISMATCH", role)
        audit.require(request.get("expected_bytes") == payload
                      and {f'{h["idx"]}<{h["generation"]}>': h["bytes"] for h in request["expected_handles"]} == bmap
                      and {f'{h["idx"]}<{h["generation"]}>': h["bytes"] for h in request["observer_handles"]} == amap,
                      "BOUNDED_REQUEST_WHOLE_INVENTORY_MISMATCH", action)
        op_audit, receipt = e3.verify_bounded_operation(events, request, valid, planned_pause="idle" if action == "evict" else None)
        # E4 measures effects, so missing A progress in one short copy window is
        # retained as an observation and never removed from the exported receipt.
        receipt["progress_observations"] = [x for x in op_audit.missing if x["code"] == "NO_A_COMPLETE_REQUEST_IN_POSITIVE_B_DIRECTION_RPC"]
        op_audit.missing = [x for x in op_audit.missing if x["code"] != "NO_A_COMPLETE_REQUEST_IN_POSITIVE_B_DIRECTION_RPC"]
        audit.merge(op_audit, action)
        audit.merge(verify_resume(events, request, receipt), action)
        timing = js(prefix / f"{action}.timing.json")
        timing_audit, timing_receipt = verify_trigger_timing(timing, triggers[action + "-trigger"], command, receipt, preflight)
        guard_begin = triggers[action + "-trigger"]["scheduled_ns"] - TIMING_POLICY["fast_poll_guard_ns"]
        overlapping_resources = []
        for sample in resource_samples:
            host, monitor = sample["windows"], sample["resources"]["monitor"]
            for source_name, low, high in (("windows_nonce", host["start_monotonic_ns"], host["finish_monotonic_ns"]),
                                          ("persistent_resource_monitor", monitor["parent_start_ns"], monitor["parent_end_ns"])):
                if low < command["start_ns"] and high > guard_begin:
                    overlapping_resources.append({"phase": sample["phase"], "source": source_name, "start_ns": low, "end_ns": high})
        timing_audit.cover(not overlapping_resources, "V2_SLOW_RESOURCE_QUERY_OVERLAPS_FAST_DISPATCH_WINDOW", overlapping_resources)
        timing_receipt["slow_resource_intervals_in_fast_window"] = overlapping_resources
        timing_receipt["status"] = timing_audit.status
        audit.merge(timing_audit, action)
        timing_coverage[action] = timing_receipt
        if receipt.get("request") is not None and receipt.get("complete") is not None:
            lo, hi = timestamp(receipt["request"]), timestamp(receipt["complete"])
            audit.require(triggers[action + "-trigger"]["emitted_ns"] <= command["start_ns"] <= lo <= hi <= command["end_ns"],
                          "COMMAND_NOT_BOUND_TO_EXTERNAL_TRIGGER", action)
            audit.require(receipt["complete"].get("extra", {}).get("response") == response,
                          "SAVED_RESPONSE_DIFFERS_FROM_RAW_TERMINAL", action)
            audit.require(response.get("status") == "PASS" and response.get("held") is (action == "evict")
                          and response.get("expected_handles") == request["expected_handles"], "BOUNDED_RESPONSE_FAILED", action)
            audit.cover(hi <= end, "TRANSFER_COMPLETED_AFTER_FIXED_OBSERVATION_WINDOW", action)
        operations.append(receipt)
    evict, restore = operations
    if all(o.get("request") is not None and o.get("complete") is not None for o in operations):
        low, high = timestamp(evict["request"]), timestamp(restore["complete"])
        audit.require(timestamp(evict["complete"]) < timestamp(restore["request"]), "RESTORE_PRECEDES_COMPLETED_EVICTION")
        if mode != "global":
            audit.merge(e3.verify_local_observer(events, observer_pid=apid, session_start_ns=low, session_end_ns=high))
        held_low, held_high = timestamp(evict["complete"]), timestamp(restore["request"])
        audit.require(not [e for e in events if kind(e) == "hybrid_active_set" and e.get("reason") == "enable"
                           and e.get("enabled_pid") == bpid and e3.inside(e, held_low, held_high)], "B_ENABLED_DURING_HELD_SESSION")
        if restored_row is not None and after is not None:
            start, finish = restored_row.get("verification_start_ns"), restored_row.get("verification_end_ns")
            post_launch, post_sync = after.get("post_restore_launch_ns"), after.get("post_restore_sync_ns")
            ordered = [start, finish, timestamp(restored_row), post_launch, post_sync, after.get("verification_start_ns"),
                       after.get("verification_end_ns"), timestamp(after)]
            audit.require(all(type(t) is int for t in ordered) and ordered == sorted(ordered)
                          and start >= max(high, triggers["B-resume-compute"]["emitted_ns"], end),
                          "B_VERIFICATION_OR_COMPUTE_PRECEDES_POSTWINDOW_RELEASE")
    command_ids = {e.get("operation_id") for e in events if kind(e) == "bounded_transfer" and e.get("phase") == "request"}
    audit.require(command_ids == {design["session_id"] + "-1", design["session_id"] + "-2"}, "UNPLANNED_BOUNDED_COMMANDS")
    migrations = [e for e in events if kind(e) == "migration_start"]
    expected_count = 0 if mode == "control" else 2 * len(bmap)
    audit.require(len(migrations) == expected_count and all(e.get("pid") == bpid and e.get("device") == 0
                  and (e.get("source"), e.get("destination")) in (("gpu", "shm"), ("shm", "gpu")) for e in migrations),
                  "EXTRA_MIGRATION_OR_UNSUPPORTED_TIER")
    # Validate the certified lifecycle from raw markers, in addition to exit0.
    barrier, release = js("exit-barrier.json"), js("release-workers.json")
    audit.require(barrier.get("status") == "PASS" and release.get("session_id") == design["session_id"]
                  and release.get("roles") == ["A", "B"] and barrier["certified_ns"] <= timestamp(release), "EXIT_BARRIER_INVALID")
    for role in ("A", "B"):
        finish = js(Path(role) / "finish-ready.json")
        receipt = barrier.get("roles", {}).get(role, {})
        audit.require(receipt.get("finish_ready_sha256") == inputs[f"{role}/finish-ready.json"]
                      and receipt.get("ownership", {}).get("status") == "owned-live"
                      and finish.get("pid") == ready[role]["pid"] and finish.get("starttime_ticks") == ready[role]["starttime_ticks"]
                      and finish.get("allocations") == ready[role]["allocations"] and finish.get("allocation_release_authorized") is False
                      and finish.get("status") == "PASS" and timestamp(finish) <= barrier["certified_ns"], "EXIT_BARRIER_ROLE_MISMATCH", role)
    if reference_root is not None:
        ref = Path(reference_root)
        ref_design, ref_validation = e3.read_json(ref / "design.json"), e3.read_json(ref / "validation.json")
        inputs["reference/validation.json"] = sha(ref / "validation.json")
        expected_reference_files = {"design.json", "completion.json", "validation.json", "B/checkpoints.jsonl", "B/restored-state.jsonl", "A/result.json", "B/result.json"}
        declared_reference = design.get("reference", {}).get("file_sha256", {})
        audit.require(set(declared_reference) == expected_reference_files, "REFERENCE_HASH_RECEIPT_INCOMPLETE")
        for name in sorted(expected_reference_files):
            inputs["reference/" + name] = sha(ref / name)
            audit.require(declared_reference.get(name) == inputs["reference/" + name], "MATCHED_REFERENCE_CHANGED_SINCE_LAUNCH", name)
        audit.require(ref_validation.get("status") == "PASS" and ref_design.get("mode") == "control", "REFERENCE_NOT_PASSED_CONTROL")
        for key in ("phase", "size_mib", "seed", "repeat", "A", "B", "fixed_window", "script_sha256", "build_manifest_sha256", "shmem_mib"):
            audit.require(ref_design.get(key) == design.get(key), "REFERENCE_CONDITION_CHANGED", key)
        audit.merge(e3.verify_state_against_reference(checks, e3.read_jsonl(ref / "B/checkpoints.jsonl"), expected_rounds=1, expected_bytes=payload))
        ref_restored = e3.read_jsonl(ref / "B/restored-state.jsonl")
        audit.require(len(ref_restored) == len(restored) == 1 and all(ref_restored[0].get(k) == restored[0].get(k)
                      for k in ("state_sha256", "output_sha256", "compute_index", "verified_bytes")), "B_RESTORED_STATE_DIFFERS_FROM_CONTROL")
    elif mode != "control":
        audit.cover(False, "MATCHED_CONTROL_REFERENCE_MISSING")
    completed_in_window = [r for r in valid if r["sync_end_ns"] <= end]
    audit.cover(len(completed_in_window) == design["A"]["requests"], "A_REQUESTS_INCOMPLETE_AT_FIXED_WINDOW",
                {"completed": len(completed_in_window), "planned": design["A"]["requests"]})
    metrics = {
        "planned_requests": design["A"]["requests"], "eventual_validated_requests": len(valid),
        "completed_in_fixed_window": len(completed_in_window), "fixed_window_ns": window["observation_end_offset_ns"],
        "scheduled_to_sync": distribution_ns([r["sync_end_ns"] - r["scheduled_ns"] for r in valid]),
        "emitted_to_sync": distribution_ns([r["sync_end_ns"] - r["emitted_ns"] for r in valid]),
        "visible_to_sync": distribution_ns([r["sync_end_ns"] - r["visible_ns"] for r in valid]),
        "launch_call": distribution_ns([r["launch_return_ns"] - r["launch_start_ns"] for r in valid]),
        "arrival_lateness": distribution_ns([r["emitted_ns"] - r["scheduled_ns"] for r in valid]),
        "completed_mad_operations_in_window": sum(r["mad_operations"] for r in completed_in_window),
        "completed_memory_read_bytes_in_window": sum(r["memory_read_bytes"] for r in completed_in_window),
        "direction_rpc_counts": dict(Counter("D2H" if e["source"] == "gpu" else "H2D" for e in migrations)),
        "direction_rpc_ms": {}, "direction_copy_envelope_ms": {}, "operation_host_ms": {},
        "stop_counts": {}, "a_gate_pause_host_ms": [], "roundtrip_host_ms": None,
        "operation_request_offset_ms": {}, "operation_request_lateness_ms": {},
        "fixed_marker_lateness_ms": {name: (row["emitted_ns"] - row["scheduled_ns"]) / 1e6 for name, row in triggers.items()},
        "latency_definition": "External scheduled/emitted arrival to host-observed cudaDeviceSynchronize return; output verification occurs later.",
        "device_dma_overlap": "UNKNOWN",
        "restore_preflight_gpu_free_bytes": restore_resource["resources"]["gpu_free_bytes"] if restore_resource else None,
        "restore_preflight_scope": "Independent adjacent resource sample; not the internal NVML value read by the core guard."}
    for operation in operations:
        action = operation["action"]
        if operation.get("complete") and operation.get("request"):
            metrics["operation_host_ms"][action] = (timestamp(operation["complete"]) - timestamp(operation["request"])) / 1e6
            metrics["operation_request_offset_ms"][action] = (timestamp(operation["request"]) - epoch) / 1e6
            metrics["operation_request_lateness_ms"][action] = (timestamp(operation["request"]) - triggers[action + "-trigger"]["scheduled_ns"]) / 1e6
        if operation.get("copy_begin") and operation.get("copy_end"):
            metrics["direction_copy_envelope_ms"][action] = (timestamp(operation["copy_end"]) - timestamp(operation["copy_begin"])) / 1e6
        metrics["direction_rpc_ms"][action] = [
            (timestamp(c["end"]) - timestamp(c["start"])) / 1e6 for c in operation["copies"] if c.get("start") and c.get("end")]
        metrics["stop_counts"][action] = len(operation["quiescence"])
        if str(apid) in operation["quiescence"]:
            q = operation["quiescence"][str(apid)]
            resume = [e for e in events if kind(e) == "bounded_transfer" and e.get("operation_id") == operation["operation_id"] and e.get("phase") == "observer_resume"]
            if q.get("begin") and len(resume) == 1:
                metrics["a_gate_pause_host_ms"].append((timestamp(resume[0]) - timestamp(q["begin"])) / 1e6)
    if evict.get("request") and restore.get("complete"):
        metrics["roundtrip_host_ms"] = (timestamp(restore["complete"]) - timestamp(evict["request"])) / 1e6
    profile, profile_sha = workload_profile(design)
    return {"schema": "nixie-e4-independent-case-v1", "status": audit.status, "errors": audit.errors, "missing": audit.missing,
            "case_id": case.get("case_id", root.name), "phase": design["phase"], "mode": mode, "size_mib": size,
            "seed": seed, "repeat": design["repeat"], "a_kind": design["A"]["kind"], "metrics": metrics,
            "operations": operations, "resource_minima_bytes": minima, "input_hashes": inputs,
            "measurement_policy": POLICY, "frozen_e3_checker_sha256": E3_SHA,
            "timing_policy": TIMING_POLICY, "timing_coverage": timing_coverage,
            "workload_profile": profile, "workload_profile_sha256": profile_sha,
            "E4_formal_authorized_by_this_case_alone": False,
            "scope": "Sealed independent processes; positive-byte host copy RPC evidence, not hardware DMA overlap. No performance-improvement gate."}


def audit_batch(manifest_path):
    """Audit fixed 27 calibration or all 135 formal cells without selection."""
    manifest_path = Path(manifest_path).resolve()
    manifest = e3.read_json(manifest_path)
    audit, prerequisite_receipts = Audit(), {}
    phase = manifest.get("phase")
    audit.require(manifest.get("schema") == "e4-batch-v1" and phase in ("calibration", "formal"), "E4_BATCH_SCHEMA_INVALID")
    audit.require(manifest.get("measurement_policy") == POLICY, "E4_BATCH_MEASUREMENT_POLICY_NOT_FROZEN")
    audit.require(manifest.get("timing_policy") == TIMING_POLICY, "V2_BATCH_TIMING_POLICY_NOT_FROZEN")
    cases = manifest.get("cases", [])
    repeats = [1] if phase == "calibration" else list(range(1, 6))
    expected_count = 27 if phase == "calibration" else 135
    expected_cells = {(workload, size, mode, repeat) for workload in KINDS for size in SIZES for mode in MODES for repeat in repeats}
    actual_cells = [(c.get("a_kind"), c.get("size_mib"), c.get("mode"), c.get("repeat")) for c in cases]
    audit.require(len(cases) == expected_count and len(set(actual_cells)) == expected_count and set(actual_cells) == expected_cells,
                  "E4_FIXED_CELL_DENOMINATOR_CHANGED", expected_count)
    audit.require(len({c.get("case_id") for c in cases}) == len(cases), "DUPLICATE_E4_CASE_ID")
    index = {c["case_id"]: c for c in cases}
    def locate(path):
        path = Path(path)
        return path if path.is_absolute() else manifest_path.parent / path
    def prerequisite(name):
        declared = manifest.get("prerequisites", {}).get(name)
        if not declared:
            return None
        path = locate(declared["path"])
        if not path.is_file():
            audit.cover(False, "PREREQUISITE_EVIDENCE_MISSING", name)
            return None
        observed_sha = sha(path)
        audit.require(observed_sha == declared.get("sha256"), "PREREQUISITE_HASH_MISMATCH", name)
        result = e3.read_json(path)
        prerequisite_receipts[name] = {"path": str(path), "sha256": observed_sha, "status": result.get("status")}
        return result
    e3_result = prerequisite("e3")
    e3_ok = bool(e3_result and e3_result.get("schema") == "nixie-e3-independent-batch-v1"
                 and e3_result.get("status") == "PASS" and e3_result.get("E4_eligible") is True
                 and e3_result.get("phase") == "formal" and e3_result.get("declared_cases") == 12
                 and e3_result.get("safety_verified_roundtrips") == 330
                 and e3_result.get("checker_sha256") == E3_SHA)
    audit.cover(e3_ok, "FORMAL_E3_GATE_NOT_PROVEN")
    size_gates = {}
    for size in SIZES:
        declared = manifest.get("prerequisites", {}).get("size_calibrations", {}).get(str(size))
        if declared is None and size == 1024:
            declared = manifest.get("prerequisites", {}).get("large_b_1024")
        if declared:
            gate_path = locate(declared["path"])
            if gate_path.is_file():
                gate = e3.read_json(gate_path)
                audit.require(sha(gate_path) == declared["sha256"], "SIZE_CALIBRATION_HASH_MISMATCH", size)
                cells = gate.get("cases", [])
                gate_ok = (gate.get("schema") == "nixie-e4-size-calibration-v1" and gate.get("status") == "PASS"
                           and gate.get("size_mib") == size and gate.get("checker_sha256") == sha(__file__)
                           and gate.get("timing_policy") == TIMING_POLICY
                           and gate.get("all_three_workloads_strict_pair_timing_passed") is True
                           and len(gate.get("strict_pair_timing", [])) == 3
                           and all(r.get("status") == "PASS" and r.get("timing_pair", {}).get("strict_timing_pair_eligible") is True for r in gate.get("strict_pair_timing", []))
                           and len(cells) == 9 and all(c.get("status") == "PASS" and c.get("phase") == "calibration" and c.get("size_mib") == size for c in cells)
                           and {(c.get("a_kind"), c.get("mode")) for c in cells} == {(k, m) for k in KINDS for m in MODES})
                size_gates[size] = (gate_ok, gate)
                prerequisite_receipts[f"size_{size}"] = {"path": str(gate_path), "sha256": sha(gate_path), "accepted": gate_ok}
    large_ok = size_gates.get(1024, (False, None))[0]
    outcomes = []
    for case in cases:
        root = locate(case["root"])
        base = {k: case.get(k) for k in ("case_id", "a_kind", "size_mib", "mode", "repeat", "seed")}
        if not root.exists():
            outcomes.append(dict(base, status="UNEXECUTED"))
            continue
        audit.require(e3_ok, "E4_EXECUTED_WITHOUT_FORMAL_E3_GATE", case["case_id"])
        if phase == "formal":
            audit.require(size_gates.get(case["size_mib"], (False, None))[0], "E4_EXECUTED_WITHOUT_NINE_CELL_SIZE_CALIBRATION", case["case_id"])
        reference = None
        if case["mode"] != "control":
            reference_case = index.get(case.get("reference_case_id"))
            audit.require(reference_case is not None and reference_case.get("mode") == "control"
                          and all(reference_case.get(k) == case.get(k) for k in ("a_kind", "size_mib", "seed", "repeat")),
                          "E4_CONTROL_REFERENCE_NOT_PAIRED", case["case_id"])
            if reference_case:
                reference = locate(reference_case["root"])
        try:
            result = audit_case(root, reference_root=reference, case=case)
            if phase == "formal" and case["size_mib"] in size_gates:
                gate = size_gates[case["size_mib"]][1]
                audit.require(result.get("workload_profile_sha256") == gate.get("workload_profiles", {}).get(case["a_kind"]),
                              "FORMAL_WORKLOAD_DIFFERS_FROM_CALIBRATION", case["case_id"])
        except FileNotFoundError as error:
            result = dict(base, status="MISSING_EVIDENCE", error=str(error))
        except (ValueError, KeyError, TypeError, OSError) as error:
            result = dict(base, status="FAIL", error=f"{type(error).__name__}: {error}")
        outcomes.append(result)
    results = {c["case_id"]: c for c in outcomes}
    paired, all_pair_rows = [], []
    for workload in KINDS:
        for size in SIZES:
            for repeat in repeats:
                group = [c for c in cases if (c["a_kind"], c["size_mib"], c["repeat"]) == (workload, size, repeat)]
                triplet = {c["mode"]: results[c["case_id"]] for c in group}
                timing_pair = paired_timing(triplet, workload)
                eligible = set(triplet) == set(MODES) and all(c["status"] == "PASS" for c in triplet.values())
                numeric_protocol_complete = eligible
                eligible = eligible and timing_pair["strict_timing_pair_eligible"]
                row = {"a_kind": workload, "size_mib": size, "repeat": repeat,
                       "status": "PASS" if eligible else "TIMING_PHASE_NOT_MATCHED" if numeric_protocol_complete else "NOT_COMPLETE_PAIRED_TRIPLET",
                       "timing_pair": timing_pair,
                       "cases": {m: c["case_id"] for m, c in triplet.items()}}
                if eligible:
                    metrics = {m: c["metrics"] for m, c in triplet.items()}
                    row["scheduled_to_sync_p95_ms"] = {m: metrics[m]["scheduled_to_sync"]["p95_ms"] for m in MODES}
                    row["local_minus_global_p95_ms"] = row["scheduled_to_sync_p95_ms"]["local"] - row["scheduled_to_sync_p95_ms"]["global"]
                    row["local_minus_control_p95_ms"] = row["scheduled_to_sync_p95_ms"]["local"] - row["scheduled_to_sync_p95_ms"]["control"]
                    row["fixed_window_completed_requests"] = {m: metrics[m]["completed_in_fixed_window"] for m in MODES}
                    paired.append(row)
                all_pair_rows.append(row)
    counts = Counter(c["status"] for c in outcomes)
    for workload in KINDS:
        configurations = set()
        for result in outcomes:
            if result.get("a_kind") == workload and result.get("workload_profile"):
                profile = result["workload_profile"]
                configurations.add(json.dumps({key: value for key, value in profile.items() if key not in ("B", "size_mib")}, sort_keys=True))
        audit.require(len(configurations) <= 1, "A_WORK_OR_WINDOW_CHANGED_BETWEEN_SIZES_OR_MODES", workload)
    complete = not audit.errors and not audit.missing and counts.get("PASS", 0) == expected_count and len(paired) == expected_count // 3
    generated_gates = {}
    if phase == "calibration":
        for size in SIZES:
            rows = [c for c in outcomes if c.get("size_mib") == size]
            profiles = {workload: {c.get("workload_profile_sha256") for c in rows if c.get("a_kind") == workload} for workload in KINDS}
            paired_rows = [r for r in all_pair_rows if r["size_mib"] == size]
            passed = (not audit.errors and e3_ok and len(rows) == 9 and all(c["status"] == "PASS" for c in rows)
                      and all(len(v) == 1 and None not in v for v in profiles.values())
                      and len(paired_rows) == 3 and all(r["status"] == "PASS" for r in paired_rows))
            generated_gates[str(size)] = {"schema": "nixie-e4-size-calibration-v1", "status": "PASS" if passed else "FAIL",
                "size_mib": size, "cases": [{k: c.get(k) for k in ("case_id", "status", "phase", "mode", "a_kind", "size_mib", "workload_profile_sha256", "metrics")} for c in rows],
                "workload_profiles": {k: next(iter(v)) if len(v) == 1 else None for k, v in profiles.items()},
                "source_manifest_sha256": sha(manifest_path), "checker_sha256": sha(__file__), "formal_cases_completed": 0,
                "timing_policy": TIMING_POLICY, "strict_pair_timing": paired_rows,
                "all_three_workloads_strict_pair_timing_passed": len(paired_rows) == 3 and all(r["status"] == "PASS" for r in paired_rows)}
    return {"schema": "nixie-e4-independent-batch-v1", "status": "PASS" if complete else "FAIL" if audit.errors or counts.get("FAIL") else "INCOMPLETE",
            "phase": phase, "declared_cases": expected_count, "size_calibration_gates": generated_gates,
            "original_planned_cases": 135, "original_planned_paired_triplets": 45,
            "current_cohort_planned_requests": expected_count * 200,
            "original_planned_large_b_cases": 45, "original_planned_requests": 135 * 200,
            "status_counts": dict(counts), "qualified_complete_triplets": len(paired),
            "qualified_success_subset_declared": len(paired) < 45, "paired_triplets": all_pair_rows,
            "cases": outcomes, "manifest_errors": audit.errors, "manifest_missing": audit.missing,
            "prerequisites": prerequisite_receipts, "large_b_gate_passed": large_ok,
            "measurement_policy": POLICY, "manifest_sha256": sha(manifest_path), "checker_sha256": sha(__file__),
            "timing_policy": TIMING_POLICY, "strict_pair_qualification_independent_of_performance": True,
            "performance_improvement_required": False, "per_copy_A_progress_required": False,
            "scope": "Five paired repeats screen effects. Do not infer production tail latency, full GPU saturation, or device DMA overlap."}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--kind", choices=("batch", "case"), default="batch")
    parser.add_argument("--reference-root", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = audit_case(args.input, reference_root=args.reference_root) if args.kind == "case" else audit_batch(args.input)
    encoded = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        if args.output.exists():
            raise SystemExit("Refusing to overwrite an existing audit")
        args.output.write_text(encoded, encoding="utf-8")
    else:
        print(encoded)
