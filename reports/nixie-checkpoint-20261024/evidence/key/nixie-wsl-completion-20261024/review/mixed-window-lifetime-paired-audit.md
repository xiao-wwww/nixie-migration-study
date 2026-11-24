# Paired mixed-workload window audit

Both the original 24-request burst and the separate 48-request burst finished numerically correctly, but neither observed the foreground service overlapping two complete training states. Their independent INCONCLUSIVE decisions and failed phases remain unchanged. This audit does not promote either run into performance statistics.

| Observation | 052829, 24 requests | 053707, 48 requests |
|---|---:|---:|
| Foreground ready-to-complete (s) | 20.640318148 | 44.635557148 |
| First full training state, after arrival (s) | 21.683834936 | 46.480430846 |
| First full training state, after foreground complete (s) | 1.062126901 | 1.866931008 |
| Second full training state, after arrival (s) | 25.961411949 | 50.889152056 |
| Two complete training states overlap (s) | 9.083522905 | 9.077074676 |
| Three-state lifetime overlap / actual intersecting requests | 0 / 0 | 0 / 0 |
| First training job yielded scheduling+20 MiB memory request wait (s) | 16.818827339 | 41.336661967 |

The observed delay is in the first optimizer step before the first complete optimizer-state manifest. The controller deliberately waits for that first manifest/hold marker before launching training job 1. Thus job 1 cannot establish a complete state while job 0 remains waiting.

For 053707, daemon trace lines 206–223 show train0 PID 1252742, message 5, `YieldThenRequestSchedulingAndMem [20971520]`. Its yield pauses it at monotonic 295359179986683 with active set [1250590], the foreground PID. The next relevant transition is foreground `confirmed_exit` at 295400515865702. Selection follows at 295400516256414, reporting wait_ms 41336.661967, yield_exempt true, priority 1 and overdue true. The budget record reports 455081984 resident bytes plus the 20 MiB request under the 4 GiB managed limit, followed by `No migration needed`; Enable occurs at 295400528925507. Foreground application complete is earlier, 295399365266364; process-exit recognition and application completion must not be conflated.

For 052829, trace lines 206–209 show the same message/request pattern: pause at 294838701384128, foreground confirmed exit at 294855519457009, selection at 294855519727768 with wait_ms 16818.827339. This paired observation supports a priority/eligibility explanation for the bounded windows, rather than simply insufficient arrival duration. It does not establish unbounded starvation or a general fairness theorem.

The relevant existing policy distinguishes yielded memory requests from ordinary scheduling candidates: policy.rs lines 200–201 skip research reordering for a yield, 334–337 restrict the free-slot exception to non-yield requests, 618–620 restrict the aging override to non-yield requests, and 626–632 reject lower batch priority while interactive work is active. Scheduler cofit logic likewise handles ordinary requests separately. These code observations explain why the displayed overdue flag did not by itself authorize the yielded batch request. No scheduler mechanism was changed for these experiments.

Training phases in 053707 are recorded separately: job 0 initialization/first-step/hold 49.677760432 s, steady training 5.301607750 s, combined evaluation/hash/output tail 4.296784784 s; job 1 3.226540465 s, 4.719829362 s, and 4.346098498 s respectively. The first category contains the wait and is not a steady-step critical path. The tail cannot be separated into evaluation versus full-state hashing from the present markers.

Raw inputs remain under `mixed-capacity-runs/20261024-052829-705276-hybrid-w10240-s20-n2` and `mixed-capacity-runs/20261024-053707-124986-hybrid-w10240-s20-n2`. Exact lifecycle stamps and source hashes are in the paired `mixed-052829-lifetime-audit.json` and `mixed-053707-lifetime-audit.json`. The 48-request formal phases remain unexecuted, BLOCKED_WINDOW_PRECONDITION. A separately declared same-priority diagnostic can test the eligibility explanation; it cannot retroactively satisfy or replace either failed mixed phase.

## Completed equal-priority diagnostic

The separately declared Hybrid case `20261024-054643-288046-hybrid-w10240-s20-n2` passed source, independent numerical validation, backend ordering and the actual-service window check. Changing only the training priority to interactive moved the first and second complete state manifests to arrival+4.889641987 s and +9.673495076 s. Their joint interval [295940813620086, 295951431492972] lasts 10.617872886 s, wholly within the foreground lifetime. Exactly nine actual request service intervals intersect it: IDs 12–20. This supports the bounded priority/eligibility attribution, without proving a new scheduling mechanism or general fairness.

The old generic lifetime audit also counts arrival-to-done envelopes, which include queued requests: that wider definition yields 12 in this case. It is not the actual-service result. The stricter frozen `active-request-state-window.json` supplies the nine service intersections used in the final timeline.

The paired Temporal diagnostic `20261024-054759-914332-temporal-w10240-s20-n2` failed the unchanged host-RAM safety guard: 1563041792 available bytes versus a 1610612736-byte floor; GPU free memory was 2050936832 bytes. It did not complete (LLM exit -15, both training exits 1), though backend ordering passed. The diagnostic phase is therefore FAIL, both points remain outside performance statistics, and no retry or reduced threshold was used. The earlier 24/48 mixed phases remain unchanged. A diagnostic Hybrid success is logical coexistence and host service evidence, not physical simultaneous GPU residency, device execution overlap, a speedup, or a formal repeated mixed result.
