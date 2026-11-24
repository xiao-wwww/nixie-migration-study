"""Independent CPU-only E5 acceptance primitives; not a case/protocol validator.

The final raw-event adapter is deliberately absent until the new three-client
core and worker schemas are frozen.  These functions validate declared budget
arithmetic, fixed arrivals, numerical manifests, causal order and denominators.
A PASS returned by one function certifies that function's limited scope only.
This module never starts a process, imports CUDA, or infers a missing event.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import argparse
import hashlib
import json
from pathlib import Path
import re

NS = 1_000_000_000
SHA256 = re.compile(r"^[0-9a-f]{64}$")


@dataclass
class Check:
    scope: str
    errors: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    evidence: dict = field(default_factory=dict)

    def need(self, ok, message):
        if not ok:
            self.errors.append(message)
        return bool(ok)

    def report(self):
        return dict(schema="e5-primitive-check-v1", scope=self.scope,
                    status="FAIL" if self.errors else "NOT_COVERED" if self.missing else "PASS",
                    errors=self.errors, missing=self.missing, evidence=self.evidence,
                    complete_E5_acceptance=False)


def integer(value, minimum=0):
    return type(value) is int and value >= minimum


def canonical_sha256(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode()).hexdigest()


def audit_budget(measurement):
    """Arithmetic only: caller must independently bind measurements to raw data.

    Required keys: accounting_basis, capacity_bytes, managed_margin_bytes,
    state_bytes:{A,B,C}, pair_peak_bytes:{AB,AC,AB_restore},
    b_reclaimable_bytes, shm_available_bytes, shm_reserve_bytes.
    """
    c = Check("Managed budget feasibility and staging arithmetic; physical/host resources require raw-event audit")
    c.need(isinstance(measurement.get("accounting_basis"), str) and bool(measurement.get("accounting_basis")),
           "Missing common accounting basis")
    scalars = ["capacity_bytes", "managed_margin_bytes", "b_reclaimable_bytes",
               "shm_available_bytes", "shm_reserve_bytes"]
    for key in scalars:
        c.need(integer(measurement.get(key)), "Invalid nonnegative integer " + key)
    for group, keys in (("state_bytes", ("A", "B", "C")),
                        ("pair_peak_bytes", ("AB", "AC", "AB_restore"))):
        values = measurement.get(group, {})
        c.need(isinstance(values, dict), "Invalid " + group)
        for key in keys:
            c.need(isinstance(values, dict) and integer(values.get(key), 1), "Missing positive " + group + "." + key)
    if c.errors:
        return c.report()
    s = measurement["state_bytes"]
    p = measurement["pair_peak_bytes"]
    cap = measurement["capacity_bytes"]
    margin = measurement["managed_margin_bytes"]
    lower = max(p.values()) + margin
    upper = sum(s.values()) - 1
    deficit = sum(s.values()) - cap
    c.need(p["AB"] >= s["A"] + s["B"], "AB peak cannot be below complete live A+B state")
    c.need(p["AC"] >= s["A"] + s["C"], "AC peak cannot be below complete live A+C state")
    c.need(p["AB_restore"] >= s["A"] + s["B"], "Restore peak cannot be below complete live A+B state")
    c.need(lower <= upper, "No feasible managed capacity interval")
    c.need(lower <= cap <= upper, "Frozen cap is outside feasible managed interval")
    c.need(0 < deficit <= measurement["b_reclaimable_bytes"], "B cannot fill a positive C deficit")
    c.need(measurement["b_reclaimable_bytes"] == s["B"], "Whole-B reclaimable bytes do not match complete live managed B state")
    c.need(measurement["shm_available_bytes"] >= s["B"] + measurement["shm_reserve_bytes"],
           "Insufficient SHM for complete B plus the declared reserve")
    c.evidence.update(lower_inclusive_bytes=lower, upper_inclusive_bytes=upper,
                      frozen_capacity_bytes=cap, C_deficit_bytes=deficit,
                      staging_payload_bytes=s["B"], raw_measurements_bound=False)
    return c.report()


def offsets(pattern):
    if pattern == "steady":
        return [i * NS for i in range(48)]
    if pattern == "burst":
        return [(i // 4) * 4 * NS for i in range(48)]
    raise ValueError("Unknown E5 arrival pattern")


def audit_arrivals(pattern, epoch_ns, arrivals):
    c = Check("Fixed external A arrival schedule and emission timestamps")
    c.need(integer(epoch_ns), "Missing epoch")
    try:
        expected = offsets(pattern)
    except ValueError as exc:
        c.errors.append(str(exc))
        return c.report()
    c.need(isinstance(arrivals, list) and len(arrivals) == 48, "Expected exactly 48 A arrivals")
    if not isinstance(arrivals, list):
        return c.report()
    ids = [a.get("request_id") for a in arrivals if isinstance(a, dict)]
    c.need(ids == list(range(48)), "A arrival IDs must occur exactly once in frozen request order")
    lateness = []
    previous_emit = -1
    for i, row in enumerate(arrivals):
        if not isinstance(row, dict) or i >= 48 or not integer(epoch_ns):
            c.errors.append("Malformed arrival row")
            continue
        c.need(row.get("scheduled_ns") == epoch_ns + expected[i], f"Arrival {i}: scheduled time changed")
        emitted = row.get("emitted_ns")
        if c.need(integer(emitted), f"Arrival {i}: missing actual emission"):
            c.need(emitted >= epoch_ns + expected[i], f"Arrival {i}: emitted before scheduled arrival")
            c.need(emitted >= previous_emit, f"Arrival {i}: emission order reversed")
            lateness.append(emitted - epoch_ns - expected[i])
            previous_emit = emitted
    c.evidence.update(emission_lateness_ns=lateness,
                      max_emission_lateness_ns=max(lateness, default=None),
                      lateness_acceptance="Not assigned by this primitive; freeze with final controller design")
    return c.report()


def pending_in_window(requests, begin_ns, end_ns):
    """Actual emitted-to-completed overlap, not planned arrival or GPU overlap."""
    c = Check("Actual A pending requests in a bound host switch window")
    if not c.need(integer(begin_ns) and integer(end_ns) and begin_ns < end_ns, "Invalid bound window"):
        return c.report()
    at_start, during, completed_inside, evidence = [], [], [], []
    seen = set()
    for row in requests:
        rid, emitted, done = row.get("request_id"), row.get("emitted_ns"), row.get("done_ns")
        if not c.need(integer(rid) and rid not in seen, "Duplicate or malformed request ID"):
            continue
        seen.add(rid)
        if not c.need(integer(emitted) and integer(done) and emitted <= done, f"Request {rid}: missing actual pending interval"):
            continue
        if emitted < end_ns and done > begin_ns:
            evidence.append(rid)
            (at_start if emitted <= begin_ns else during).append(rid)
        launch, sync = row.get("launch_start_ns"), row.get("sync_end_ns")
        if integer(launch) and integer(sync) and begin_ns <= launch < sync <= end_ns:
            completed_inside.append(rid)
    if not evidence:
        c.missing.append("No actual emitted but unfinished A request overlaps the bound switch window")
    c.evidence.update(window_ns=[begin_ns, end_ns], pending_at_start=at_start,
                      arrived_during_window=during, any_pending_request_ids=evidence,
                      complete_host_launch_to_sync_inside=completed_inside,
                      hardware_DMA_overlap="UNKNOWN")
    return c.report()


def compare_state_manifests(reference, observed):
    """Strict complete manifest equality; coverage inventory is a separate gate.

    Manifest schema: tensors[{path,dtype,shape,nbytes,sha256}], scalars, rng,
    data_cursor, includes{model_parameters,model_buffers,optimizer_tensors,
    optimizer_scalars,gradients}. Explicit None gradients are scalar entries.
    File adapters must independently verify raw bytes/hash and storage coverage.
    """
    c = Check("Exact Native tensor/scalar/RNG/data-cursor state-manifest equality")
    groups = ["model_parameters", "model_buffers", "optimizer_tensors", "optimizer_scalars", "gradients"]
    for label, state in (("Native", reference), ("observed", observed)):
        if not c.need(isinstance(state, dict), label + " manifest missing"):
            continue
        inc = state.get("includes", {})
        c.need(isinstance(inc, dict) and all(inc.get(k) is True for k in groups), label + " incomplete state categories")
        for k in ("scalars", "rng", "data_cursor"):
            c.need(k in state, label + " missing " + k)
        tensors = state.get("tensors")
        if not c.need(isinstance(tensors, list) and bool(tensors), label + " no tensor inventory"):
            continue
        paths = []
        for row in tensors:
            if not c.need(isinstance(row, dict), label + " malformed tensor"):
                continue
            path = row.get("path")
            c.need(isinstance(path, str) and bool(path), label + " tensor missing path")
            paths.append(path)
            c.need(isinstance(row.get("dtype"), str) and bool(row.get("dtype")), label + " tensor missing dtype")
            shape = row.get("shape")
            c.need(isinstance(shape, list) and all(integer(n) for n in shape), label + " invalid tensor shape")
            c.need(integer(row.get("nbytes")), label + " invalid tensor byte count")
            digest = row.get("sha256")
            c.need(isinstance(digest, str) and SHA256.fullmatch(digest), label + " invalid tensor SHA256")
        c.need(len(paths) == len(set(map(str, paths))), label + " duplicate tensor paths")
    if not c.errors:
        canonical = lambda s: dict(tensors=sorted(s["tensors"], key=lambda x: x["path"]),
                                   scalars=s["scalars"], rng=s["rng"], data_cursor=s["data_cursor"], includes=s["includes"])
        c.need(canonical(reference) == canonical(observed), "Complete state manifest differs from Native")
        c.evidence.update(reference_sha256=canonical_sha256(canonical(reference)),
                          observed_sha256=canonical_sha256(canonical(observed)),
                          tensor_count=len(observed["tensors"]), raw_tensor_bytes_verified=False)
    return c.report()


def audit_step_accounting(role, steps, epoch_ns):
    """64 total completed optimizer steps: B 1+63, C 0+64."""
    c = Check("Frozen E5 training-step lifecycle and total useful work")
    c.need(role in ("B", "C"), "Unknown training role")
    c.need(integer(epoch_ns), "Missing epoch")
    c.need(isinstance(steps, list) and len(steps) == 64, "Expected 64 total completed optimizer steps")
    if c.errors:
        return c.report()
    c.need([r.get("step") for r in steps] == list(range(1, 65)), "Optimizer step IDs must be exactly 1..64")
    before_epoch = []
    for row in steps:
        step, done = row.get("step"), row.get("completed_ns")
        c.need(row.get("batch_size") == 128, "Effective batch changed")
        c.need(row.get("optimizer_completed") is True, "Unconfirmed optimizer completion")
        if c.need(integer(done), "Missing step completion time") and done < epoch_ns:
            before_epoch.append(step)
    c.need(before_epoch == ([1] if role == "B" else []), "Incorrect pre-epoch step lifecycle")
    c.evidence.update(total_steps=64, effective_samples=64 * 128,
                      pre_epoch_steps=before_epoch, post_epoch_steps=64 - len(before_epoch))
    return c.report()


def audit_causal_order(strategy, timeline):
    """Timestamp ordering only; caller must bind every event to raw PID/op evidence."""
    c = Check("Declared application-switch lifecycle ordering; no protocol inference")
    c.need(strategy in ("wait", "global", "local"), "Unknown E5 strategy")
    common = ["epoch_ns", "C_arrival_emitted_ns", "C_admitted_ns", "C_first_cuda_ns",
              "C_first_useful_step_ns", "C_last_useful_step_ns", "C_verification_complete_ns",
              "C_gpu_release_complete_ns", "B_last_useful_step_ns", "B_gpu_release_complete_ns"]
    migrated = ["B_evict_requested_ns", "B_D2H_begin_ns", "B_D2H_end_ns", "B_copied_publication_ns",
                "B_restore_requested_ns", "B_H2D_begin_ns", "B_H2D_end_ns", "B_restore_publication_ns",
                "B_first_resumed_step_ns"]
    for key in common + ([] if strategy == "wait" else migrated):
        c.need(integer(timeline.get(key)), "Missing " + key)
    if c.errors:
        return c.report()
    t = timeline
    chains = [common[:6], ["C_last_useful_step_ns", "C_verification_complete_ns", "C_gpu_release_complete_ns"],
              ["B_last_useful_step_ns", "B_gpu_release_complete_ns"]]
    if strategy == "wait":
        chains.append(["C_arrival_emitted_ns", "B_last_useful_step_ns", "B_gpu_release_complete_ns", "C_admitted_ns"])
        c.need(t.get("B_copy_operation_count") == 0, "Wait strategy includes a B copy operation")
    else:
        chains.extend([
            ["C_arrival_emitted_ns", "B_evict_requested_ns", "B_D2H_begin_ns", "B_D2H_end_ns", "B_copied_publication_ns", "C_admitted_ns"],
            ["C_gpu_release_complete_ns", "B_restore_requested_ns", "B_H2D_begin_ns", "B_H2D_end_ns", "B_restore_publication_ns", "B_first_resumed_step_ns", "B_last_useful_step_ns"]])
        c.need(t.get("B_step_at_evict") == 1, "B was not held at the frozen complete step-1 checkpoint")
        c.need(integer(t.get("B_D2H_bytes"), 1) and t.get("B_D2H_bytes") == t.get("B_H2D_bytes"),
               "Whole-B positive bytes differ between directions")
        c.need(t.get("A_migration_bytes") == 0, "A migrated")
        if strategy == "local":
            c.need(t.get("A_stop_count") == 0, "Local strategy stopped A")
    for chain in chains:
        c.need(all(t[a] <= t[b] for a, b in zip(chain, chain[1:])), "Causal order violated: " + " <= ".join(chain))
    c.evidence.update(strategy=strategy, validated_chains=chains, raw_operation_binding_verified=False)
    return c.report()


def audit_denominator(plan, results):
    """Report all 18 planned cells; no imputation/replacement of missing results."""
    c = Check("Frozen 18-case denominator and complete three-strategy pair eligibility")
    c.need(isinstance(plan, list) and len(plan) == 18, "E5 plan must contain 18 cases")
    if not isinstance(plan, list) or not isinstance(results, list):
        c.errors.append("Plan/results must be lists")
        return c.report()
    expected = {(p, r, s) for p in ("steady", "burst") for r in (1, 2, 3) for s in ("wait", "global", "local")}
    def key(row):
        return row.get("pattern"), row.get("repeat"), row.get("strategy")
    keys = [key(row) for row in plan]
    c.need(len(keys) == len(set(keys)) and set(keys) == expected, "Frozen plan is not the complete 3x2x3 matrix")
    ids = [row.get("case_id") for row in plan]
    c.need(all(isinstance(x, str) and x for x in ids) and len(ids) == len(set(ids)), "Missing or duplicate plan case IDs")
    lookup = {}
    for row in results:
        cid = row.get("case_id")
        if not c.need(cid in ids and cid not in lookup, "Unplanned or repeated attempted case"):
            continue
        c.need(row.get("status") in ("PASS", "FAIL", "NOT_COVERED", "UNEXECUTED"), "Unknown case status")
        lookup[cid] = row
    rows, statuses, pairs = [], Counter(), []
    for item in plan:
        result = lookup.get(item["case_id"], {"status": "UNEXECUTED"})
        status = result.get("status")
        statuses[status] += 1
        rows.append(dict(case_id=item["case_id"], pattern=item["pattern"], repeat=item["repeat"],
                         strategy=item["strategy"], status=status))
    for pattern in ("steady", "burst"):
        for repeat in (1, 2, 3):
            members = [x for x in rows if x["pattern"] == pattern and x["repeat"] == repeat]
            qualified = len(members) == 3 and all(x["status"] == "PASS" for x in members)
            pairs.append(dict(pattern=pattern, repeat=repeat, strict_pair_eligible=qualified,
                              case_ids=[x["case_id"] for x in members]))
    c.evidence.update(planned=18, attempted=sum(statuses[k] for k in ("PASS", "FAIL", "NOT_COVERED")),
                      counts=dict(statuses), cases=rows, planned_triplets=6,
                      strict_eligible_triplets=sum(x["strict_pair_eligible"] for x in pairs), triplets=pairs,
                      cohort_complete=all(row["status"] == "PASS" for row in rows),
                      rule="No performance-sign or latency threshold selection")
    return c.report()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("budget", "denominator"))
    parser.add_argument("input", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    value = json.loads(args.input.read_text(encoding="utf-8-sig"))
    report = audit_budget(value) if args.mode == "budget" else audit_denominator(value["plan"], value["results"])
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({"status": report["status"], "scope": report["scope"], "complete_E5_acceptance": False}))
