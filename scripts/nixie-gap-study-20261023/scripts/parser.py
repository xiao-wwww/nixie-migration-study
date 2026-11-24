#!/usr/bin/env python3
"""Normalize Nixie experiment evidence without manufacturing measurements.

Stdlib only. Writes events.jsonl and parser-summary.json, never results.json.
Plans, aggregate completion reports, profiles, and workload verification remain
separate event types. A completion log is not unconditional migration success.
"""
import argparse
import ast
import collections
import datetime as dt
import decimal
import json
import pathlib
import re

KEYS = ("run_id", "timestamp_ns", "monotonic_ns", "pid", "device", "event_type",
        "bytes", "allocation_id", "source", "destination", "duration_ns",
        "success", "error", "evidence")
ANSI = re.compile(r"\x1b\[[0-9;]*m")
ISO = re.compile(r"^(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d))")
TOD = re.compile(r"^(\d\d:\d\d:\d\d(?:\.\d+)?)\s")
SIZE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(B|KiB|MiB|GiB|TiB)\s*(?:\((\d+)\))?\s*$")
FACTORS = {"B": 1, "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3, "TiB": 1024**4}


def iso_ns(value):
    """Parse timezone-aware ISO without floating point or host timezone use."""
    if not isinstance(value, str):
        return None
    try:
        match = re.match(r"^(.*?)(?:\.(\d+))?(Z|[+-]\d\d:\d\d)$", value)
        if not match:
            return None
        base, fraction, zone = match.groups()
        stamp = dt.datetime.fromisoformat(base + ("+00:00" if zone == "Z" else zone))
        utc = stamp.astimezone(dt.timezone.utc)
        epoch = dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc)
        delta = utc - epoch
        return (delta.days * 86400 + delta.seconds) * 10**9 + int((fraction or "").ljust(9, "0")[:9])
    except (ValueError, TypeError, OverflowError):
        return None


def integer(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def human_size(text):
    match = SIZE.match(str(text))
    if not match:
        return None, None
    value, unit, _ = match.groups()
    estimate = int(decimal.Decimal(value) * FACTORS[unit])
    # Pretty-size formats >B with rounding. Exact integer bytes must not be
    # invented from them, even when the result looks like a round MiB value.
    exact = estimate if unit == "B" and decimal.Decimal(value) == estimate else None
    return exact, estimate


def evidence(path, line, raw, **extra):
    return {"file": str(path.name), "line": line, "raw": raw, **extra}


class Parser:
    def __init__(self, run_dir):
        self.root = run_dir
        meta_path = run_dir / "metadata.json"
        self.metadata = json.loads(meta_path.read_text(encoding="utf-8-sig")) if meta_path.exists() else {}
        self.run_id = self.metadata.get("run_id", run_dir.name)
        self.events = []
        self.warnings = []
        self.input_files = []

    def add(self, **values):
        row = {key: None for key in KEYS}
        row["run_id"] = self.run_id
        row.update(values)
        self.events.append(row)

    def stamp(self, raw):
        if match := ISO.match(raw):
            return iso_ns(match.group(1)), "log_wall_clock"
        if match := TOD.match(raw):
            date = self.metadata.get("daemon_log_date")
            offset = self.metadata.get("daemon_timezone_offset")
            if date and offset:
                return iso_ns(f"{date}T{match.group(1)}{offset}"), "metadata_anchored_log_wall_clock"
        return None, "unknown_log_date_or_zone"

    def text_lines(self, path):
        self.input_files.append(path.name)
        with path.open(encoding="utf-8-sig", errors="replace") as stream:
            for line_no, raw in enumerate(stream, 1):
                raw = ANSI.sub("", raw.rstrip("\r\n"))
                if raw:
                    yield line_no, raw

    def parse_daemon(self, path, stdout=False, trace_present=False):
        for number, raw in self.text_lines(path):
            # TRACE already contains DEBUG; retain stdout INFO/WARN/ERROR only
            # when TRACE exists to avoid counting the same migration twice.
            if stdout and trace_present and re.search(r"\b(DEBUG|TRACE)\b", raw):
                continue
            stamp, clock_source = self.stamp(raw)
            base = {"timestamp_ns": stamp,
                    "evidence": evidence(path, number, raw, timestamp_source=clock_source,
                                         monotonic_source=None)}
            if "NIXIE_EVENT " in raw:
                try:
                    record = json.loads(raw.split("NIXIE_EVENT ", 1)[1])
                    self.parse_json_record(record, path, number, raw, "structured")
                except json.JSONDecodeError as exc:
                    self.warnings.append(f"{path.name}:{number}: structured migration event JSON: {exc}")
                continue
            client = re.search(r"Client\[pid=(\d+).*?\]\s*(connected|disconnected)", raw)
            if client:
                self.add(**base, pid=int(client[1]), event_type="process_" + client[2], success=True)
            elif match := re.search(r"Scheduling (in|out) process (\d+)", raw):
                self.add(**base, pid=int(match[2]), event_type="schedule_" + match[1])
            elif match := re.search(r"Created (migration|organize) task: (\{.*\}) (?:for|with) (\d+) us", raw):
                try:
                    plan = json.loads(match[2])
                except json.JSONDecodeError as exc:
                    self.warnings.append(f"{path.name}:{number}: plan JSON: {exc}")
                    continue
                common = {**base, "evidence": {**base["evidence"], "plan_build_duration_ns": int(match[3])*1000,
                           "plan_kind": match[1], "is_transfer_completion": False}}
                if not plan:
                    self.add(**common, event_type="migration_plan_empty", bytes=0)
                for direction, by_pid in plan.items():
                    source, destination = direction.split(" -> ") if " -> " in direction else (None, None)
                    for pid, size in by_pid.items():
                        exact, estimate = human_size(size)
                        ev = {**common["evidence"], "reported_size": size, "reported_bytes_approx": estimate,
                              "positive_reported_bytes": estimate is not None and estimate > 0,
                              "bytes_precision": "exact" if exact is not None else "rounded_display",
                              "destination_is_generic_backend": destination == "backend"}
                        self.add(**{**common, "evidence": ev}, pid=int(pid) if str(pid).isdigit() else None,
                                 event_type="migration_plan" if estimate else "migration_plan_empty",
                                 bytes=exact, source=source, destination=destination)
            elif match := re.search(r"Data migration completed in ([\d.]+)s, largest transfer size = ([^,]+), speed = ([\d.]+) GB/s", raw):
                exact, estimate = human_size(match[2])
                ev = {**base["evidence"], "reported_bytes_approx": estimate,
                      "reported_size": match[2], "positive_reported_bytes": estimate is not None and estimate > 0,
                      "bytes_semantics": "largest_planned_group_not_total_bytes",
                      "bytes_precision": "exact" if exact is not None else "rounded_display",
                      "duration_precision_ns": 1000000,
                      "duration_semantics": "await_already_spawned_workers_not_isolated_copy_latency",
                      "worker_errors_must_be_checked": True, "reported_speed_gb_s": match[3]}
                self.add(**{**base, "evidence": ev}, event_type="migration_completion_reported",
                         bytes=exact, duration_ns=int(decimal.Decimal(match[1])*10**9))
            elif "No migration needed" in raw:
                self.add(**base, event_type="migration_noop", bytes=0)
            elif match := re.search(r"!! (D2H|H2D)-Profile: (\[.*\])", raw):
                try:
                    tuples = ast.literal_eval(match[2])
                    for size, duration_us, epoch_us in tuples:
                        self.add(**{**base, "timestamp_ns": int(epoch_us)*1000,
                                    "evidence": {**base["evidence"], "timestamp_source": "profile_system_epoch_us",
                                                 "duration_semantics": "interval_including_local_waits_not_copy_latency"}},
                                 event_type="migration_profile_reported", bytes=int(size),
                                 duration_ns=int(duration_us)*1000,
                                 source="gpu" if match[1] == "D2H" else "shm",
                                 destination="shm" if match[1] == "D2H" else "gpu")
                except (ValueError, TypeError, SyntaxError):
                    self.warnings.append(f"{path.name}:{number}: unrecognized profile tuples")
            elif match := re.search(r"D2H migration moved (\d+) buffers", raw):
                self.add(**{**base, "evidence": {**base["evidence"], "planned_buffer_count": int(match[1]),
                           "is_success_count": False}}, event_type="migration_buffer_count_reported",
                         source="gpu", destination="shm")
            elif match := re.search(r"H2D migration (?:moved|incomplete: moved) \((\d+)\+(\d+)\)/\((\d+)\+(\d+)\)", raw):
                counts = [int(value) for value in match.groups()]
                incomplete = counts[:2] != counts[2:]
                self.add(**{**base, "evidence": {**base["evidence"], "processed_buffer_counts": counts[:2],
                           "planned_buffer_counts": counts[2:]}}, event_type="migration_buffer_count_reported",
                         source="shm", destination="gpu", success=False if incomplete else None,
                         error="incomplete H2D buffer counts" if incomplete else None)
            elif match := re.search(r'\[Ongoing\] Moved.*?backend to shm:.*?"pid":\s*(\d+).*?"block_id":,?"(.*?)".*?"size":\s*"([^"]+)"', raw):
                exact, estimate = human_size(match[3])
                self.add(**{**base, "evidence": {**base["evidence"], "reported_bytes_approx": estimate,
                           "positive_reported_bytes": estimate is not None and estimate > 0}},
                         pid=int(match[1]), allocation_id=match[2], bytes=exact,
                         event_type="migration_buffer_copy_reported", source="backend", destination="shm")
            elif "RoundRobin" in raw or "PreemptedBy" in raw:
                self.add(**base, event_type="preemption_reported")
            elif re.search(r"\b(ERROR|WARN)\b|panicked at|Failed to |migration incomplete|Not enough .*migrate|Prefetch request failed", raw):
                self.add(**base, event_type="daemon_error" if "ERROR" in raw or "panicked" in raw else "daemon_warning",
                         error=raw, success=False if "ERROR" in raw or "panicked" in raw else None)

    def parse_json_record(self, record, path, line, raw, kind):
        if not isinstance(record, dict):
            return
        stamp = integer(record.get("timestamp_ns"))
        if stamp is None:
            stamp = integer(record.get("time_ns"))
        if stamp is None:
            stamp = integer(record.get("wall_time_ns"))
        if stamp is None:
            stamp = iso_ns(record.get("timestamp", record.get("time")))
        mono = integer(record.get("monotonic_ns"))
        event_name = record.get("event_type", record.get("event", "sample" if kind == "sample" else "record"))
        success = record.get("success") if isinstance(record.get("success"), bool) else None
        if success is None and "PASS" in str(event_name).upper():
            success = True
        if success is None and re.search(r"FAIL|ERROR", str(event_name).upper()):
            success = False
        pid = integer(record.get("pid"))
        common = dict(timestamp_ns=stamp, monotonic_ns=mono, pid=pid, device=record.get("device"),
                      event_type=str(event_name) if kind == "structured" else f"{kind}_{str(event_name).lower()}", bytes=integer(record.get("bytes")),
                      allocation_id=record.get("allocation_id"), source=record.get("source"),
                      destination=record.get("destination"), duration_ns=integer(record.get("duration_ns")),
                      success=success, error=record.get("error"),
                      evidence=evidence(path, line, raw, record=record,
                                        timestamp_source="record_wall_clock" if stamp is not None else None,
                                        monotonic_source="record_monotonic_ns" if mono is not None else None,
                                        success_semantics="copy_or_RPC_report_not_content_validation" if kind == "structured" else "record_assertion"))
        self.add(**common)
        # Preserve per-device status details as normalized sample events without
        # assigning a sample collection PID to the monitored client.
        if kind == "sample":
            commands = record.get("commands", {})
            for name, command in commands.items() if isinstance(commands, dict) else []:
                if isinstance(command, dict):
                    self.parse_json_record({**command, "event_type": "command_" + str(name)},
                                           path, line, raw, "sampler")
            status = record.get("nixie_status")
            if isinstance(status, dict) and isinstance(status.get("devices"), list):
                tiers = [("gpu", tier.get("index"), tier) for tier in status["devices"] if isinstance(tier, dict)]
                tiers.extend((name, None, status[name]) for name in ("shm", "hostmem", "disk")
                             if isinstance(status.get(name), dict))
                for tier_name, device, tier in tiers:
                    self.add(**{**common, "pid": None, "device": device, "success": None,
                                "event_type": "status_sample", "bytes": None,
                                "evidence": {**common["evidence"], "tier": tier_name,
                                             "process_count": integer(tier.get("procs")),
                                             "reported_used_bytes_approx": integer(tier.get("used_bytes")),
                                             "reported_total_bytes_approx": integer(tier.get("total_bytes")),
                                             "bytes_semantics": "sampler_parsed_rounded_status_display"}})
            for name in ("status", "nixie_status", "status_stdout"):
                text = record.get(name)
                if isinstance(text, dict):
                    text = text.get("stdout", text.get("output"))
                if not isinstance(text, str):
                    continue
                for status_line in text.splitlines():
                    match = re.search(r"(Device \d+|SHM|HostMem|Disk):.*?\((?:[^,]*, )?(\d+) procs\)", status_line)
                    if match:
                        device = int(match[1].split()[1]) if match[1].startswith("Device ") else None
                        self.add(**{**common, "pid": None, "device": device, "success": None,
                                    "event_type": "status_sample", "bytes": None,
                                    "evidence": {**common["evidence"], "tier": match[1],
                                                 "process_count": int(match[2]), "status_line": status_line}})

    def parse_json_lines(self, path, kind):
        for number, raw in self.text_lines(path):
            if not raw.lstrip().startswith("{"):
                if "Traceback" in raw or re.search(r"(?:RuntimeError|AssertionError|SyntaxError|CUDA error):", raw):
                    self.add(event_type="workload_error", error=raw, success=False,
                             evidence=evidence(path, number, raw))
                continue
            try:
                record = json.loads(raw)
            except json.JSONDecodeError:
                self.warnings.append(f"{path.name}:{number}: invalid JSON record")
                continue
            self.parse_json_record(record, path, number, raw, kind)

    def run(self):
        trace = self.root / "daemon.trace.log"
        stdout = self.root / "daemon.stdout.log"
        if trace.exists():
            self.parse_daemon(trace)
        if stdout.exists():
            self.parse_daemon(stdout, stdout=True, trace_present=trace.exists())
        for path in sorted(set(self.root.glob("task*.log")) | set(self.root.glob("task*.jsonl"))):
            self.parse_json_lines(path, "workload")
        control = self.root / "control-events.jsonl"
        if control.exists():
            self.parse_json_lines(control, "control")
        samples = self.root / "samples.jsonl"
        if samples.exists():
            self.parse_json_lines(samples, "sample")
        self.events.sort(key=lambda row: (row["timestamp_ns"] is None, row["timestamp_ns"] or 0))
        with (self.root / "events.jsonl").open("w", encoding="utf-8", newline="\n") as stream:
            for row in self.events:
                stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
        counts = collections.Counter(row["event_type"] for row in self.events)
        positive = [row for row in self.events if row["event_type"] == "migration_completion_reported"
                    and row["evidence"].get("positive_reported_bytes")]
        ends = [row for row in self.events if row["event_type"] == "migration_end"]
        directions = collections.defaultdict(lambda: {"successful_copy_reports": 0, "reported_bytes": 0,
                                                     "failed_copy_reports": 0, "duration_ns": 0})
        for row in ends:
            direction = f'{row["source"]}->{row["destination"]}'
            if row["success"] is True and row["bytes"] is not None:
                directions[direction]["successful_copy_reports"] += 1
                directions[direction]["reported_bytes"] += row["bytes"]
                if row["duration_ns"] is not None:
                    directions[direction]["duration_ns"] += row["duration_ns"]
            elif row["success"] is False:
                directions[direction]["failed_copy_reports"] += 1
        summary = {"run_id": self.run_id, "input_files": self.input_files, "event_count": len(self.events),
                   "event_counts": dict(counts), "positive_migration_completion_reports": len(positive),
                   "positive_migration_reports_are_not_verified_success": True,
                   "exact_total_migration_bytes": sum(row["bytes"] for row in ends if row["success"] is True and row["bytes"] is not None) if ends else None,
                   "structured_copy_report_counts_by_direction": dict(directions),
                   "timestamps_missing": sum(row["timestamp_ns"] is None for row in self.events),
                   "monotonic_timestamps_missing": sum(row["monotonic_ns"] is None for row in self.events),
                   "warnings": self.warnings,
                   "limitations": ["Plans are not completed copies; empty plans never count as positive migration.",
                                   "Rounded human-readable sizes are estimates in evidence, not exact bytes.",
                                   "Aggregate largest transfer size is not total migration bytes.",
                                   "Completion logs ignore worker join errors; verify correctness/status/errors separately.",
                                   "Stdout time-of-day is null without explicit metadata date and timezone.",
                                   "Wall clock timestamps never populate monotonic_ns."]}
        (self.root / "parser-summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return summary


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--run-dir", type=pathlib.Path, required=True)
    args = cli.parse_args()
    if not args.run_dir.is_dir():
        cli.error("--run-dir must be an existing directory")
    summary = Parser(args.run_dir).run()
    print(json.dumps({"run_id": summary["run_id"], "event_count": summary["event_count"],
                      "positive_migration_completion_reports": summary["positive_migration_completion_reports"],
                      "warnings": summary["warnings"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
