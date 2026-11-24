#!/usr/bin/env python3
"""Read-only, bounded sampling of Nixie/WSL/GPU state with raw evidence."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time


UNITS = {"B": 1, "KB": 1000, "MB": 1000 ** 2, "GB": 1000 ** 3,
         "TB": 1000 ** 4, "KIB": 1024, "MIB": 1024 ** 2,
         "GIB": 1024 ** 3, "TIB": 1024 ** 4}
CSV_FIELDS = ["sample_index", "wall_time_ns", "monotonic_ns", "sample_duration_ns",
              "nixie_status_ok", "nixie_process_json_ok", "device0_used_bytes",
              "device0_total_bytes", "device0_procs", "shm_used_bytes", "shm_total_bytes",
              "shm_procs", "hostmem_used_bytes", "hostmem_total_bytes", "hostmem_procs",
              "disk_used_bytes", "disk_procs", "gpu_used_bytes", "gpu_free_bytes",
              "gpu_total_bytes", "gpu_utilization_percent", "gpu_query_supported",
              "gpu_utilization_supported", "mem_available_bytes", "mem_total_bytes",
              "swap_free_bytes", "swap_total_bytes", "tracked_rss_bytes",
              "tracked_swap_bytes", "tracked_pids", "command_duration_ns_sum"]


def parse_size(value, unit):
    return round(float(value) * UNITS[unit.upper()])


def parse_status(output):
    parsed = {"devices": [], "shm": None, "hostmem": None, "disk": None}
    size_pair = re.compile(r"([\d.]+)\s*([KMGT]?i?B)\s*/\s*([\d.]+)\s*([KMGT]?i?B)", re.I)
    size_one = re.compile(r"([\d.]+)\s*([KMGT]?i?B)", re.I)
    for line in output.splitlines():
        device_match = re.search(r"\bDevice\s+(\d+)\s*:", line, re.I)
        kind = "devices" if device_match else None
        for label in ("shm", "hostmem", "disk"):
            if re.match(r"\s*" + label + r"\s*:", line, re.I):
                kind = label
        if kind is None:
            continue
        procs = re.search(r"(\d+)\s+proc(?:esse)?s?\b", line, re.I)
        pair = size_pair.search(line)
        single = size_one.search(line)
        record = {"procs": int(procs.group(1)) if procs else None,
                  "used_bytes": parse_size(pair.group(1), pair.group(2)) if pair else
                                parse_size(single.group(1), single.group(2)) if single else None,
                  "total_bytes": parse_size(pair.group(3), pair.group(4)) if pair else None}
        if device_match:
            record["index"] = int(device_match.group(1))
            parsed["devices"].append(record)
        else:
            parsed[kind] = record
    return parsed


def run_command(argv):
    start_wall = time.time_ns()
    start_mono = time.monotonic_ns()
    record = {"argv": argv, "timestamp_ns": start_wall, "wall_time_ns": start_wall, "monotonic_ns": start_mono,
              "timeout_seconds": 2.0, "returncode": None, "timed_out": False,
              "stdout": "", "stderr": "", "error": None}
    try:
        result = subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=2)
        record.update(returncode=result.returncode, stdout=result.stdout, stderr=result.stderr)
    except subprocess.TimeoutExpired as error:
        record.update(timed_out=True, error="command_timeout",
                      stdout=error.stdout.decode("utf-8", "replace") if isinstance(error.stdout, bytes) else error.stdout or "",
                      stderr=error.stderr.decode("utf-8", "replace") if isinstance(error.stderr, bytes) else error.stderr or "")
    except OSError as error:
        record["error"] = str(error)
    record["duration_ns"] = time.monotonic_ns() - start_mono
    record["end_wall_time_ns"] = time.time_ns()
    record["end_monotonic_ns"] = time.monotonic_ns()
    record["success"] = record["returncode"] == 0 and not record["timed_out"]
    return record


def parse_gpu(output, with_utilization):
    rows = []
    for columns in csv.reader(output.splitlines()):
        required = 6 if with_utilization else 5
        if len(columns) < required:
            continue
        values = [value.strip() for value in columns]
        try:
            row = {"index": int(values[0]), "name": values[1],
                   "total_bytes": int(float(values[2]) * 1024 * 1024),
                   "used_bytes": int(float(values[3]) * 1024 * 1024),
                   "free_bytes": int(float(values[4]) * 1024 * 1024),
                   "utilization_percent": None, "utilization_supported": False}
            if with_utilization:
                try:
                    row["utilization_percent"] = float(values[5])
                    row["utilization_supported"] = True
                except ValueError:
                    row["utilization_raw"] = values[5]
            rows.append(row)
        except ValueError:
            continue
    return rows


def read_meminfo():
    try:
        raw = Path("/proc/meminfo").read_text(encoding="utf-8")
        values = {}
        for line in raw.splitlines():
            key, value = line.split(":", 1)
            fields = value.split()
            if fields:
                values[key] = int(fields[0]) * (1024 if len(fields) > 1 and fields[1] == "kB" else 1)
        return {"supported": True, "values": values, "raw": raw}
    except (OSError, ValueError) as error:
        return {"supported": False, "error": str(error), "values": {}}


def json_pids(value):
    found = set()
    if isinstance(value, dict):
        for key, child in value.items():
            if key.lower() in ("pid", "process_id", "processid"):
                try:
                    pid = int(child)
                    if pid > 0:
                        found.add(pid)
                except (ValueError, TypeError):
                    pass
            found.update(json_pids(child))
    elif isinstance(value, list):
        for child in value:
            found.update(json_pids(child))
    return found


def read_process(pid):
    try:
        raw = Path("/proc") / str(pid) / "status"
        output = raw.read_text(encoding="utf-8")
        parsed = {"pid": pid, "alive": True, "rss_bytes": None, "swap_bytes": None}
        for line in output.splitlines():
            key, value = line.split(":", 1)
            if key in ("VmRSS", "VmSwap", "RssAnon", "RssFile", "VmSize"):
                parsed[{"VmRSS": "rss_bytes", "VmSwap": "swap_bytes"}.get(key, key + "_bytes")] = int(value.split()[0]) * 1024
            elif key in ("Name", "State"):
                parsed[key.lower()] = value.strip()
        stat = (Path("/proc") / str(pid) / "stat").read_text(encoding="utf-8")
        after_name = stat.rsplit(")", 1)[1].split()
        parsed["minor_faults"] = int(after_name[7])
        parsed["major_faults"] = int(after_name[9])
        return parsed
    except (OSError, ValueError, IndexError) as error:
        return {"pid": pid, "alive": False, "error": str(error)}


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--nixie", required=True)
    parser.add_argument("--interval", type=float, default=1.0)
    parser.add_argument("--pids", default="")
    parser.add_argument("--stop-file", type=Path)
    parser.add_argument("--max-seconds", type=float, default=180.0)
    parser.add_argument("--sample-commands", default="status,process,gpu",
                        help="Comma-separated subset of status,process,gpu (default all)")
    args = parser.parse_args()
    if not math.isfinite(args.interval) or args.interval <= 0 or not math.isfinite(args.max_seconds) or args.max_seconds <= 0:
        parser.error("interval and max-seconds must be finite and positive")
    try:
        args.pids = {int(value) for value in args.pids.split(",") if value.strip()}
        if any(pid < 1 for pid in args.pids):
            raise ValueError()
    except ValueError:
        parser.error("pids must be positive integers separated by commas")
    args.stop_file = args.stop_file or args.run_dir / "sampler.stop"
    args.sample_commands = {value.strip() for value in args.sample_commands.replace("|", ",").split(",") if value.strip()}
    if not args.sample_commands.issubset({"status", "process", "gpu"}):
        parser.error("sample-commands must be a comma-separated subset of status,process,gpu")
    return args


def main():
    args = arguments()
    args.run_dir.mkdir(parents=True, exist_ok=True)
    raw_dir = args.run_dir / "sampler-raw"
    raw_dir.mkdir(exist_ok=True)
    begin = time.monotonic()
    sample_index = 0
    with_utilization = True
    status_process_supported = True
    next_tick = begin
    with (args.run_dir / "samples.jsonl").open("w", encoding="utf-8", buffering=1) as samples, \
         (args.run_dir / "status.csv").open("w", encoding="utf-8", newline="", buffering=1) as csv_file, \
         ThreadPoolExecutor(max_workers=3) as pool:
        writer = csv.DictWriter(csv_file, fieldnames=CSV_FIELDS)
        writer.writeheader()
        while not args.stop_file.exists() and time.monotonic() - begin < args.max_seconds:
            sample_index += 1
            sample_start = time.monotonic_ns()
            wall_ns = time.time_ns()
            query = "index,name,memory.total,memory.used,memory.free" + (",utilization.gpu" if with_utilization else "")
            commands = {}
            if "status" in args.sample_commands:
                commands["status"] = [args.nixie, "status"]
            if "gpu" in args.sample_commands:
                commands["gpu"] = ["nvidia-smi", "--query-gpu=" + query, "--format=csv,noheader,nounits"]
            if status_process_supported and "process" in args.sample_commands:
                commands["status_process"] = [args.nixie, "status", "process", "--json"]
            futures = {name: pool.submit(run_command, command) for name, command in commands.items()}
            memory = read_meminfo()
            command_records = {name: future.result() for name, future in futures.items()}
            gpu_record = command_records.get("gpu")
            gpu_rows = parse_gpu(gpu_record["stdout"], with_utilization) if gpu_record and gpu_record["success"] else []
            if gpu_record and not gpu_rows and with_utilization:
                # Some WSL drivers reject the complete query if GPU utilization is unsupported.
                fallback = run_command(["nvidia-smi", "--query-gpu=index,name,memory.total,memory.used,memory.free",
                                        "--format=csv,noheader,nounits"])
                command_records["gpu_memory_fallback"] = fallback
                gpu_rows = parse_gpu(fallback["stdout"], False) if fallback["success"] else []
                if gpu_rows:
                    with_utilization = False
            process_json = None
            process_record = command_records.get("status_process")
            process_error = None
            if process_record and process_record["success"]:
                try:
                    process_json = json.loads(process_record["stdout"])
                except json.JSONDecodeError as error:
                    process_error = str(error)
            elif process_record:
                process_error = process_record["stderr"] or process_record["error"]
                if re.search(r"unexpected argument|unrecognized|invalid.*(?:command|argument)|unknown.*(?:command|argument)",
                             (process_record["stderr"] + process_record["stdout"]), re.I):
                    status_process_supported = False
            tracked = set(args.pids)
            tracked.update(json_pids(process_json))
            for path in sorted(set(args.run_dir.glob("ready*.json")) | set(args.run_dir.glob("*.ready.json"))):
                try:
                    tracked.update(json_pids(json.loads(path.read_text(encoding="utf-8"))))
                except (OSError, ValueError):
                    pass
            processes = [read_process(pid) for pid in sorted(tracked)]
            status_record = command_records.get("status")
            status = parse_status(status_record["stdout"]) if status_record and status_record["success"] else None
            command_metadata = {}
            for name, record in command_records.items():
                destination = raw_dir / ("%06d_%s.json" % (sample_index, name))
                destination.write_text(json.dumps(record, sort_keys=True) + "\n", encoding="utf-8")
                command_metadata[name] = {key: value for key, value in record.items() if key not in ("stdout", "stderr")}
                command_metadata[name]["raw_path"] = str(destination.relative_to(args.run_dir))
            sample = {
                "event_type": "sample", "run_id": args.run_dir.name,
                "sample_index": sample_index, "timestamp_ns": wall_ns, "wall_time_ns": wall_ns, "monotonic_ns": sample_start,
                "pid": os.getpid(),
                "sample_duration_ns": time.monotonic_ns() - sample_start,
                "configured_interval_seconds": args.interval,
                "commands": command_metadata, "nixie_status": status,
                "nixie_process_json": process_json,
                "nixie_process_json_supported": status_process_supported,
                "nixie_process_json_error": process_error,
                "gpus": gpu_rows, "gpu_query_supported": bool(gpu_rows),
                "gpu_utilization_supported": bool(gpu_rows) and all(row["utilization_supported"] for row in gpu_rows),
                "meminfo": memory, "processes": processes,
            }
            samples.write(json.dumps(sample, sort_keys=True) + "\n")
            device0 = next((device for device in (status or {}).get("devices", []) if device["index"] == 0), {})
            gpu0 = next((gpu for gpu in gpu_rows if gpu["index"] == 0), {})
            mem_values = memory["values"]
            row = {"sample_index": sample_index, "wall_time_ns": wall_ns, "monotonic_ns": sample_start,
                   "sample_duration_ns": sample["sample_duration_ns"],
                   "nixie_status_ok": status_record["success"] if status_record else None,
                   "nixie_process_json_ok": process_json is not None,
                   "device0_used_bytes": device0.get("used_bytes"), "device0_total_bytes": device0.get("total_bytes"),
                   "device0_procs": device0.get("procs"),
                   "gpu_used_bytes": gpu0.get("used_bytes"), "gpu_free_bytes": gpu0.get("free_bytes"),
                   "gpu_total_bytes": gpu0.get("total_bytes"), "gpu_utilization_percent": gpu0.get("utilization_percent"),
                   "gpu_query_supported": bool(gpu_rows), "gpu_utilization_supported": sample["gpu_utilization_supported"],
                   "mem_available_bytes": mem_values.get("MemAvailable"), "mem_total_bytes": mem_values.get("MemTotal"),
                   "swap_free_bytes": mem_values.get("SwapFree"), "swap_total_bytes": mem_values.get("SwapTotal"),
                   "tracked_rss_bytes": sum(process.get("rss_bytes") or 0 for process in processes),
                   "tracked_swap_bytes": sum(process.get("swap_bytes") or 0 for process in processes),
                   "tracked_pids": ",".join(str(pid) for pid in sorted(tracked)),
                   "command_duration_ns_sum": sum(record["duration_ns"] for record in command_records.values())}
            for name in ("shm", "hostmem", "disk"):
                tier = (status or {}).get(name) or {}
                row[name + "_used_bytes"] = tier.get("used_bytes")
                row[name + "_procs"] = tier.get("procs")
                if name != "disk":
                    row[name + "_total_bytes"] = tier.get("total_bytes")
            writer.writerow(row)
            next_tick += args.interval
            # Never catch up with a burst of overdue samples after slow commands.
            next_tick = max(next_tick, time.monotonic())
            while time.monotonic() < next_tick and not args.stop_file.exists():
                time.sleep(max(0.0, min(0.05, next_tick - time.monotonic())))
    summary = {"samples": sample_index, "elapsed_seconds": time.monotonic() - begin,
               "stop_reason": "stop_file" if args.stop_file.exists() else "max_seconds",
               "read_only": True, "command_timeout_seconds": 2,
               "wall_time_ns": time.time_ns(), "monotonic_ns": time.monotonic_ns()}
    (args.run_dir / "sampler-result.json").write_text(json.dumps(summary, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(summary, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
