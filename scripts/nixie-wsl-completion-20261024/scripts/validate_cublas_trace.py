"""Read-only validation of observed cuBLAS wrapper intervals, not GPU execution.

Default input: each top-level *.log exactly once. --log selects specific logs.
Writes only stdout unless --output is explicitly supplied. This validator does
not establish complete symbol coverage or replace independent application and
whole-group migration validation.
"""
import argparse
import bisect
import collections
import hashlib
import json
from pathlib import Path


FIELDS = {
    "event_type": "event_type", "pid": "pid", "tid": "tid",
    "call_id": "call_id", "symbol": "symbol", "time": "monotonic_ns",
    "context": "context", "forward_path": "forward_path",
    "forward_address": "forward_address", "status": "status",
}


def integer(value, minimum=0):
    return type(value) is int and value >= minimum


def pointer(value):
    if type(value) is int:
        return value if value > 0 else None
    if isinstance(value, str):
        try:
            parsed = int(value, 16 if value.lower().startswith("0x") else 10)
            return parsed if parsed > 0 else None
        except ValueError:
            return None
    return None


def read_records(files, errors):
    records, receipts = [], []
    for file in files:
        raw = file.read_bytes()
        receipts.append(dict(path=str(file), bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest()))
        for number, line in enumerate(raw.decode("utf-8", errors="replace").splitlines(), 1):
            origin = f"{file.name}:{number}"
            if "NIXIE_EVENT " in line:
                payload = line.split("NIXIE_EVENT ", 1)[1]
            elif line.lstrip().startswith("{"):
                payload = line.lstrip()
            else:
                continue
            try:
                record = json.loads(payload)
            except (ValueError, TypeError) as error:
                errors.append(f"{origin}: malformed JSON record: {error}")
                continue
            if not isinstance(record, dict):
                errors.append(f"{origin}: trace record is not an object")
                continue
            record = dict(record)
            record["_origin"] = origin
            records.append(record)
    return records, receipts


def validate(folder, *, log_names=None, field_map=None, allow_reject_statuses=(),
             require_quiescence=False, allow_empty=False):
    folder = Path(folder)
    fields = dict(FIELDS)
    errors = []
    if field_map:
        unknown = sorted(set(field_map) - set(fields))
        if unknown:
            raise ValueError("Unknown semantic fields: " + ", ".join(unknown))
        if not all(isinstance(v, str) and v for v in field_map.values()):
            raise ValueError("Field map values must be nonempty strings")
        fields.update(field_map)
    files = [folder / x for x in log_names] if log_names else sorted(folder.glob("*.log"))
    if len(set(p.resolve() for p in files)) != len(files):
        raise ValueError("Each physical log must be selected exactly once")
    if not files:
        errors.append("No input log files")
    records, receipts = read_records(files, errors)
    calls = collections.defaultdict(dict)
    quiesce = collections.defaultdict(dict)
    rejects = []
    symbol_counts = collections.Counter()
    thread_ids = collections.defaultdict(set)
    contexts = collections.defaultdict(set)
    forward_paths = set()

    def get(record, semantic):
        return record.get(fields[semantic])

    def fail(record, message):
        errors.append(record["_origin"] + ": " + message)

    for record in records:
        kind = get(record, "event_type")
        if kind in ("quiesce_begin", "quiesce_end"):
            pid, seq, now = get(record, "pid"), record.get("sequence"), get(record, "time")
            if not (integer(pid, 1) and integer(seq, 1) and integer(now, 1)):
                fail(record, "Invalid quiescence pid/sequence/timestamp")
                continue
            slot = quiesce[(pid, seq)]
            if kind in slot:
                fail(record, "Duplicate quiescence event for pid/sequence")
            slot[kind] = record
            continue
        if kind not in ("cublas_enter", "cublas_exit", "cublas_reject"):
            continue
        pid, tid, now = get(record, "pid"), get(record, "tid"), get(record, "time")
        symbol = get(record, "symbol")
        if not all(integer(x, 1) for x in (pid, tid, now)):
            fail(record, "Invalid cuBLAS pid/tid/timestamp")
            continue
        if not isinstance(symbol, str) or not symbol.startswith("cublas"):
            fail(record, "Missing or invalid cuBLAS symbol")
            continue
        if record.get("source") != "sidecar":
            fail(record, "cuBLAS event must identify source=sidecar")
        if kind == "cublas_reject":
            status = get(record, "status")
            rejects.append(record)
            if type(status) is not int or status == 0:
                fail(record, "Rejection lacks a nonzero integer status")
            elif status not in allow_reject_statuses:
                fail(record, f"Unexpected rejection status {status}")
            continue
        call_id = get(record, "call_id")
        if not integer(call_id, 1):
            fail(record, "Invalid call_id")
            continue
        slot = calls[(pid, call_id)]
        if kind in slot:
            fail(record, "Duplicate cuBLAS event for pid/call_id")
        slot[kind] = record

    intervals = collections.defaultdict(list)
    for (pid, call_id), pair in sorted(calls.items()):
        enter, leave = pair.get("cublas_enter"), pair.get("cublas_exit")
        if enter is None or leave is None:
            fail(enter or leave, f"Unmatched cuBLAS enter/exit for {pid}/{call_id}")
            continue
        for semantic in ("tid", "symbol"):
            if get(enter, semantic) != get(leave, semantic):
                fail(leave, f"Enter/exit {semantic} mismatch")
        start, end = get(enter, "time"), get(leave, "time")
        if end < start:
            fail(leave, "Exit timestamp precedes enter")
            continue
        if get(leave, "status") != 0 or type(get(leave, "status")) is not int:
            fail(leave, f"cuBLAS returned unsuccessful status {get(leave, 'status')!r}")
        ctx = pointer(get(enter, "context"))
        if ctx is None:
            fail(enter, "Missing/nonpositive current-context observation")
        elif get(leave, "context") is not None and pointer(get(leave, "context")) != ctx:
            fail(leave, "Current context changed across the observed cuBLAS call")
        for event in (enter,leave):
            if event.get('context_query_success') is not True:
                fail(event, "Current-context query did not report success")
            if type(event.get('hybrid')) is not bool:
                fail(event, "Hybrid-mode observation is missing")
            elif event['hybrid'] and (event.get('primary_context_verified') is not True
                    or pointer(event.get('primary_context')) != pointer(get(event,'context'))):
                fail(event, "Hybrid cuBLAS call lacks a successful matching primary-context check")
        if enter.get('hybrid') != leave.get('hybrid'):
            fail(leave, "Hybrid-mode observation changed across call")
        path = get(enter, "forward_path")
        if not isinstance(path, str) or not path:
            fail(enter, "Missing dladdr forward library path")
        else:
            basename = path.replace("\\", "/").rsplit("/", 1)[-1]
            if "sidecar" in path.lower() or not basename.startswith(("libcublas.so", "libcublasLt.so")):
                fail(enter, f"Forward target is not an observed cuBLAS/cuBLASLt library: {path}")
            forward_paths.add(path)
        if pointer(get(enter, "forward_address")) is None:
            fail(enter, "Missing/nonpositive forward function address")
        symbol_counts[get(enter, "symbol")] += 1
        thread_ids[pid].add(get(enter, "tid"))
        if ctx is not None:
            contexts[pid].add(ctx)
        intervals[pid].append((start, end, call_id))

    successful_quiescence = collections.defaultdict(list)
    for (pid, sequence), pair in sorted(quiesce.items()):
        begin, end = pair.get("quiesce_begin"), pair.get("quiesce_end")
        if begin is None or end is None:
            fail(begin or end, f"Unmatched quiescence begin/end for {pid}/{sequence}")
            continue
        if get(end, "time") < get(begin, "time"):
            fail(end, "Quiescence end precedes begin")
        if not integer(begin.get("in_flight")):
            fail(begin, "Invalid initial in-flight count")
        if end.get("in_flight") != 0 or end.get("sync_success") is not True:
            fail(end, "Quiescence did not acknowledge zero leases and successful raw context sync")
        else:
            successful_quiescence[pid].append(get(end, "time"))
    for values in successful_quiescence.values():
        values.sort()
    overlap_count = 0
    for pid, spans in intervals.items():
        ends = successful_quiescence[pid]
        for start, end, call_id in spans:
            pos = bisect.bisect_left(ends, start)
            if pos < len(ends) and ends[pos] <= end:
                overlap_count += 1
                errors.append(f"PID {pid} call {call_id}: successful quiesce_end overlaps admitted cuBLAS host-call interval")
    for pid, tids in thread_ids.items():
        if len(tids) != 1:
            errors.append(f"PID {pid}: bounded pilot observed cuBLAS submissions on multiple host threads")
    for pid, values in contexts.items():
        if len(values) != 1:
            errors.append(f"PID {pid}: bounded pilot observed multiple CUDA contexts")
    if not calls and not allow_empty:
        errors.append("No observed cuBLAS enter/exit calls; coverage is unproven")
    if require_quiescence and not sum(map(len, successful_quiescence.values())):
        errors.append("No successful matching quiescence pairs")
    return dict(
        status="PASS" if not errors else "FAIL", schema="cublas-trace-validator-v1",
        errors=sorted(set(errors)), fields=fields, input_files=receipts,
        completed_calls=sum(symbol_counts.values()), observed_symbols=dict(sorted(symbol_counts.items())),
        observed_forward_libraries=sorted(forward_paths),
        threads_by_pid={str(p): sorted(t) for p, t in sorted(thread_ids.items())},
        contexts_by_pid={str(p): [hex(c) for c in sorted(t)] for p, t in sorted(contexts.items())},
        rejected_calls=len(rejects), allowed_rejection_statuses=sorted(allow_reject_statuses),
        successful_quiescence_pairs=sum(map(len, successful_quiescence.values())),
        acknowledged_quiescence_overlapping_cublas_calls=overlap_count,
        scope="Observed cuBLAS host-call bindings/intervals only; GPU execution overlap, complete API coverage, application numerical correctness and whole-group migration authorization require separate evidence.",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--log", action="append", dest="logs")
    parser.add_argument("--field-map", type=Path, help="JSON semantic field -> actual trace field mapping")
    parser.add_argument("--allow-reject-status", type=int, action="append", default=[])
    parser.add_argument("--require-quiescence", action="store_true")
    parser.add_argument("--allow-empty", action="store_true")
    parser.add_argument("--output", type=Path, help="Optional new report path; input logs are never modified")
    args = parser.parse_args()
    result = validate(args.run_dir, log_names=args.logs,
                      field_map=json.loads(args.field_map.read_text()) if args.field_map else None,
                      allow_reject_statuses=args.allow_reject_status,
                      require_quiescence=args.require_quiescence, allow_empty=args.allow_empty)
    payload = json.dumps(result, indent=2) + "\n"
    if args.output:
        if args.output.exists():
            raise FileExistsError("Refusing to overwrite an existing report: " + str(args.output))
        args.output.write_text(payload)
    print(payload, end="")
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
