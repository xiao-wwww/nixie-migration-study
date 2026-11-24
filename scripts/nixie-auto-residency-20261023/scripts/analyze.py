#!/usr/bin/env python3
"""Aggregate measured Nixie evidence using only Python's standard library.

This command never runs workloads or changes existing run files. Blank CSV
values mean unavailable/unverified. Root-level gate conclusions are out of scope.
"""
import argparse
import collections
import csv
import json
import math
from pathlib import Path
import re
import statistics
import time


def read_json(path, issues):
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(value, dict):
            issues.append(str(path) + ": expected a JSON object")
            return {}
        return value
    except (OSError, ValueError) as error:
        issues.append(str(path) + ": " + str(error))
        return {}


def json_lines(path, issues):
    if not path.exists():
        return
    try:
        with path.open(encoding="utf-8-sig", errors="replace") as stream:
            for number, text in enumerate(stream, 1):
                if not text.lstrip().startswith("{"):
                    continue
                try:
                    value = json.loads(text)
                    if isinstance(value, dict):
                        yield value
                except ValueError as error:
                    issues.append(f"{path}:{number}: {error}")
    except OSError as error:
        issues.append(str(path) + ": " + str(error))


def number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def maximum(values):
    present = [number(value) for value in values if number(value) is not None]
    return max(present) if present else None


def minimum(values):
    present = [number(value) for value in values if number(value) is not None]
    return min(present) if present else None


def median(values):
    present = [number(value) for value in values if number(value) is not None]
    return statistics.median(present) if present else None


def divided(numerator, denominator):
    return numerator / denominator if number(numerator) is not None and number(denominator) is not None and denominator > 0 else None


def compact(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def write_csv(path, rows, minimum_fields):
    fields = list(minimum_fields)
    for row in rows:
        for key in row:
            if key not in fields:
                fields.append(key)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def cap_details(config, gpu_total_bytes=None):
    value = config.get("budget")
    if number(config.get("per_process_cap_bytes")) is not None:
        return config["per_process_cap_bytes"], "explicit_per_process_cap_bytes"
    if isinstance(value, str):
        # g is the global-default selector, not a GiB unit. Nixie still applies
        # this limit to each process rather than a global residency budget.
        match = re.fullmatch(r"g:([\d.]+)([bkmgt](?:i?b)?)?", value.lower())
        if match:
            amount, suffix = match.groups()
            try:
                amount = float(amount)
            except ValueError:
                return None, "invalid_configured_cap"
            if not math.isfinite(amount) or amount <= 0:
                return None, "invalid_configured_cap"
            if suffix:
                return round(amount * 1024 ** "bkmgt".index(suffix[0])), "explicit_size_suffix_binary_bytes"
            if amount <= 1 and number(gpu_total_bytes) is not None and gpu_total_bytes > 0:
                return math.floor((gpu_total_bytes / 1024 ** 2) * amount) * 1024 ** 2, "fraction_of_observed_nvml_total_rounded_down_to_whole_MiB"
            return None, "fractional_cap_requires_observed_consistent_nvml_total" if amount <= 1 else "unsupported_unitless_cap"
    return None, "unsupported_or_missing_cap_configuration"


def cap_bytes(config, gpu_total_bytes=None):
    return cap_details(config, gpu_total_bytes)[0]


def class_of(metadata):
    daemon = metadata.get("daemon") or {}
    if daemon.get("residency_budget_mib") or metadata.get("experiment_mode") == "AUTOMATIC_RESIDENCY_BUDGET_PROTOTYPE":
        return "automatic_residency_budget_prototype"
    if daemon.get("diagnostic_eviction") or metadata.get("diagnostic_eviction") or metadata.get("experiment_mode") == "DIAGNOSTIC_FORCED_ENABLED":
        return "diagnostic_forced_eviction"
    if daemon.get("event_trace") or metadata.get("event_trace"):
        return "instrumented_standard_policy"
    return "baseline_no_diagnostic"


def workload_records(folder, issues):
    by_task = collections.defaultdict(list)
    for path in sorted(set(folder.glob("task*.log")) | set(folder.glob("task*.jsonl"))):
        for record in json_lines(path, issues):
            task = record.get("task")
            if task is not None:
                by_task[str(task)].append(record)
    for records in by_task.values():
        records.sort(key=lambda record: record.get("monotonic_ns") or 0)
    return by_task


def task_row(task, records, result, exit_code, run_common):
    integrity = [record for record in records if record.get("event_type") == "integrity"]
    final_checks = [record for record in integrity if record.get("phase") == "final"]
    errors = [record.get("error") for record in records if record.get("event_type") == "error"]
    final = next((record for record in reversed(records) if record.get("event_type") == "complete"), result or {})
    run_end = next((record for record in reversed(records) if record.get("event_type") == "run_end"), {})
    run_start = next((record for record in records if record.get("event_type") == "run_start"), {})
    check_success = all(record.get("success") is True for record in final_checks) if final_checks else None
    if any(record.get("success") is False for record in integrity):
        check_success = False
    task_success = exit_code == 0 and final.get("success") is True and check_success is True
    task_status = "PASS" if task_success else "FAIL" if (exit_code is not None and exit_code != 0) or errors or final.get("success") is False or check_success is False else "UNVERIFIED"
    delta = None
    if number(run_end.get("monotonic_ns")) is not None and number(run_start.get("monotonic_ns")) is not None:
        delta = run_end["monotonic_ns"] - run_start["monotonic_ns"]
        if delta < 0:
            delta = None
    return {**run_common, "task": task, "pid": final.get("pid", next((record.get("pid") for record in records if record.get("pid")), None)),
            "task_status_assessed": task_status, "exit_code": exit_code,
            "logical_wss_bytes": maximum(record.get("logical_wss_bytes") for record in records) or final.get("logical_wss_bytes"),
            "memory_allocated_max_bytes": maximum(record.get("memory_allocated") for record in records),
            "memory_reserved_max_bytes": maximum(record.get("memory_reserved") for record in records),
            "iterations": final.get("iterations", run_end.get("iterations")), "updates": final.get("updates", run_end.get("updates")),
            "integrity_checks": len(integrity), "final_integrity_success": check_success,
            "complete_success": final.get("success"), "expected_matrix_value": final.get("expected"),
            "checksum_final": final.get("checksum"),
            "recorded_compute_elapsed_ns": run_end.get("compute_elapsed_ns"),
            "monotonic_run_start_to_end_ns": delta,
            "recorded_total_elapsed_ns": final.get("total_elapsed_ns"),
            "recorded_throughput_iterations_s": run_end.get("throughput_iterations_s"),
            "throughput_semantics": "application loop iterations including checks/synchronization/configured polling; not GPU kernel throughput",
            "workload_errors": compact(errors), "workload_record_count": len(records)}


def flattened_event(event):
    record = (event.get("evidence") or {}).get("record")
    return {**record, **{key: value for key, value in event.items() if value is not None}} if isinstance(record, dict) else event


def migration_records(folder, events, issues):
    found = []
    for event in events:
        normalized = flattened_event(event)
        name = str(normalized.get("event_type", ""))
        if name.endswith("migration_start") or name.endswith("migration_end"):
            found.append(normalized)
    # Fallback for a structured log whose parser version does not yet normalize it.
    if not found:
        for path in (folder / "daemon.trace.log", folder / "daemon.stdout.log"):
            if not path.exists():
                continue
            with path.open(encoding="utf-8-sig", errors="replace") as stream:
                for line_number, line in enumerate(stream, 1):
                    if "NIXIE_EVENT " not in line:
                        continue
                    try:
                        record = json.loads(line.split("NIXIE_EVENT ", 1)[1].strip())
                        if record.get("event_type") in ("migration_start", "migration_end"):
                            record["evidence"] = {"file": path.name, "line": line_number}
                            found.append(record)
                    except ValueError as error:
                        issues.append(f"{path}:{line_number}: {error}")
    unique = {}
    for event in found:
        key = tuple(event.get(name) for name in ("event_type", "monotonic_ns", "timestamp_ns", "pid", "allocation_id", "source", "destination", "migration_id", "transfer_id", "event_id"))
        unique[key] = event
    return sorted(unique.values(), key=lambda event: (event.get("monotonic_ns") is None, event.get("monotonic_ns") or event.get("timestamp_ns") or 0))


def migrations_for_run(folder, metadata, events, issues):
    starts = collections.defaultdict(collections.deque)
    metrics = []
    rejected = collections.Counter()
    for event in migration_records(folder, events, issues):
        event_type = str(event.get("event_type", ""))
        explicit_id = event.get("migration_id", event.get("transfer_id", event.get("event_id")))
        identity = (explicit_id, event.get("pid"), event.get("device"), event.get("allocation_id"), event.get("source"), event.get("destination"))
        if event_type.endswith("migration_start"):
            starts[identity].append(event)
            continue
        start = None
        pairing_method = None
        if len(starts[identity]) == 1:
            start = starts[identity].popleft()
            pairing_method = "exact_identity_and_direction"
        elif len(starts[identity]) > 1:
            rejected["ambiguous_exact_pending_starts"] += 1
            continue
        elif all(value is not None for value in identity[1:5]):
            # A backend may fall back from intended HostMem to Storage. Pair a
            # changed destination only when the remaining allocation identity
            # has exactly one pending start; never guess among candidates.
            candidates = [(key, queue) for key, queue in starts.items()
                          if key[:5] == identity[:5] and queue]
            if sum(len(queue) for key, queue in candidates) == 1:
                start = candidates[0][1].popleft()
                pairing_method = "unique_pending_same_pid_device_allocation_source"
            elif candidates:
                rejected["ambiguous_destination_fallback_starts"] += 1
                continue
        if event.get("success") is not True or number(event.get("bytes")) is None or event["bytes"] <= 0:
            rejected["failed_or_no_positive_actual_bytes"] += 1
            continue
        if start is None:
            rejected["unmatched_successful_end"] += 1
            continue
        start_mono, end_mono = number(start.get("monotonic_ns")), number(event.get("monotonic_ns"))
        duration = end_mono - start_mono if start_mono is not None and end_mono is not None and end_mono >= start_mono else None
        duration_source = "paired_CLOCK_MONOTONIC" if duration is not None else None
        if duration is None and number(event.get("duration_ns")) is not None and event["duration_ns"] >= 0:
            duration = event["duration_ns"]
            duration_source = "structured_reported_duration_ns"
        if duration is None or not event.get("source") or not event.get("destination"):
            rejected["missing_duration_or_direction"] += 1
            continue
        metrics.append({"run_id": metadata.get("run_id", folder.name), "run_class": class_of(metadata),
            "backend": metadata.get("backend"), "config_id": (metadata.get("daemon") or {}).get("config_id"),
            "pid": event.get("pid"), "device": event.get("device"), "allocation_id": event.get("allocation_id"),
            "migration_id": explicit_id, "source": event["source"], "destination": event["destination"],
            "intended_destination": start.get("destination"), "actual_destination": event["destination"],
            "destination_changed": start.get("destination") != event["destination"],
            "pairing_method": pairing_method,
            "actual_bytes": event["bytes"], "duration_ns": duration, "duration_source": duration_source,
            "start_monotonic_ns": start_mono, "end_monotonic_ns": end_mono,
            "start_timestamp_ns": start.get("timestamp_ns"), "end_timestamp_ns": event.get("timestamp_ns"),
            "reported_duration_ns": event.get("duration_ns"),
            "effective_bandwidth_gib_s": divided(event["bytes"] / 1024 ** 3, duration / 1e9),
            "duration_semantics": "instrumented migration operation/RPC interval; includes synchronization/waits, not isolated DMA",
            "success": True, "evidence": compact(event.get("evidence", {}))})
    rejected["unmatched_starts"] = sum(len(queue) for queue in starts.values())
    return metrics, dict(rejected)


def summarize_run(folder, issues):
    metadata = read_json(folder / "metadata.json", issues)
    results = read_json(folder / "results.json", issues)
    parser = read_json(folder / "parser-summary.json", issues)
    samples = list(json_lines(folder / "samples.jsonl", issues))
    events = list(json_lines(folder / "events.jsonl", issues))
    by_task = workload_records(folder, issues)
    daemon = metadata.get("daemon") or {}
    status_records = [sample.get("nixie_status") or {} for sample in samples]
    device_records = [device for status in status_records for device in status.get("devices", []) if device.get("index") == 0]
    gpu_records = [gpu for sample in samples for gpu in sample.get("gpus", []) if gpu.get("index") == 0]
    common = {"run_id": metadata.get("run_id", folder.name), "run_dir": str(folder),
        "run_name": metadata.get("name"), "data_status": metadata.get("data_status", "UNVERIFIED"),
        "run_class": class_of(metadata), "backend": metadata.get("backend"), "mode": metadata.get("mode"),
        "pattern": metadata.get("pattern"), "seed": metadata.get("seed"),
        "run_status_reported": results.get("status", "INCOMPLETE"),
        "config_id": daemon.get("config_id"), "budget_configured": daemon.get("budget"),
        "budget_semantics": metadata.get("budget_semantics"), "diagnostic_eviction": daemon.get("diagnostic_eviction"),
        "event_trace": daemon.get("event_trace"), "sampling_configured": metadata.get("sampling"),
        "sample_interval_seconds": metadata.get("sample_interval"), "samples_observed": len(samples),
        "configured_seconds": metadata.get("seconds"), "configured_hold_seconds": metadata.get("hold"),
        "configured_poll_ms": metadata.get("poll_ms"), "configured_block_mib": metadata.get("block_mib"),
        "launcher_elapsed_ns": results.get("elapsed_ns"), "launcher_errors": compact(results.get("errors", [])),
        "parser_warnings": compact(parser.get("warnings", [])),
        "positive_legacy_migration_reports": parser.get("positive_migration_completion_reports"),
        "device0_procs_max": maximum(device.get("procs") for device in device_records),
        "device0_used_max_bytes_rounded_status": maximum(device.get("used_bytes") for device in device_records),
        "gpu_used_max_bytes_nvml": maximum(gpu.get("used_bytes") for gpu in gpu_records),
        "gpu_free_min_bytes_nvml": minimum(gpu.get("free_bytes") for gpu in gpu_records),
        "mem_available_min_bytes": minimum((sample.get("meminfo") or {}).get("values", {}).get("MemAvailable") for sample in samples),
        "swap_free_min_bytes": minimum((sample.get("meminfo") or {}).get("values", {}).get("SwapFree") for sample in samples),
        "daemon_error_events": sum(event.get("event_type") == "daemon_error" for event in events),
        "daemon_warning_events": sum(event.get("event_type") == "daemon_warning" for event in events),
        "binary_sha256": compact(metadata.get("binary_sha256", {}))}
    for tier in ("shm", "hostmem", "disk"):
        common[tier + "_used_max_bytes_rounded_status"] = maximum((status.get(tier) or {}).get("used_bytes") for status in status_records)
        common[tier + "_procs_max"] = maximum((status.get(tier) or {}).get("procs") for status in status_records)
    tasks = list(dict.fromkeys(str(task) for task in metadata.get("task_ids", [])))
    tasks.extend(task for task in by_task if task not in tasks)
    task_results = {str(value["task"]): value for value in results.get("task_results", []) if isinstance(value, dict) and value.get("task") is not None}
    task_rows = []
    exits = results.get("exit_codes", [])
    for index, task in enumerate(tasks or [None]):
        records = by_task.get(task, [])
        result = task_results.get(task) or read_json(folder / f"result{task}.json", issues)
        task_rows.append(task_row(task, records, result, exits[index] if index < len(exits) else None, common))
    measured_wss = [row["logical_wss_bytes"] for row in task_rows]
    total_wss = sum(measured_wss) if measured_wss and all(number(wss) is not None for wss in measured_wss) else None
    requested_each = metadata.get("logical_wss_mib_each")
    observed_totals = {gpu["total_bytes"] for gpu in gpu_records if number(gpu.get("total_bytes")) is not None}
    observed_total = next(iter(observed_totals)) if len(observed_totals) == 1 else None
    per_process_cap, cap_derivation = cap_details(daemon, observed_total)
    global_budget = metadata.get("global_residency_budget_bytes", daemon.get("global_residency_budget_bytes"))
    matrix = {**common, "task_count": len(tasks), "task_ids": compact(tasks),
        "task_logical_wss_bytes": compact(measured_wss), "sum_observed_logical_wss_bytes": total_wss,
        "configured_logical_wss_bytes_each": requested_each * 1024 ** 2 if number(requested_each) is not None else None,
        "per_process_logical_cap_bytes": per_process_cap,
        "per_process_cap_derivation": cap_derivation,
        "gpu_total_observed_consistent_nvml_bytes": observed_total,
        "per_process_cap_applies_to_backend": metadata.get("backend") == "nixie",
        "nominal_sum_wss_over_per_process_cap": divided(total_wss, per_process_cap),
        "nominal_ratio_semantics": "sumWSS/per-process cap is descriptive only; NOT a global oversubscription ratio",
        "global_residency_budget_bytes": number(global_budget),
        "osr": divided(total_wss, global_budget),
        "osr_status": "MEASURED_WSS_OVER_EXPLICIT_GLOBAL_RESIDENCY_BUDGET" if number(global_budget) is not None and global_budget > 0 and total_wss is not None else "UNDEFINED_NO_GLOBAL_RESIDENCY_BUDGET_OR_OBSERVED_WSS",
        "all_tasks_assessed_pass": bool(task_rows) and all(row["task_status_assessed"] == "PASS" for row in task_rows),
        "task_exit_codes": compact(exits), "task_integrity_success": compact([row["final_integrity_success"] for row in task_rows])}
    all_commands = [record for sample in samples for record in (sample.get("commands") or {}).values()]
    overhead = {"run_id": common["run_id"], "run_class": common["run_class"], "backend": common["backend"],
        "mode": common["mode"], "sampling_configured": common["sampling_configured"],
        "sample_interval_seconds": common["sample_interval_seconds"], "samples_observed": len(samples),
        "command_count": len(all_commands), "command_failures": sum(record.get("success") is not True for record in all_commands),
        "sum_command_elapsed_ns": sum(record.get("duration_ns", 0) for record in all_commands),
        "median_command_elapsed_ns": median(record.get("duration_ns") for record in all_commands),
        "median_sample_elapsed_ns": median(sample.get("sample_duration_ns") for sample in samples),
        "max_sample_elapsed_ns": maximum(sample.get("sample_duration_ns") for sample in samples),
        "median_task_recorded_compute_elapsed_ns": median(row["recorded_compute_elapsed_ns"] for row in task_rows),
        "median_task_recorded_total_elapsed_ns": median(row["recorded_total_elapsed_ns"] for row in task_rows),
        "median_task_recorded_iterations_s": median(row["recorded_throughput_iterations_s"] for row in task_rows),
        "command_time_semantics": "sum of subprocess elapsed intervals; concurrent commands overlap, not CPU time or measured causal workload slowdown",
        "comparison_status": "EXPLORATORY_NOT_CAUSAL_OR_STATISTICALLY_POWERED"}
    group_values = {key: metadata.get(key) for key in ("backend", "task_ids", "mode", "logical_wss_mib_each", "seconds", "hold", "seed", "pattern", "poll_ms", "block_mib", "binary_sha256")}
    group_values.update(run_class=class_of(metadata), budget=daemon.get("budget"), shmem=daemon.get("shmem"), hostmem=daemon.get("hostmem"))
    group_key = compact(group_values)
    metrics, rejected = migrations_for_run(folder, metadata, events, issues)
    matrix["structured_successful_migration_operations"] = len(metrics)
    matrix["structured_successful_migration_bytes_sum"] = sum(row["actual_bytes"] for row in metrics)
    matrix["migration_byte_sum_semantics"] = "actual bytes across matched successful directional operations; may count the same data multiple times"
    return task_rows, matrix, overhead, group_key, metrics, rejected


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root", type=Path, required=True, help="Experiment root containing runs/; writes reports/ only")
    args = cli.parse_args()
    root = args.root.resolve()
    if not (root / "runs").is_dir():
        cli.error("root must contain a runs directory")
    reports = root / "reports"
    reports.mkdir(exist_ok=True)
    issues, results, matrix, overhead, migrations = [], [], [], [], []
    groups = collections.defaultdict(list)
    rejected = {}
    for folder in sorted((root / "runs").iterdir()):
        if not folder.is_dir():
            continue
        rows, pressure, sampling, group, metrics, refused = summarize_run(folder, issues)
        results.extend(rows)
        matrix.append(pressure)
        overhead.append(sampling)
        migrations.extend(metrics)
        groups[group].append(sampling)
        rejected[folder.name] = refused
    for members in groups.values():
        off = [row for row in members if row["sampling_configured"] is False]
        on = [row for row in members if row["sampling_configured"] is True]
        off_duration = median(row["median_task_recorded_compute_elapsed_ns"] for row in off)
        off_throughput = median(row["median_task_recorded_iterations_s"] for row in off)
        for row in members:
            row["matching_sampling_off_N"] = len(off)
            row["matching_sampling_on_N"] = len(on)
            row["matching_sampling_off_run_ids"] = compact([member["run_id"] for member in off])
            row["off_group_median_compute_elapsed_ns"] = off_duration
            row["observed_compute_duration_ratio_to_off_median"] = divided(row["median_task_recorded_compute_elapsed_ns"], off_duration) if row["sampling_configured"] is True else None
            row["observed_iterations_s_ratio_to_off_median"] = divided(row["median_task_recorded_iterations_s"], off_throughput) if row["sampling_configured"] is True else None
            row["comparison_limitations"] = "unpaired exploratory pilots; configured duration/polling/checks limit interpretation; N counts runs, not independent task samples"
    write_csv(reports / "results.csv", results, ["run_id", "run_class", "task", "run_status_reported", "task_status_assessed", "exit_code"])
    write_csv(reports / "oversubscription_matrix.csv", matrix, ["run_id", "run_class", "sum_observed_logical_wss_bytes", "per_process_logical_cap_bytes", "osr", "osr_status"])
    write_csv(reports / "sampling_overhead.csv", overhead, ["run_id", "run_class", "sampling_configured", "samples_observed", "sum_command_elapsed_ns"])
    write_csv(reports / "migration_metrics.csv", migrations, ["run_id", "run_class", "pid", "allocation_id", "source", "destination", "actual_bytes", "duration_ns", "duration_source", "success"])
    summary = {"timestamp_ns": time.time_ns(), "root": str(root), "runs": len(matrix), "task_rows": len(results),
        "matched_successful_migration_operations": len(migrations), "migration_exclusions": rejected,
        "input_read_issues": issues, "writes_run_files": False,
        "limitations": ["This aggregation does not decide Gates.", "Missing CSV values mean unavailable or unverified.",
                        "Diagnostic runs and unmodified-policy baseline runs carry distinct run_class values.",
                        "Global OSR is undefined without an explicit global residency budget.",
                        "Legacy human-readable migration reports are not exact successful-copy measurements.",
                        "Wall timestamps never replace monotonic timestamps for derived interval measurements."]}
    (reports / "analysis-summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(compact({key: value for key, value in summary.items() if key not in ("migration_exclusions", "limitations", "input_read_issues")}))


if __name__ == "__main__":
    main()
