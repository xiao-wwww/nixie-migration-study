# Final host-phase and terminal-coverage audit

The audit includes all 43 attempts from the eight explicitly named direct-monitor cohorts. Source outcomes are 37 PASS, 3 FAIL and 3 NOT_RUN_SAFETY. Only 33 runs enter successful phase statistics: 9 Native capacity, 12 Nixie capacity and 12 Native mixed. The three Native concurrent W10240 safety refusals remain in the complete formal phase's denominator and have no invented duration. Pilot and diagnostic cases, and all partial failed phases, remain excluded even when an individual run passed.

The immutable per-run phase outputs and exact summary/validation/parser hashes are in `analysis/final-cohort-phases-v2/index.json`. Its SHA-256 is `0c42fa743e11931e58e1bcece8598cf114e886e56bfc647e8b6ad128907b9121`. Each observed worker is divided into initialization/first step/hold, steady training, and combined evaluation/full-state hash/output. Earlier launch/admission waiting is outside these per-worker windows; the original application makespan remains a separate metric. The tail cannot be split into evaluation versus hashing with present markers.

At W10240, mean Nixie Temporal worker phases are 6.561 / 10.714 / 5.982 seconds and Hybrid 6.472 / 11.604 / 9.844 seconds, with three runs per policy. These descriptive phase durations show that substantial time occurs outside steady training; all end-to-end overhead must remain in any application makespan. Host Stop-control and copy envelopes are clipped to each phase and are observations, not causal GPU blocked time. Envelopes from different kinds of observation can overlap and must not be summed as an exclusive critical path.

The completed 24-request Native mixed cohort has four three-run cells. Mean TTFT is 13.185 ms foreground-only uniform, 15.553 ms admission uniform, 207.062 ms foreground-only burst, and 399.799 ms admission burst. These are equally weighted run means, not pooled p95/P99 or confidence claims. Foreground-only and two-training-job admission are different workloads. There is no eligible formal Nixie mixed phase for a matched performance conclusion. Native active-set absence remains UNMEASURED rather than zero.

## Terminal coverage

`review/terminal-completed-cohorts-final.json` retains 53 explicit OS-dead migration cancellation events across five runs. They are cancellation observations, never successful copies or migration bytes.

| Run prefix | Submitted | No RPC submitted | Independent terminal outcome |
|---|---:|---:|---|
| 043343, old monitor pilot before candidate fix | 0 | 36 | FAIL retained |
| 050624, final high-width monitor pilot | 0 | 9 | PASS_OS_DEAD_NO_COPY; whole run FAIL |
| 051725, formal Temporal W10240 | 1 | 0 | PASS_OS_DEAD_NO_COPY; whole run PASS |
| 052829, 24-request Hybrid | 1 | 2 | PASS_OS_DEAD_NO_COPY; mixed run INCONCLUSIVE |
| 053707, 48-request Hybrid pilot | 1 | 3 | PASS_OS_DEAD_NO_COPY; mixed run INCONCLUSIVE |

Thus 17 events in four runs have accepted terminal evidence (3 submitted, 14 unsubmitted); the 36 events in the old failed pilot are not reassigned to the validated set. The aggregate audit deliberately returns AUDIT_ERRORS_RETAINED because that historical failure remains. It found no additional terminal-audit failure in the new cohorts.

The separate scheduler event `hybrid_admission_cancelled_os_dead` occurred **zero** times across all 43 attempts. Its new candidate-cleanup branch therefore still has CPU regression coverage only, despite the new runtime's successful ordinary workloads. D2H cancellation coverage must not be borrowed to claim this distinct scheduler branch was exercised on GPU.

## Independent priority diagnostic

The 48-request equal-priority Hybrid case establishes a 10.617872886-second common logical-state interval with nine actual foreground service intersections. Its paired Temporal case stopped below the unchanged RAM floor, so the diagnostic phase is FAIL and neither point is a formal performance sample. The older 24/48 batch-priority failures and 24 blocked prospective formal points remain unchanged. Exact times, the 12 queued-envelope versus nine actual-service distinction, and the safety-stop details are in `review/mixed-window-lifetime-paired-audit.md`.

## Reviewed figures and reproducibility

Use the final presentation figures in `analysis/phase-readout-final-v2/`:

- `capacity-phases-final.png` and `.pdf`
- `foreground-phases-final.png` and `.pdf`
- `mixed-lifetimes-attribution-final.png` and `.pdf`

All three PNGs were visually inspected; labels, bars, missing-evidence annotations and footnotes are readable without clipped content. The PDFs are vector exports of the same figures. The earlier automatic and first presentation drafts remain preserved; they are not the preferred final views. Exact figure/input hashes are in `presentation-receipt.json`. `analysis/render_phase_readout.py` and `analysis/phase-readout-final-v2/reproduce.md` archive the actual presentation code and invocation. Frozen `scripts/*.py`, original validation results and raw logs were unchanged during presentation cleanup.

The analysis helpers' final CPU checks are 16 batch-phase, 7 terminal-coverage and 9 window-boundary tests, all passing; `review/cohort-phase-batch-freeze-v2.json` records their exact hashes and logs. This audit adds no new GPU, MPS, UVM, high-width capacity or native RTX5090 claim.
