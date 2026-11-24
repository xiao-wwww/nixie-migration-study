# Cache-aware Native control result

All 3 fresh-process repetitions passed source completion and a fresh independent CPU audit. Each repetition used the same two W10240/batch128/32-step training jobs (seeds20/21). All 32 ordered losses per job, final model/Adam hashes and accuracy match the original solo worker exactly. These are runtime repeats, not independent seed samples.

A released 886.00 MiB of inactive allocator reservation: 2650 → 1764.00 MiB. Live allocated bytes remained 1,843,151,360. Every before/after model/Adam hash, full gradient hash and all 24 live storage identities were unchanged. NVML free-memory increases ranged 868–886 MiB.

The two model/gradient/Adam inventories total 3,616,276,800 bytes (3.368 GiB). They coexisted for observed lower bounds of 2.946s, 2.952s, 2.986s. A resumed only after B had exited; optimizer compute remained serial.

Arrival-to-both-complete times were 19.773s, 16.749s, 16.940s (median 16.940s), including queueing, initialization and trim/hash overhead. Across all samples the minimum GPU free memory was 1584 MiB and minimum RAM available was 4905.8 MiB, above the unchanged 1024/1536 MiB floors.

This control shows why rejecting the sum of independent solo peaks cannot by itself establish a Nixie physical-capacity advantage at W10240. It does not establish simultaneous Native execution, physical live state exceeding total GPU capacity, or a transparent application-independent scheduling baseline. Compare this separately instrumented 32-step cohort only with an explicitly matched workload; do not mix its timing with the 64-step formal matrix. Raw per-run hashes, time intervals, resource minima and exact run IDs are preserved in the adjacent JSON.
