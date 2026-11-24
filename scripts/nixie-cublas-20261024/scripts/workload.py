#!/usr/bin/env python3
"""Fixed-buffer CUDA workloads for the Nixie research harness.

All stdout records are JSONL. CUDA tensor-data bytes are reported separately
from PyTorch allocator statistics. A run directory enables a ready/go barrier.
"""

import argparse
import json
import math
import os
from pathlib import Path
import sys
import time
import traceback


def atomic_json(path, value):
    temporary = path.with_name(path.name + ".tmp." + str(os.getpid()))
    temporary.write_text(json.dumps(value, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", type=int, required=True)
    parser.add_argument("--mode", choices=("correctness", "allocation", "compute", "mixed"), default="correctness")
    parser.add_argument("--wss-mib", type=int, default=128)
    parser.add_argument("--seconds", type=float, default=30.0)
    parser.add_argument("--iterations", type=int, default=None)
    parser.add_argument("--hold", type=float, default=10.0)
    parser.add_argument("--hold-until-release", action="store_true",
                        help="Wait up to 60s for run-dir/release during HOLD instead of fixed hold")
    parser.add_argument("--run-dir", type=Path)
    parser.add_argument("--seed", type=int, default=12345)
    parser.add_argument("--pattern", choices=("few-large", "many-small"), default="few-large")
    parser.add_argument("--block-mib", type=int, default=16)
    parser.add_argument("--poll-ms", type=float, default=20.0)
    parser.add_argument("--matrix-repeat", type=int, default=1,
                        help="Fixed count of 1024x1024 matmuls per iteration; tensor sizes stay fixed")
    parser.add_argument("--elementwise-repeat", type=int, default=1,
                        help="Fixed add_ passes per iteration; reserved tensors stay fixed")
    parser.add_argument("--profile", action="store_true",
                        help="Export CPU/CUDA profiler trace; instrumentation is a separate cohort")
    result = parser.parse_args()
    if result.task < 1 or result.wss_mib < 1 or result.block_mib < 1:
        parser.error("task, wss-mib and block-mib must be positive")
    if any(not math.isfinite(value) or value < 0 for value in (result.seconds, result.hold, result.poll_ms)):
        parser.error("seconds, hold and poll-ms must be finite and nonnegative")
    if result.iterations is not None and result.iterations < 1:
        parser.error("iterations must be positive")
    if not 1 <= result.matrix_repeat <= 1024:
        parser.error("matrix-repeat must be in 1..1024")
    if not 1 <= result.elementwise_repeat <= 1024:
        parser.error("elementwise-repeat must be in 1..1024")
    if result.profile and not result.run_dir:
        parser.error("profile requires run-dir")
    if result.hold_until_release and not result.run_dir:
        parser.error("hold-until-release requires run-dir")
    return result


class Workload:
    def __init__(self, args):
        self.args = args
        self.torch = None
        self.blocks = []
        self.base_values = []
        self.matrices = []
        self.logical_wss_bytes = 0
        self.updates = 0
        self.iterations = 0
        self.last_verification = None
        self.started_ns = time.monotonic_ns()
        if args.run_dir:
            args.run_dir.mkdir(parents=True, exist_ok=True)

    def emit(self, event_type, **fields):
        wall_ns = time.time_ns()
        record = {
            "timestamp_ns": wall_ns, "wall_time_ns": wall_ns, "monotonic_ns": time.monotonic_ns(),
            "pid": os.getpid(), "task": self.args.task,
            "run_id": self.args.run_dir.name if self.args.run_dir else None,
            "event_type": event_type, "mode": self.args.mode,
            "device": 0, "source": "workload",
            "logical_wss_bytes": self.logical_wss_bytes,
            "memory_allocated": None, "memory_reserved": None,
        }
        if self.torch is not None and self.torch.cuda.is_initialized():
            record["memory_allocated"] = self.torch.cuda.memory_allocated()
            record["memory_reserved"] = self.torch.cuda.memory_reserved()
        record.update(fields)
        line=(json.dumps(record, sort_keys=True, allow_nan=False)+"\n").encode("utf-8")
        written=os.write(sys.stdout.fileno(),line)
        if written!=len(line):
            raise OSError("Incomplete experiment event write")
        return record

    def marker(self, name, record):
        if self.args.run_dir:
            atomic_json(self.args.run_dir / (name + str(self.args.task) + ".json"), record)

    def initialize(self):
        import torch
        self.torch = torch
        torch.manual_seed(self.args.seed)
        if not torch.cuda.is_available():
            raise RuntimeError("CUDA is not available")
        torch.cuda.set_device(0)
        torch.backends.cuda.matmul.allow_tf32 = False
        torch.set_grad_enabled(False)
        self.emit("initialize", seed=self.args.seed, pattern=self.args.pattern,
                  requested_wss_bytes=self.args.wss_mib * 1024 * 1024,
                  torch_version=torch.__version__, cuda_version=torch.version.cuda,
                  device=torch.cuda.get_device_name(0), dtype="float32")
        # Mixed mode includes the three 1024^2 FP32 matrices in its requested WSS.
        matrix_bytes = 3 * 1024 * 1024 * 4
        allocation_bytes = self.args.wss_mib * 1024 * 1024
        if self.args.mode == "mixed":
            allocation_bytes -= matrix_bytes
            if allocation_bytes < 4:
                raise ValueError("mixed mode needs wss-mib >= 13 (12 MiB matrix data plus allocation data)")
        if self.args.mode in ("allocation", "mixed"):
            block_bytes = self.args.block_mib * 1024 * 1024
            if self.args.pattern == "many-small":
                block_bytes = min(block_bytes, 1024 * 1024)
            block_count = (allocation_bytes + block_bytes - 1) // block_bytes
            if block_count > 4096:
                raise ValueError("allocation pattern would exceed the fixed limit of 4096 blocks")
            remaining = allocation_bytes
            while remaining:
                size = min(block_bytes, remaining)
                base = float(self.args.task * 32 + len(self.blocks) % 23)
                tensor = torch.empty(size // 4, dtype=torch.float32, device="cuda")
                tensor.fill_(base)
                self.blocks.append(tensor)
                self.base_values.append(base)
                self.logical_wss_bytes += tensor.numel() * tensor.element_size()
                remaining -= size
        if self.args.mode in ("correctness", "compute", "mixed"):
            a = torch.full((1024, 1024), float(self.args.task), dtype=torch.float32, device="cuda")
            b = torch.ones((1024, 1024), dtype=torch.float32, device="cuda")
            c = torch.empty_like(a)
            self.matrices = [a, b, c]
            self.logical_wss_bytes += sum(t.numel() * t.element_size() for t in self.matrices)
            torch.mm(a, b, out=c)
        torch.cuda.synchronize()
        self.emit("allocation_complete", allocation_blocks=len(self.blocks),
                  matrix_buffers=len(self.matrices), block_mib=self.args.block_mib,
                  actual_block_bytes=min(self.args.block_mib * 1024 * 1024,
                                         1024 * 1024 if self.args.pattern == "many-small" else self.args.block_mib * 1024 * 1024))
        self.verify("initial")
        self.marker("ready", self.emit("ready"))

    def verify(self, phase):
        torch = self.torch
        verify_start = time.monotonic_ns()
        expected_checksum = 0.0
        actual_checksum = 0.0
        checked_elements = 0
        extrema = []
        buffers = [(tensor, self.base_values[index] + self.updates, "allocation", index)
                   for index, tensor in enumerate(self.blocks)]
        if self.matrices:
            buffers.extend((self.matrices[index], expected, "matrix", index)
                           for index, expected in enumerate((float(self.args.task), 1.0, 1024.0 * self.args.task)))
        for tensor, expected, kind, index in buffers:
            actual_min = float(torch.amin(tensor).item())
            actual_max = float(torch.amax(tensor).item())
            checksum = float(torch.sum(tensor, dtype=torch.float64).item())
            expected_sum = float(tensor.numel()) * expected
            if actual_min != expected or actual_max != expected or not math.isclose(checksum, expected_sum, rel_tol=1e-12, abs_tol=1e-6):
                raise RuntimeError("integrity failure: " + json.dumps({
                    "phase": phase, "kind": kind, "buffer": index,
                    "min": actual_min, "max": actual_max, "expected": expected,
                    "checksum": checksum, "expected_checksum": expected_sum}))
            expected_checksum += expected_sum
            actual_checksum += checksum
            checked_elements += tensor.numel()
            # Bound record size for many-small while still verifying every block.
            if len(extrema) < 8:
                extrema.append({"kind": kind, "index": index, "min": actual_min,
                                "max": actual_max, "expected": expected})
        torch.cuda.synchronize()
        self.last_verification = self.emit(
            "integrity", phase=phase, success=True, checked_buffers=len(buffers),
            checked_elements=checked_elements, checksum=actual_checksum,
            expected_checksum=expected_checksum, expected=1024.0 * self.args.task if self.matrices else None,
            updates=self.updates, iterations=self.iterations,
            verification_duration_ns=time.monotonic_ns() - verify_start,
            extrema_preview=extrema, extrema_preview_truncated=len(buffers) > 8)

    def barrier(self):
        if not self.args.run_dir:
            return
        start = time.monotonic()
        last_notice = start
        while not (self.args.run_dir / "go").exists():
            now = time.monotonic()
            if now - start >= 60:
                raise TimeoutError("ready/go barrier timed out after 60 seconds")
            if now - last_notice >= 5:
                self.emit("waiting_for_go", wait_seconds=now - start)
                last_notice = now
            time.sleep(max(0.001, self.args.poll_ms / 1000))
        self.emit("go_received", wait_seconds=time.monotonic() - start)

    def execute(self):
        if not self.args.profile:
            return self.execute_workload()
        torch = self.torch
        trace_path = self.args.run_dir / ("task" + str(self.args.task) + ".trace.json")
        activities = [torch.profiler.ProfilerActivity.CPU, torch.profiler.ProfilerActivity.CUDA]
        self.emit("profiler_start", instrumentation_cohort="DEVICE_TIMELINE_SEPARATE_COHORT")
        with torch.profiler.profile(activities=activities, record_shapes=False,
                                    profile_memory=False, with_stack=False) as profiler:
            self.execute_workload()
        profiler.export_chrome_trace(str(trace_path))
        self.emit("profiler_export", trace_file=trace_path.name,
                  instrumentation_cohort="DEVICE_TIMELINE_SEPARATE_COHORT",
                  note="CPU Enable overlap is not evidence of overlapping device kernels")

    def execute_workload(self):
        torch = self.torch
        run_start = time.monotonic_ns()
        self.marker("running", self.emit("run_start", configured_seconds=self.args.seconds))
        next_progress = run_start + 1_000_000_000
        next_verify = run_start + 2_000_000_000
        deadline = run_start + int(self.args.seconds * 1_000_000_000)
        request_id = 0
        while time.monotonic_ns() < deadline and (self.args.iterations is None or self.iterations < self.args.iterations):
            iteration_start = time.monotonic_ns()
            for _ in range(self.args.elementwise_repeat):
                for tensor in self.blocks:
                    tensor.add_(1.0)
                if self.blocks:
                    self.updates += 1
            if self.matrices:
                for _ in range(self.args.matrix_repeat):
                    torch.mm(self.matrices[0], self.matrices[1], out=self.matrices[2])
            torch.cuda.synchronize()
            self.iterations += 1
            now = time.monotonic_ns()
            if self.args.iterations is not None:
                self.emit("iteration_complete", iteration=self.iterations,
                          iteration_elapsed_ns=now-iteration_start,
                          note="Host-observed synchronized operation latency; includes Nixie waiting")
            if self.args.mode == "mixed":
                self.emit("request_complete", request_id=request_id,
                          request_latency_ns=now - iteration_start, iterations=self.iterations)
                request_id += 1
            if self.args.mode == "correctness":
                self.verify("iteration")
            elif now >= next_verify:
                self.verify("periodic")
                next_verify = time.monotonic_ns() + 2_000_000_000
            if now >= next_progress:
                self.emit("progress", iterations=self.iterations, updates=self.updates,
                          compute_elapsed_ns=now - run_start)
                next_progress = now + 1_000_000_000
            if self.args.poll_ms:
                time.sleep(self.args.poll_ms / 1000)
        if self.args.iterations is not None and self.iterations != self.args.iterations:
            raise TimeoutError(f"Fixed-work target {self.args.iterations} not reached: {self.iterations}")
        self.verify("run_end")
        elapsed_ns = time.monotonic_ns() - run_start
        self.marker("computed", self.emit("run_end", iterations=self.iterations,
                    updates=self.updates, compute_elapsed_ns=elapsed_ns,
                    throughput_iterations_s=self.iterations / (elapsed_ns / 1e9)))
        hold_start = time.monotonic_ns()
        self.marker("hold", self.emit("hold_start", configured_hold_seconds=self.args.hold,
                    hold_until_release=self.args.hold_until_release,
                    note="No CUDA work until hold ends; controller may evict/prefetch during this window"))
        # Intentionally no CUDA operations or verification in the idle window.
        if self.args.hold_until_release:
            while not (self.args.run_dir / "release").exists():
                if time.monotonic_ns() - hold_start >= 60e9:
                    raise TimeoutError("HOLD/release barrier timed out after 60 seconds")
                time.sleep(0.02)
        else:
            while time.monotonic_ns() - hold_start < self.args.hold * 1e9:
                time.sleep(min(0.05, max(0.001, self.args.hold)))
        self.emit("hold_end", hold_elapsed_ns=time.monotonic_ns() - hold_start)
        self.verify("final")
        result = self.emit("complete", success=True, iterations=self.iterations,
                           updates=self.updates, expected=1024.0 * self.args.task if self.matrices else None,
                           checksum=self.last_verification["checksum"],
                           total_elapsed_ns=time.monotonic_ns() - self.started_ns)
        self.marker("result", result)


def main():
    workload = Workload(arguments())
    try:
        workload.initialize()
        workload.barrier()
        workload.execute()
        return 0
    except Exception as error:
        record = workload.emit("error", success=False, error_type=type(error).__name__, error=str(error))
        workload.marker("result", record)
        traceback.print_exc(file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
