"""Bounded CUDA correctness test; launched twice through `nixie run`."""
import argparse
import datetime
import json
import os
from pathlib import Path
import time

import torch


def emit(event, **fields):
    print(json.dumps({"time": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                      "task": args.task, "pid": os.getpid(), "event": event,
                      **fields}, sort_keys=True), flush=True)


parser = argparse.ArgumentParser()
parser.add_argument("task", type=int, choices=(1, 2))
parser.add_argument("--run-dir", type=Path, required=True)
parser.add_argument("--seconds", type=float, default=30.0)
parser.add_argument("--hold", type=float, default=10.0)
args = parser.parse_args()
torch.set_num_threads(1)
emit("START", torch_version=torch.__version__, cuda_version=torch.version.cuda,
     ld_preload=os.environ.get("LD_PRELOAD", ""))
if not torch.cuda.is_available():
    raise RuntimeError("CUDA is unavailable")

n = 1024
expected = float(n * args.task)
a = torch.full((n, n), float(args.task), dtype=torch.float32, device="cuda:0")
b = torch.ones((n, n), dtype=torch.float32, device="cuda:0")
c = torch.empty_like(a)


def check(event, **fields):
    torch.cuda.synchronize()
    minimum, maximum = c.min().item(), c.max().item()
    if minimum != expected or maximum != expected:
        raise AssertionError(f"Expected every element {expected}; range {minimum}..{maximum}")
    emit(event, expected=expected, minimum=minimum, maximum=maximum,
         allocated_bytes=torch.cuda.memory_allocated(),
         reserved_bytes=torch.cuda.memory_reserved(), **fields)


with torch.inference_mode():
    torch.mm(a, b, out=c)
    check("INITIAL_PASS", device=torch.cuda.get_device_name(0))
    (args.run_dir / f"ready{args.task}.json").write_text(
        json.dumps({"pid": os.getpid(), "task": args.task, "expected": expected}))
    barrier_deadline = time.monotonic() + 45
    while not (args.run_dir / "go").exists():
        if time.monotonic() >= barrier_deadline:
            raise TimeoutError("Other task did not become ready within 45 seconds")
        time.sleep(0.05)

    started = time.monotonic()
    next_progress = started + 5
    iterations = 0
    emit("COMPUTE_START", seconds=args.seconds)
    while time.monotonic() - started < args.seconds:
        torch.mm(a, b, out=c)
        torch.cuda.synchronize()
        iterations += 1
        now = time.monotonic()
        if now >= next_progress:
            check("PROGRESS_PASS", elapsed_seconds=now - started, iterations=iterations)
            next_progress += 5
        # Fixed buffers and a short pause keep this a small correctness test.
        time.sleep(0.02)
    check("COMPUTE_PASS", elapsed_seconds=time.monotonic() - started,
          iterations=iterations)
    emit("OBSERVATION_HOLD", seconds=args.hold)
    time.sleep(args.hold)
    check("FINAL_PASS", iterations=iterations)
    emit("FINISHED")
