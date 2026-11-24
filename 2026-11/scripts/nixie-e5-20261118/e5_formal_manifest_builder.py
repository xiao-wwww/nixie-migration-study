"""Build an unexecutable E5 formal-plan draft; never select science or launch work.

Only the 18 identities/order, workload totals and seeds are assigned. Final input
paths, hashes, budgets and timing remain null. A later reviewed implementation
must resolve these fields and the independent formal budget/scene adapter.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path


STRATEGIES = ("wait", "global", "local")
TRIPLETS = ((1, "steady"), (2, "burst"), (3, "steady"),
            (1, "burst"), (2, "steady"), (3, "burst"))
ORDER = {
    (1, "steady"): ("wait", "global", "local"),
    (2, "steady"): ("global", "local", "wait"),
    (3, "steady"): ("local", "wait", "global"),
    (1, "burst"): ("local", "global", "wait"),
    (2, "burst"): ("global", "wait", "local"),
    (3, "burst"): ("wait", "local", "global"),
}
COMPONENTS = (
    "formal_controller", "worker", "native_checker", "role_checker",
    "whole_case_checker", "protocol_checker", "startup_checker",
    "budget_analyzer", "formal_budget_adapter", "formal_scene_adapter",
    "core_source_manifest", "core_build_manifest", "nixie_binary",
    "sidecar_library", "cuda_forward_library_manifest",
)
GATES = ("cpu_preload", "correctness_pilot", "protocol_pilot",
         "managed_budget", "startup_order", "resource_feasibility")


def blank_binding() -> dict:
    return {"path": None, "sha256": None}


def reference_id(role: str, repeat: int, arrival: str) -> str:
    return f"{role}-r{repeat}" + (f"-{arrival}" if role == "A" else "")


def build_draft() -> dict:
    refs = {}
    for repeat in range(1, 4):
        for role, patterns in (("A", ("steady", "burst")),
                               ("B", (None,)), ("C", (None,))):
            for arrival in patterns:
                rid = reference_id(role, repeat, arrival)
                refs[rid] = {
                    "role": role, "repeat": repeat, "arrival": arrival,
                    "seed": 119 + repeat if role == "C" else 19 + repeat,
                    "root": None, "approval": blank_binding(),
                    "raw_inputs_approval_required": True,
                }
    cases = []
    for triplet_ordinal, (repeat, arrival) in enumerate(TRIPLETS, 1):
        tid = f"r{repeat}-{arrival}"
        for strategy_position, strategy in enumerate(ORDER[(repeat, arrival)], 1):
            cases.append({
                "case_id": f"e5-formal-{tid}-{strategy}",
                "ordinal": len(cases) + 1,
                "triplet_id": tid, "triplet_ordinal": triplet_ordinal,
                "strategy_position": strategy_position,
                "repeat": repeat, "arrival": arrival, "strategy": strategy,
                "root": None,
                "seeds": {"A": 19 + repeat, "B": 19 + repeat, "C": 119 + repeat},
                "profile_id": arrival, "profile_sha256": None,
                "input_freeze_sha256": None,
                "input_freeze_binding": "external_execution_receipt",
                "reference_audits": {
                    role: {"reference_id": reference_id(role, repeat, arrival),
                           "root": None, "sha256": None} for role in ("A", "B", "C")
                },
            })
    return {
        "schema": "e5-formal-batch-v1", "phase": "formal",
        "status": "DRAFT_UNSET_SCIENCE", "formal_launch_authorized": False,
        "formal_eligible": False, "planned_cases": 18, "formal_cases_completed": 0,
        "builder": {"file": Path(__file__).name,
                    "sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()},
        "order_policy": {
            "name": "deterministic_balanced_triplets_v1", "randomized": False,
            "triplet_order": [f"r{r}-{p}" for r, p in TRIPLETS],
            "strategy_position_count_each": 2,
            "limitations": "Deterministic order balances strategy positions, not all temporal or carryover effects.",
        },
        "fixed_workload": {"A_requests": 48, "A_tokens_per_request": 16,
                           "B_total_steps": 64, "C_total_steps": 64,
                           "A_B_seeds": [20, 21, 22], "C_seeds": [120, 121, 122]},
        "scientific_parameters_unset": {
            "training_width": None, "batch_size": None, "B_pre_epoch_steps": None,
            "B_post_release_steps": None, "evaluation_samples": None,
            "managed_budget_bytes": None, "role_quota_bytes": None,
            "shmem_bytes": None, "capacity_margin_bytes": None,
            "steady_arrival_interval_ns": None, "burst_requests": None,
            "burst_interval_ns": None, "c_arrival_offset_ns": None,
            "restore_release_policy": None, "formal_pending_scene_policy": None,
        },
        "measurement_policy": {
            "cohort": "correctness_instrumented_v1",
            "service_completion_includes_full_output_collection": True,
            "A_raw_logits_and_output_verification_spans_retained": True,
            "B_checkpoint_and_C_validation_timing_retained": True,
            "C_release_requires_exit0_registry_drain_and_numerical_PASS": True,
            "C_arrival_fixed_before_batch_no_adaptive_shift": True,
            "migration_B_restore_gate": "Global/local both require C validation, actual exit0 and registry drain before restoring B. Wait runs B to completion before admitting C and has no B migration/restore.",
            "extra_restore_delay_selected": False,
            "pending_absence_is_scene_missing_not_zero_delay_or_protocol_success": True,
            "pure_uninstrumented_service_performance_claim": False,
            "lifecycle_constraint": "Current frozen worker B=1 pre-epoch +63 post-release, C=64 after arrival. Final profile must explicitly agree; this draft selects no replacement worker/lifecycle.",
        },
        "external_bindings": {
            "components": {name: blank_binding() for name in COMPONENTS},
            "profiles": {arrival: blank_binding() for arrival in ("steady", "burst")},
            "gates": {name: {**blank_binding(), "status_required": "PASS",
                              "approval_scope": None} for name in GATES},
            "native_references": refs,
            "selection_rules": [
                "Every binding must have an explicit path and raw-byte SHA256 before a later final freeze.",
                "No directory search, newest-file selection, inherited approval or implicit candidate-profile reuse.",
                "Native approval must bind matching role/seed and A arrival, and all approved raw inputs must rehash.",
                "All gates must bind final controller/worker/profile/source/build identities or declare an independently reviewed equivalent scope.",
                "Calibration safety PASS does not establish pressure, budget feasibility or formal eligibility.",
            ],
        },
        "provenance_dag": {
            "planned_manifest": "Fixed18 identities/order/roots/profiles/prerequisites; does not hash future case freezes.",
            "case_input_freeze": "Created after final planned manifest; contains formal_manifest_sha256 and exact case inputs.",
            "execution_ledger": "Append-only external receipt binds manifest SHA, case freeze SHA, unique attempt/root and result or unexecuted reason.",
            "input_freeze_sha256_in_planned_case": "null by design; recorded only in external execution receipt to prevent a hash cycle.",
        },
        "outcome_policy": {
            "denominator": 18, "replacements_allowed": False, "automatic_retries_allowed": False,
            "adaptive_parameters_allowed": False, "attempted_results_immutable": True,
            "join_rule": "Left-join execution ledger to every original planned case; missing receipts remain UNEXECUTED.",
            "unique_attempt_per_case": True,
            "hard_failure_action": "Stop on execution, numerical, protocol, resource, ownership, cleanup failure, or unknown classification.",
            "scene_missing_action": "Retain NOT_COVERED; no replacement or arrival adjustment. Continue only under a pre-frozen scene classification rule.",
            "successful_subset": "Report exact eligible paired triplets plus all18 outcomes; never select by measured benefit or excuse a hard failure.",
        },
        "unresolved_gates": [
            "FINAL_SCIENTIFIC_PROFILE_AND_ACTUAL_MANAGED_BUDGET_NOT_SELECTED",
            "FORMAL_CONTROLLER_WITH_EXACT_PATTERN_REFERENCE_MAPPING_NOT_FROZEN",
            "FORMAL_RAW_BUDGET_ADAPTER_NOT_YET_FROZEN",
            "FORMAL_SCENE_POLICY_NOT_FROZEN",
            "FINAL_CPU_PRELOAD_PILOT_STARTUP_RESOURCE_AND_NATIVE_HASH_BINDINGS_REQUIRED",
            "FORMAL_18_CASE_ROOTS_AND_EXTERNAL_LAUNCH_FREEZE_NOT_ASSIGNED",
        ],
        "cases": cases,
    }


def validate_draft(draft: dict) -> None:
    """Reject accidental promotion, dropped cells, bad references or filled science."""
    if draft["status"] != "DRAFT_UNSET_SCIENCE" or draft["formal_launch_authorized"] is not False:
        raise ValueError("This builder cannot authorize a formal run")
    if draft["formal_eligible"] is not False or draft["formal_cases_completed"] != 0:
        raise ValueError("Draft cannot claim formal eligibility/completion")
    if any(value is not None for value in draft["scientific_parameters_unset"].values()):
        raise ValueError("Scientific parameters must remain unset in this draft")
    expected = build_draft()
    if draft["planned_cases"] != 18 or draft["outcome_policy"]["denominator"] != 18:
        raise ValueError("The original denominator is 18")
    if draft["cases"] != expected["cases"]:
        raise ValueError("Case identities/order/seeds/references or unbound inputs changed")
    if draft["external_bindings"] != expected["external_bindings"]:
        raise ValueError("This draft builder cannot resolve final bindings")
    cases = draft["cases"]
    if len({case["case_id"] for case in cases}) != 18:
        raise ValueError("Case IDs must be unique")
    counts = Counter((case["strategy"], case["strategy_position"]) for case in cases)
    if any(counts[(strategy, position)] != 2
           for strategy in STRATEGIES for position in (1, 2, 3)):
        raise ValueError("Strategy positions are not balanced")
    if len(draft["external_bindings"]["native_references"]) != 12:
        raise ValueError("Need six pattern-specific A and three each B/C references")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True,
                        help="New draft JSON path; existing files are never overwritten")
    args = parser.parse_args()
    draft = build_draft()
    validate_draft(draft)
    with args.output.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(draft, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
    print(json.dumps({"status": draft["status"], "planned_cases": 18,
                      "formal_launch_authorized": False, "output": str(args.output)}))


if __name__ == "__main__":
    main()
