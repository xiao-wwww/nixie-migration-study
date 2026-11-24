"""Read-only CPU audit of the fixed E4 continuation after its runner finishes.

Reads JSON, launch ledgers and small source scripts only. Never reads raw output
buffers, invokes WSL/CUDA, mutates experiment records, or substitutes for the
full independent numeric/protocol batch audit.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
from pathlib import Path, PurePosixPath
import re

ANCHORS = {
    "design": "19bde4febbde457e3718b042f8f24076a4561c8ad4f57be54be01c500634b031",
    "original_progress": "dd4d102a5dfb5048282d591a4b7b57263874970ee30d3f88799e5046721d8941",
    "continuation-01": "254d8ec23f156ed604237896d5aa7a0026e5b208fc25ff5054d25c8db99551b6",
    "continuation-02": "1597d9a082d5b704290f28d83ca1737509f6c93015adbc4d78cc2c7febae3406",
    "resume_e4_batch_v2.ps1": "4e4d13eda96b4eb57b2f9a42618927ae62dec5e3c8cd7a15fa3dd829ec08b409",
    "resume_e4_batch_v3.ps1": "361b9f4493d9da9e77352e2fea13410dae98c6972569c0a2e75d68f913b69d65",
}
INITIAL_INVALID_CONTROL = "b1024-memory-r2-control"
INITIAL_DEPENDENCIES = ["b1024-memory-r2-local", "b1024-memory-r2-global"]
SCENE_CODES = {
    "V2_SLOW_PREFLIGHT_ENTERED_FINAL_FAST_POLL_WINDOW",
    "V2_SLOW_RESOURCE_QUERY_OVERLAPS_FAST_DISPATCH_WINDOW",
    "V2_BOUNDED_REQUEST_OUTSIDE_20MS_COVERAGE",
    "TRANSFER_COMPLETED_AFTER_FIXED_OBSERVATION_WINDOW",
    "A_REQUESTS_INCOMPLETE_AT_FIXED_WINDOW",
}


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def argv_for_case(case, root_name, design, mount, guard, source_root):
    """Independent transcription of frozen run_e4_batch_v2.ps1 lines 101-106."""
    config = design["configuration"]
    batch = "e4-formal-01"
    calibration = design["calibration_batch"]
    args = ["wsl.exe", "-d", "Ubuntu-22.04", "-u", "biubiu", "--", "env", "PYTHONDONTWRITEBYTECODE=1",
            "/home/biubiu/nixie-test-venv/bin/python", "-B", mount + "/e4_case_v2.py",
            "--phase", "formal", "--mode", case["mode"], "--size-mib", str(case["size_mib"]),
            "--repeat", str(case["repeat"]), "--a-kind", case["a_kind"], "--root",
            "/home/biubiu/nixie-experiments/" + root_name, "--repo", source_root,
            "--build-manifest", mount + "/build-bounded-01/build-manifest.json", "--host-guard-dir", guard,
            "--shmem", config["shmem"], "--grid", str(config["grid"]), "--iterations", str(config["iterations"]),
            "--memory-passes", str(config["memory_passes"])]
    if case["mode"] != "control":
        args += ["--reference-root", "/home/biubiu/nixie-experiments/resume-" + batch + "-" + case["reference_case_id"]]
    args += ["--threads", str(config["threads"]), "--e3-gate", mount + "/e3-formal-01/independent-batch-audit.json",
             "--e3-manifest", mount + "/e3-formal-01/design.json", "--calibration-root",
             f'/home/biubiu/nixie-experiments/resume-{calibration}-b{case["size_mib"]}-{case["a_kind"]}-r1-{case["mode"]}',
             "--calibration-gate", f'{mount}/{calibration}/size-{case["size_mib"]}-calibration.json',
             "--calibration-manifest", f"{mount}/{calibration}/design.json"]
    return args


def assert_unique_rows(rows, expected_ids, require):
    ids = [r.get("case_id") for r in rows]
    require(ids == expected_ids and len(ids) == len(set(ids)), "ROW_ORDER_OR_DENOMINATOR_CHANGED")
    return {r["case_id"]: r for r in rows}


def canonical_row_timestamps(row):
    """Normalize only insignificant fractional trailing zeroes, without rounding.

Do not parse through datetime here: Python truncates a seventh fractional digit,
which could incorrectly hide a real 100 ns change in a .NET timestamp.
"""
    result = dict(row)
    for key in ("started_at", "finished_at"):
        value = result.get(key)
        if isinstance(value, str):
            match = re.fullmatch(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?([+-]\d{2}:\d{2}|Z)", value)
            if match:
                fraction = (match[2] or "").rstrip("0")
                result[key] = match[1] + ("." + fraction if fraction else "") + match[3]
    return result


def audit(batch_root):
    batch_root = Path(batch_root).resolve()
    base = batch_root.parent
    errors, missing, hashes = [], [], {}
    def require(value, code, detail=None):
        if not value:
            errors.append({"code": code, "detail": detail})
        return bool(value)
    def js(path):
        path = Path(path)
        hashes[str(path.relative_to(base)).replace("\\", "/")] = sha(path)
        return load(path)
    manifests = {}
    snapshots = {}
    for name, runner in (("continuation-01", "resume_e4_batch_v2.ps1"), ("continuation-02", "resume_e4_batch_v3.ps1")):
        folder = batch_root / name
        manifest = js(folder / "continuation-manifest.json")
        old_design = js(folder / "original-design.json")
        old_progress = js(folder / "original-progress.json")
        require(sha(folder / "continuation-manifest.json") == ANCHORS[name], "CONTINUATION_MANIFEST_CHANGED", name)
        require(sha(folder / "original-design.json") == manifest.get("original_design_sha256") == ANCHORS["design"], "ORIGINAL_DESIGN_SNAPSHOT_CHANGED", name)
        require(sha(folder / "original-progress.json") == manifest.get("original_progress_sha256") == ANCHORS["original_progress"], "ORIGINAL_PROGRESS_SNAPSHOT_CHANGED", name)
        require(sha(base / runner) == manifest.get("continuation_script_sha256") == ANCHORS[runner], "CONTINUATION_RUNNER_CHANGED", name)
        require(manifest.get("schema") == "e4-formal-continuation-v1" and manifest.get("batch") == batch_root.name
                and manifest.get("continuation") == name and manifest.get("original_denominator") == 135, "CONTINUATION_IDENTITY_INVALID", name)
        require(set(manifest.get("allowed_scene_missing_codes", [])) == SCENE_CODES, "CONTINUATION_SCOPE_CHANGED", name)
        manifests[name], snapshots[name] = manifest, (old_design, old_progress)
    require((batch_root / "continuation-01/original-design.json").read_bytes() == (batch_root / "continuation-02/original-design.json").read_bytes(), "TWO_DESIGN_SNAPSHOTS_NOT_BYTE_IDENTICAL")
    require((batch_root / "continuation-01/original-progress.json").read_bytes() == (batch_root / "continuation-02/original-progress.json").read_bytes(), "TWO_PROGRESS_SNAPSHOTS_NOT_BYTE_IDENTICAL")
    original_runner = (base / "resume_e4_batch_v2.ps1").read_text()
    current_runner = (base / "resume_e4_batch_v3.ps1").read_text()
    require(original_runner.replace("[System.IO.File]::Replace($temporary,$progressPath,$null)",
                                    "[System.IO.File]::Move($temporary,$progressPath,$true)") == current_runner,
            "V3_DIFF_IS_NOT_ONLY_CHECKPOINT_FILE_MOVE")
    error01 = (batch_root / "continuation-01/continuation-error.txt").read_text()
    require("Replace" in error01 and "path is empty" in error01, "CONTINUATION01_FAILURE_DIFFERS")
    require(not (batch_root / "continuation-01/progress.json").exists(), "CONTINUATION01_HAS_UNEXPECTED_COMPLETED_CHECKPOINT")
    first, second = manifests["continuation-01"], manifests["continuation-02"]
    ignored = {"created_at", "continuation", "continuation_script_sha256"}
    require({k: v for k, v in first.items() if k not in ignored} == {k: v for k, v in second.items() if k not in ignored},
            "CONTINUATION01_AND02_PLANS_OR_ORIGINAL_RECEIPTS_DIFFER")
    design, progress = js(batch_root / "design.json"), js(batch_root / "progress.json")
    require(sha(batch_root / "design.json") == ANCHORS["design"], "ORIGINAL_FORMAL_DESIGN_CHANGED")
    require(progress.get("continuation_manifest") == "continuation-02/continuation-manifest.json"
            and progress.get("continuation_manifest_sha256") == sha(batch_root / "continuation-02/continuation-manifest.json"),
            "CURRENT_MANIFEST_HASH_RECEIPT_INVALID")
    require((batch_root / "progress.json").read_bytes() == (batch_root / "continuation-02/progress.json").read_bytes(), "FINAL_CHECKPOINT_COPIES_DIFFER")
    require(progress.get("phase") == "formal" and progress.get("planned") == 135
            and design.get("planned_runs") == 135, "FORMAL_DENOMINATOR_CHANGED")
    cases = design["cases"]
    case_ids = [c["case_id"] for c in cases]
    require(len(cases) == 135 and len(set(case_ids)) == 135, "FORMAL_CASES_NOT_UNIQUE_135")
    old_progress = snapshots["continuation-02"][1]
    old_rows = assert_unique_rows(old_progress["rows"], case_ids, require)
    rows = assert_unique_rows(progress["rows"], case_ids, require)
    initial_ids = [i for i in case_ids if "started_at" in old_rows[i]]
    pending_ids = [i for i in case_ids if i not in initial_ids]
    executable_ids = [i for i in pending_ids if i not in INITIAL_DEPENDENCIES]
    require(len(initial_ids) == 100 and len(pending_ids) == 35 and len(executable_ids) == 33, "ORIGINAL_CONTINUATION_COUNTS_CHANGED")
    require(second["existing_attempted_ids"] == initial_ids and second["remaining_ids_in_original_order"] == pending_ids
            and second["invalid_reference_ids_at_start"] == INITIAL_DEPENDENCIES
            and second["initially_executable_remaining_ids"] == executable_ids, "FROZEN_CONTINUATION_CANDIDATE_ORDER_CHANGED")
    require(Counter(old_rows[i]["status"] for i in initial_ids) == {"PASS": 99, "NOT_COVERED": 1}, "ORIGINAL_STOP_COUNTS_CHANGED")
    failed_checkpoint = batch_root / "continuation-01.progress.tmp"
    require(failed_checkpoint.is_file(), "CONTINUATION01_FAILED_CHECKPOINT_MISSING")
    if failed_checkpoint.is_file():
        preview = js(failed_checkpoint)
        require(preview.get("continuation_manifest_sha256") == ANCHORS["continuation-01"]
                and preview.get("attempted") == 100
                and all("continuation" not in row for row in preview.get("rows", [])), "CONTINUATION01_HAS_NEW_ATTEMPT_RECORD")
    timestamp_serialization_changes = []
    for i in initial_ids:
        semantic_equal = canonical_row_timestamps(rows[i]) == canonical_row_timestamps(old_rows[i])
        require(semantic_equal, "ORIGINAL_ATTEMPTED_ROW_SEMANTICS_CHANGED", i)
        if semantic_equal and rows[i] != old_rows[i]:
            timestamp_serialization_changes.append({"case_id": i,
                "fields": {key: {"original": old_rows[i].get(key), "current": rows[i].get(key)}
                           for key in ("started_at", "finished_at") if old_rows[i].get(key) != rows[i].get(key)}})
    require(design["frozen_files"] == second["original_frozen_files"] == first["original_frozen_files"], "FROZEN_INPUT_DECLARATION_CHANGED")
    for name, expected in design["frozen_files"].items():
        require(sha(base / name) == expected, "ORIGINAL_FROZEN_FILE_CHANGED", name)
        hashes[name] = expected
    build = load(base / "build-bounded-01/build-manifest.json")
    mount = str(PurePosixPath(old_rows[initial_ids[0]]["argv"][10]).parent)
    guard = second["original_host_guard"]
    require(first["original_host_guard"] == guard and design["calibration_batch"] == second["calibration_batch"] == "e4-calibration-02", "ORIGINAL_GUARD_OR_CALIBRATION_CHANGED")
    initial_receipts = {r["case_id"]: r for r in second["existing_completed_evidence"]}
    require(set(initial_receipts) == set(initial_ids), "ORIGINAL_EVIDENCE_RECEIPT_DENOMINATOR_CHANGED")
    actual_new_ids, skipped, receipts = [], [], []
    last_finished = None
    for case in cases:
        i, row = case["case_id"], rows[case["case_id"]]
        require(re.fullmatch(r"b(16|256|1024)-(compute|memory|intermittent)-r[1-5]-(control|global|local)", i) is not None,
                "CASE_ID_INVALID", i)
        root_name = "resume-" + batch_root.name + "-" + i
        require(row.get("root_name") == root_name and case["root"] == "../" + root_name, "CASE_ROOT_IDENTITY_CHANGED", i)
        root = base / root_name
        if "started_at" not in row:
            require(not root.exists() and not (batch_root / (i + ".log")).exists(), "UNATTEMPTED_CASE_HAS_ROOT_OR_LAUNCH_LOG", i)
            require(not any(k in row for k in ("argv", "exit_code", "finished_at", "completion_sha256")), "UNATTEMPTED_CASE_HAS_EXECUTION_FIELDS", i)
            if row.get("eligibility") == "INVALID_REFERENCE":
                ref = case.get("reference_case_id")
                require(row["status"] == "UNEXECUTED" and ref in rows and rows[ref]["status"] == "NOT_COVERED"
                        and row.get("invalid_reference_case_id") == ref, "SKIPPED_REFERENCE_NOT_INVALID", i)
                skipped.append(i)
            elif row["status"] == "UNEXECUTED":
                missing.append({"code": "ELIGIBLE_CANDIDATE_NOT_EXECUTED", "detail": i})
            else:
                require(row["status"] == "FAIL_NOT_RUN_HOST_RESOURCE", "UNSTARTED_CASE_OUTCOME_INVALID", i)
            continue
        require(row.get("status") != "RUNNING" and "finished_at" in row, "CONTINUATION_STILL_RUNNING", i)
        if i not in initial_ids:
            actual_new_ids.append(i)
            require(row.get("continuation") == "continuation-02", "NEW_CASE_BELONGS_TO_OTHER_CONTINUATION", i)
            require(i in executable_ids, "ORIGINAL_OR_DEPENDENT_CASE_RERUN", i)
        else:
            require("continuation" not in row, "OLD_CASE_RELABELLED_AS_NEW", i)
        expected_argv = argv_for_case(case, root_name, design, mount, guard, build["source_root"])
        require(row.get("argv") == expected_argv, "ACTUAL_ARGV_DIFFERS_FROM_ORIGINAL_CONSTRUCTION", i)
        started, finished = datetime.fromisoformat(row["started_at"]), datetime.fromisoformat(row["finished_at"])
        require(started <= finished and (last_finished is None or last_finished <= started), "CASE_LAUNCH_ORDER_OR_SERIALIZATION_CHANGED", i)
        last_finished = finished
        completion, validation, case_design = js(root / "completion.json"), js(root / "validation.json"), js(root / "design.json")
        require(validation.get("case_id") == root_name, "CASE_VALIDATION_ROOT_NAME_DIFFERS", i)
        require(sha(root / "completion.json") == row.get("completion_sha256"), "ROW_COMPLETION_HASH_CHANGED", i)
        if i in initial_receipts:
            prior = initial_receipts[i]
            for name, key in (("completion.json", "completion_sha256"), ("validation.json", "validation_sha256"), ("design.json", "design_sha256")):
                require(sha(root / name) == prior[key], "ORIGINAL_COMPLETED_EVIDENCE_CHANGED", {"case_id": i, "file": name})
        for key in ("phase", "mode", "size_mib", "repeat", "seed"):
            require(validation.get(key) == case[key] and case_design.get(key) == case[key], "CASE_COMPLETION_IDENTITY_DIFFERS", {"case_id": i, "field": key})
        require(validation.get("a_kind") == case["a_kind"] == case_design["A"]["kind"], "CASE_A_WORKLOAD_DIFFERS", i)
        require(completion.get("status") == completion.get("workload_status") == completion.get("resource_status") == "PASS"
                and completion.get("exit_codes") == {"A": 0, "B": 0} and row.get("exit_code") == 0, "CASE_EXECUTION_NOT_CLEAN", i)
        cleanup = completion.get("cleanup", {})
        require(cleanup.get("status") == "PASS" and cleanup.get("remaining_daemons") == [] and cleanup.get("shm_name_exists") is False,
                "CASE_CLEANUP_INVALID", i)
        require(validation.get("status") == completion.get("validation_status") == row["status"]
                and validation.get("status") in ("PASS", "NOT_COVERED") and validation.get("errors") == [], "CASE_VALIDATION_STATUS_DIFFERS_OR_HARD_FAIL", i)
        missing_codes = {m["code"] for m in validation.get("missing", [])}
        require((row["status"] == "PASS" and not missing_codes) or (row["status"] == "NOT_COVERED" and missing_codes and missing_codes <= SCENE_CODES),
                "UNCLASSIFIED_FAILURE_WAS_TREATED_AS_SCENE", i)
        for label, name in (("controller", "e4_case_v2.py"), ("worker", "e4_worker.py"), ("checker", "e4_independent_checker_v2.py")):
            require(case_design["script_sha256"][label] == design["frozen_files"][name], "CASE_FROZEN_SCRIPT_CHANGED", {"case_id": i, "script": name})
        require(case_design.get("host_guard_directory") == guard and case_design.get("build_manifest_sha256") == design["frozen_files"]["build-bounded-01/build-manifest.json"]
                and case_design.get("source_manifest_sha256") == design["frozen_files"]["core-bounded-source-review/source-manifest.json"], "CASE_BUILD_OR_GUARD_CHANGED", i)
        ready = load(root / "ready-identities.json")
        for role in ("A", "B"):
            worker = load(root / role / "result.json")
            require(worker.get("pid") == ready[role]["pid"] and worker.get("starttime_ticks") == ready[role]["starttime_ticks"]
                    and worker.get("seed") == case["seed"] and worker.get("status") == "PASS"
                    and completion.get("workers", {}).get(role) == worker and ready[role].get("session_id") == case_design.get("session_id"),
                    "WORKER_RESULT_NOT_BOUND_TO_CASE_IDENTITY", {"case_id": i, "role": role})
        launches = [json.loads(line) for line in (root / "launch-commands.jsonl").read_text().splitlines() if line.strip()]
        require(len(launches) == 2 and {l.get("role") for l in launches} == {"A", "B"}, "WORKER_LAUNCH_DENOMINATOR_INVALID", i)
        for launch in launches:
            argv = launch["argv"]
            for flag, wanted in (("--root", "/home/biubiu/nixie-experiments/" + root_name), ("--role", launch["role"]), ("--size-mib", str(case["size_mib"])), ("--seed", str(case["seed"]))):
                require(argv.count(flag) == 1 and argv[argv.index(flag) + 1] == wanted, "WORKER_ARGV_NOT_BOUND_TO_CASE", {"case_id": i, "flag": flag})
            require(argv[0] == build["source_root"] + "/target/release/nixie" and mount + "/e4_worker.py" in argv, "WORKER_EXECUTABLE_CHANGED", i)
        receipts.append({"case_id": i, "status": row["status"], "origin": "original" if i in initial_ids else "continuation-02",
                         "completion_sha256": sha(root / "completion.json"), "validation_sha256": sha(root / "validation.json"),
                         "argv_matches_original": row.get("argv") == expected_argv})
    require(all(i in skipped for i in INITIAL_DEPENDENCIES), "INITIAL_INVALID_CONTROL_DEPENDENCIES_EXECUTED_OR_NOT_MARKED")
    require(actual_new_ids == [i for i in executable_ids if i in actual_new_ids] and len(actual_new_ids) == len(set(actual_new_ids)),
            "NEW_CASES_REORDERED_OR_REPEATED")
    expected_roots = {rows[i]["root_name"] for i in case_ids if "started_at" in rows[i]}
    actual_roots = {p.name for p in base.glob("resume-" + batch_root.name + "-*") if p.is_dir()}
    require(actual_roots == expected_roots, "UNPLANNED_OR_MISSING_FORMAL_RUN_ROOT", {"extra": sorted(actual_roots - expected_roots), "missing": sorted(expected_roots - actual_roots)})
    for name, expected in (("attempted", sum("started_at" in r for r in rows.values())), ("passed", sum(r["status"] == "PASS" for r in rows.values())),
                           ("not_covered", sum(r["status"] == "NOT_COVERED" for r in rows.values())),
                           ("failed", sum(r["status"].startswith("FAIL") for r in rows.values())),
                           ("unexecuted", sum(r["status"] == "UNEXECUTED" for r in rows.values()))):
        require(progress.get(name) == expected, "FINAL_PROGRESS_COUNTER_MISMATCH", name)
    return {"schema": "nixie-e4-continuation-independent-audit-v2", "status": "FAIL" if errors else "INCOMPLETE" if missing else "PASS",
            "errors": errors, "missing": missing, "original_case_denominator": 135, "original_triplet_denominator": 45,
            "original_attempted_rows_preserved": len(initial_ids), "initial_candidate_count": len(executable_ids),
            "timestamp_serialization_only_changes": timestamp_serialization_changes,
            "timestamp_comparison": "Only insignificant trailing fractional zeroes in started_at/finished_at are normalized; all significant decimal digits, timezone text and every other field remain exact.",
            "new_attempted_ids": actual_new_ids, "invalid_reference_skipped_ids": skipped,
            "final_outcome_counts": dict(Counter(r["status"] for r in rows.values())), "case_receipts": receipts,
            "input_sha256": hashes, "auditor_sha256": sha(__file__),
            "scope": "Continuation provenance and small metadata only; no re-evaluation of raw numerical outputs or protocol traces.",
            "interpretation": "PASS certifies preserved continuation provenance; it does not turn the partially covered E4 matrix into a full PASS."}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise SystemExit("Refusing to overwrite an existing audit")
    result = audit(args.batch)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: result[k] for k in ("status", "errors", "missing", "final_outcome_counts")}))
