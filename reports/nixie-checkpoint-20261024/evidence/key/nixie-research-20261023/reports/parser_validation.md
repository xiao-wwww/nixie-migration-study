# Parser validation — 2026-10-23

Command: `python3 scripts/test_parser.py`, executed in WSL Ubuntu-22.04 using only Python standard library and temporary copies of existing logs. No CUDA work, Cargo invocation, daemon changes or source changes were performed for these parser checks.

All four checks passed:

1. Synthetic fidelity: all required event keys exist, missing fields remain null, wall and monotonic clocks stay separate, rounded display sizes do not become invented exact bytes, empty plans remain empty, and plan construction time never becomes transfer time. Exact structured end records retain PID/device/allocation identity, bytes, interval and outcome in five directions: GPU→SHM, SHM→GPU, HostMem→SHM, SHM→HostMem and fallback SHM→storage. AlreadyFreed records are failed copy reports with no claimed byte count. A fallback start requesting HostMem does not cause the actual storage end record to be counted as HostMem.
2. Preserved concurrent run `20261023-012537`: two final correctness passes, nonzero empty-plan count and zero positive migration completions. The preserved input directory was not modified.
3. Current pilot schema `20261023-020029-581335-P-512-nixie-dual`: two `workload_complete` events, both explicitly successful with wall and monotonic timestamps; nested status samples include device 0 with two processes; nested sampler commands retain their own clock fields; zero positive migration completions.
4. Measured diagnostic schema `20261023-021129-716533-diagnostic-migration-single-r2`: eight successful 16 MiB per-buffer records, exact wall/monotonic timestamps, allocation IDs and positive intervals; each of GPU→SHM→HostMem→SHM→GPU reports 32 MiB, or 128 MiB copied in total across four directions. Four controller intervals and one successful workload completion are retained, with no parser warnings. Input logs were parsed from a temporary copy; measured runs were not modified.

Captured console result:

```text
PASS synthetic fidelity: exact schema, empty/positive plans, no invented clocks/bytes, per-buffer outcomes, status counts
PASS preserved concurrent run: both final passes, empty migration plans, zero positive migration completions
PASS current pilot schema: workload_complete x2, nested status process_count2, nested command clocks, no positive migration
PASS measured diagnostic schema: eight exact successful copy reports, 32MiB per direction, four controller intervals, workload_complete
```

`parser.py --run-dir DIR` writes only `events.jsonl` and `parser-summary.json`. `results.json` remains the controller's responsibility. Structured event success means the copy/RPC reported success, not a separate content-validation assertion; workload integrity events provide that latter evidence. All synthetic records are test fixtures and are never mixed into measured run directories.
