# Independent review: terminal no-copy cancellation and storage attribution

Reviewed on 2026-10-24 during the frozen eight-point quantum experiment. This is a read-only source and evidence review; no GPU experiment, runtime source, original report or raw log was changed.

## Decision

No blocking issue was found in `validate_storage_terminal.py` or its capacity/mixed integration at freeze `storage-terminal-freeze-20261023-200926.json` (helper SHA-256 `f89bc5262c4042d366ac376c2063d3e159ce241ffbb9c408b0a239e254abc869`). This is a precise schema adaptation for a cancellation that never submitted a GPU RPC. It does not turn the cancelled operation into a successful transfer.

The helper freshly invokes the independent terminal auditor, checks that each accepted cancellation owner has exactly one earlier successful original application completion and an actual integer exit code of zero, and excludes only the auditor's exact accepted **unsubmitted** cancellation endpoint indices. Any terminal audit or completion/exit eligibility error prevents all exclusions. Submitted cancellations and every other original event remain in the storage validation input. The complete original strict storage report is embedded in `strict_report` and also exposed separately by capacity/mixed reports.

The independent terminal auditor supplies the identity, generation, cycle, OS-death/no-copy, no-later-activity, capacity-token and worker-drain checks. The adapter does not bypass the separately retained cuBLAS or numerical validators. Actual CUDA or cuBLAS errors are not excused by this adapter. Its boundary is daemon-observed OS death; it does not independently measure the operating-system liveness or the runtime's fixed timeout.

## Evidence for the fifth tuning candidate

Run: `capacity-runs/20261024-040544-476320-quantum-tuning-w10240-s20-n2`.

| Evidence | Original | Versioned re-audit |
|---|---|---|
| Report | `independent-capacity-validation.json` | `independent-capacity-validation-v2.json` |
| Top-level status | FAIL | PASS |
| Storage status | FAIL: GPU migration end/cancellation lacks matching start | INCONCLUSIVE: complete model/Adam bidirectional coverage still unproved |
| Attributed successful transfer bytes | 56,371,445,760 | 56,371,445,760 |
| Excluded endpoints | None | Exactly original event index 2434 |
| Original strict storage report | FAIL | Retained as FAIL |

Original report SHA-256: `4652c3358f6898321ec318c3e09dc9d04a98c61ce0520d8de69e7dd2f10f5c48`.

Versioned report SHA-256: `c7868ce483635b6e031c044ef1f04e1eced8633ed59497226155031cad16efa7`.

Both training PIDs (967078 and 968722) still lack complete observed bidirectional coverage for every recorded parameter and optimizer state. The top-level PASS is the configured numerical/protocol/safety gate, **not** full state-migration coverage. No transferred bytes or tensor coverage were added by the correction. The original failure remains part of the evidence record.

## Test and cohort boundary

The frozen test log records 87 CPU tests passing, including ten new adapter cases: exact no-RPC exception with unchanged input and bytes; submitted endpoint retention; live failure; unmatched successful copy; failed real copy; absent coverage; wrong generation; nonzero exit; missing original completion; and stale storage generation. This review inspected these cases and the integration rather than repeating the GPU cohort.

`run_quantum_resume.py` retains the original five-row summary and its hash, records the exact fifth candidate's versioned report and correction reason, resumes only the three unrun candidates from the original order, and retains the original parameter-selection rule. Final aggregation must use the completed design's explicit report mapping. It must list both the original FAIL and corrected PASS, and must not choose reports by recency or preferred outcome. No tuning candidate is rerun or substituted for this checker correction.
